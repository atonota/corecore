# SPDX-License-Identifier: MIT
"""Allowlisted outbound proxy for tenant processes (CC-P351).

The tenant firewall (tenant-egress.py) is written once at container start and then loses
NET_ADMIN, so it cannot follow a service whose address changes, and it cannot admit customer
webhooks added later. Tenant processes therefore send HTTP and HTTPS traffic here instead.

For every request the proxy:
1. reads the allowlist again: TENANT_EGRESS_PROXY_ALLOW, the endpoints the tenant firewall
   collects from the site settings, and each site's egress_webhook_urls;
2. accepts only a listed (name, port) pair;
3. resolves the name at that moment and refuses it if any answer is not a public address,
   so private networks and metadata addresses (169.254.169.254, fd00:ec2::254) stay closed;
4. connects to a checked address, never to the name again, so DNS cannot swap the target.

Invalid settings refuse the request; they never open the proxy.
"""

import importlib.util
import ipaddress
import os
import re
import socket
import socketserver
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

SITES = Path("/home/frappe/frappe-bench/sites")
DEFAULT_LISTEN_PORT = 3128
HEAD_LIMIT = 65536
HEAD_TIMEOUT = 10
IDLE_TIMEOUT = 300
WEBHOOK_SCHEMES = {"https": 443, "http": 80}
HOST_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")


def _load_firewall_policy():
    """Reuse the endpoint collection of the tenant firewall, which ships next to this file."""
    source = Path(__file__).with_name("tenant-egress.py")
    spec = importlib.util.spec_from_file_location("tenant_egress", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FIREWALL = _load_firewall_policy()


class Refused(Exception):
    """The request is not allowed. The message is logged, never sent to the client."""


def normalize_host(host):
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    if not HOST_NAME.fullmatch(host):
        raise ValueError("invalid host name")
    return host


def split_target(target, default_port):
    """Split 'host:port', '[v6]:port' or 'host' into a normalized (host, port) pair."""
    match = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?|([^:\[\]]+)(?::(\d+))?", target.strip())
    if not match:
        raise ValueError("invalid target")
    host = match.group(1) or match.group(3)
    port_text = match.group(2) or match.group(4)
    port = int(port_text) if port_text else default_port
    if not FIREWALL.valid_port(port):
        raise ValueError("invalid TCP port")
    return normalize_host(host), port


def permitted_address(text):
    """Only public unicast addresses. Private, loopback, link-local and metadata are refused."""
    address = ipaddress.ip_address(text.split("%", 1)[0])
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


class EgressProxyPolicy:
    """Decide which (name, port) pairs a tenant process may reach, and at which address."""

    def __init__(self, sites_path, environ, config_reader=None, address_lookup=None):
        self._sites_path = Path(sites_path)
        self._environ = environ
        self._read_config = config_reader or FIREWALL.read_config
        self._address_lookup = address_lookup or socket.getaddrinfo

    def _setting_entries(self):
        entries = set()
        for token in re.split(r"[\s,]+", self._environ.get("TENANT_EGRESS_PROXY_ALLOW") or ""):
            if token:
                entries.add(split_target(token, 443))
        return entries

    def _webhook_entries(self):
        entries = set()
        common = self._read_config(self._sites_path / "common_site_config.json")
        for site in (self._environ.get("ATONOTA_TENANT_SITES") or "").split():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", site):
                raise ValueError("invalid site name")
            config = {**common, **self._read_config(self._sites_path / site / "site_config.json")}
            urls = config.get("egress_webhook_urls")
            if FIREWALL.is_blank(urls):
                continue
            if not isinstance(urls, list):
                raise ValueError("egress_webhook_urls must be a list")
            for url in urls:
                host, port = FIREWALL.service_endpoint(url, WEBHOOK_SCHEMES)
                entries.add((normalize_host(host), port))
        return entries

    def allowed_endpoints(self):
        """Read the allowlist now. Called for each request, so setting changes apply at once."""
        firewall = FIREWALL.TenantEgressPolicy(
            self._sites_path, {"ATONOTA_TENANT_SITES": "", **self._environ},
            config_reader=self._read_config,
        )
        entries = {(normalize_host(host), port) for host, port in firewall.configured_endpoints()}
        return entries | self._setting_entries() | self._webhook_entries()

    def addresses(self, host, port):
        """Return the checked addresses for a request, or raise Refused."""
        try:
            allowed = self.allowed_endpoints()
        except (ValueError, OSError) as error:
            raise Refused(f"invalid egress settings: {error}") from None
        if (host, port) not in allowed:
            raise Refused(f"{host}:{port} is not on the allowlist")
        try:
            records = self._address_lookup(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            raise Refused(f"{host} does not resolve") from None
        addresses = []
        for record in records:
            address = record[4][0]
            if not permitted_address(address):
                raise Refused(f"{host} resolves to a non-public address")
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise Refused(f"{host} has no address")
        return addresses


def relay(client, upstream):
    """Copy bytes both ways until either side closes."""

    def pump(source, target):
        try:
            while chunk := source.recv(65536):
                target.sendall(chunk)
        except OSError:
            pass
        finally:
            try:
                target.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    worker = threading.Thread(target=pump, args=(upstream, client), daemon=True)
    worker.start()
    pump(client, upstream)
    worker.join()


class EgressProxyHandler(socketserver.BaseRequestHandler):
    def _reply(self, status, reason):
        self.request.sendall(
            f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )

    def _read_head(self):
        received = b""
        while b"\r\n\r\n" not in received:
            if len(received) > HEAD_LIMIT:
                raise ValueError("request head too large")
            chunk = self.request.recv(65536)
            if not chunk:
                raise ValueError("connection closed")
            received += chunk
        head, rest = received.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        return lines[0], lines[1:], rest

    def _open(self, host, port):
        error = None
        for address in self.server.policy.addresses(host, port):
            try:
                return self.server.connector((address, port), timeout=HEAD_TIMEOUT)
            except OSError as failure:
                error = failure
        raise ConnectionError(f"{host}:{port} unreachable: {error}")

    def handle(self):
        self.request.settimeout(HEAD_TIMEOUT)
        try:
            request_line, headers, rest = self._read_head()
            method, target, version = request_line.split(" ")
            if method == "CONNECT":
                host, port = split_target(target, 443)
                first_bytes = rest
            else:
                parsed = urlsplit(target)
                if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("only absolute http URLs are proxied")
                host, port = split_target(parsed.netloc, 80)
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                kept = [line for line in headers if not line.lower().startswith("proxy-")]
                first_bytes = "\r\n".join([f"{method} {path} {version}", *kept, "", ""]).encode(
                    "latin-1"
                ) + rest
            upstream = self._open(host, port)
        except Refused as refusal:
            self.server.log(f"refused: {refusal}")
            self._reply(403, "Forbidden")
            return
        except ConnectionError as failure:
            self.server.log(str(failure))
            self._reply(502, "Bad Gateway")
            return
        except (ValueError, OSError):
            try:
                self._reply(400, "Bad Request")
            except OSError:
                pass
            return
        with upstream:
            upstream.settimeout(IDLE_TIMEOUT)
            self.request.settimeout(IDLE_TIMEOUT)
            if method == "CONNECT":
                self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if first_bytes:
                upstream.sendall(first_bytes)
            relay(self.request, upstream)


class EgressProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, policy, connector=socket.create_connection):
        self.policy = policy
        self.connector = connector
        super().__init__(address, EgressProxyHandler)

    def log(self, message):
        # Host and port only: webhook paths and queries may carry customer secrets.
        print(f"tenant-egress-proxy: {message}", file=sys.stderr, flush=True)


def main():
    port = int(os.environ.get("TENANT_EGRESS_PROXY_PORT") or DEFAULT_LISTEN_PORT)
    if not FIREWALL.valid_port(port):
        sys.exit("invalid proxy port")
    policy = EgressProxyPolicy(SITES, os.environ)
    # An empty host listens on every interface of this container. The service publishes no port;
    # only containers on the internal network reach it.
    with EgressProxyServer(("", port), policy) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
