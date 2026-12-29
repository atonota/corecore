# SPDX-License-Identifier: MIT
"""Install the tenant process namespace's default-deny outbound policy."""

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

DROP_PRIVILEGES = (
    "/usr/bin/setpriv", "--reuid=frappe", "--regid=0", "--clear-groups",
    "--bounding-set=-all", "--no-new-privs",
)
PYTHON = "/usr/local/bin/python3"
SCRIPT = "/usr/local/lib/tenant-egress.py"
SITES = Path("/home/frappe/frappe-bench/sites")


HTTPS_SCHEMES = {"https": 443}
REDIS_SCHEMES = {"redis": 6379, "rediss": 6379}
HTTPS_SITE_SETTINGS = (
    "identity_console_url",
    "identity_oidc_issuer",
    "mobile_identity_sync_url",
    "press_subscription_url",
    "support_press_url",
    "audit_delivery_url",
    "domain_verification_resolver",
)


def read_config(path):
    try:
        with path.open(encoding="utf-8") as config:
            return json.load(config)
    except FileNotFoundError:
        return {}


def is_blank(raw_setting):
    return raw_setting is None or (isinstance(raw_setting, str) and not raw_setting.strip())


def valid_port(port):
    return isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535


def service_endpoint(url, scheme_ports, *, allow_credentials=False):
    if not isinstance(url, str):
        raise ValueError("invalid service URL")
    trimmed = url.strip()
    if not trimmed or any(ord(character) <= 32 or ord(character) == 127 for character in trimmed):
        raise ValueError("invalid service URL")
    parsed = urlsplit(trimmed)
    port = parsed.port
    default_port = scheme_ports.get(parsed.scheme)
    has_credentials = (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    )
    if (
        default_port is None
        or not parsed.hostname
        or (has_credentials and not allow_credentials)
        or parsed.fragment
        or trimmed.endswith("#")
    ):
        raise ValueError("invalid service URL")
    resolved_port = port if port is not None else default_port
    if not valid_port(resolved_port):
        raise ValueError("invalid TCP port")
    return parsed.hostname, resolved_port


def tls_endpoint(url, default_port, schemes):
    return service_endpoint(url, dict.fromkeys(schemes, default_port))


class TenantEgressPolicy:
    """Collect and resolve outbound TCP endpoints permitted for tenant containers."""

    def __init__(self, sites_path, environ, config_reader=read_config, address_lookup=None):
        self._sites_path = Path(sites_path)
        self._environ = environ
        self._read_config = config_reader
        self._address_lookup = address_lookup if address_lookup is not None else socket.getaddrinfo

    def _collect_model_gateway(self, raw_gateway, endpoints):
        if is_blank(raw_gateway) or raw_gateway == {}:
            return
        if not isinstance(raw_gateway, dict):
            raise ValueError("invalid model gateway endpoints")
        for endpoint_url, policy_entry in raw_gateway.items():
            if not isinstance(endpoint_url, str) or not endpoint_url.strip():
                raise ValueError("invalid model gateway endpoint")
            if policy_entry == "external" or (
                isinstance(policy_entry, dict) and policy_entry.get("kind") == "external"
            ):
                endpoints.add(service_endpoint(endpoint_url, HTTPS_SCHEMES))
            elif isinstance(policy_entry, dict) and policy_entry.get("kind") == "local":
                pinned = policy_entry.get("addresses")
                if not isinstance(pinned, list) or not pinned:
                    raise ValueError("local model gateway endpoint requires pinned addresses")
                for pinned_address in pinned:
                    if not isinstance(pinned_address, str) or pinned_address.strip() != pinned_address:
                        raise ValueError("invalid model gateway address")
                    ipaddress.ip_address(pinned_address)
                endpoints.add(service_endpoint(endpoint_url, {"https": 443, "http": 80}))
            else:
                raise ValueError("invalid model gateway endpoint")

    def _collect_site_endpoints(self, config, endpoints):
        identity_url = config.get("keycloak_internal_url") or config.get("keycloak_public_url")
        if not is_blank(identity_url):
            host, port = tls_endpoint(identity_url, 443, {"https"})
            if port != 443:
                raise ValueError("identity service must use TCP port 443")
            endpoints.add((host, port))

        renderer_url = config.get("chromium_websocket_url")
        if not is_blank(renderer_url) and self._environ.get("TENANT_EGRESS_PDF") == "1":
            host, port = tls_endpoint(renderer_url, 9222, {"ws"})
            if host != "pdf-renderer":
                raise ValueError("PDF renderer must use its internal service name")
            endpoints.add((host, port))

        for setting_key in HTTPS_SITE_SETTINGS:
            setting_url = config.get(setting_key)
            if not is_blank(setting_url):
                endpoints.add(service_endpoint(setting_url, HTTPS_SCHEMES))

        extra_hosts = config.get("identity_oidc_extra_hosts")
        if not is_blank(extra_hosts):
            if not isinstance(extra_hosts, list):
                raise ValueError("invalid sign-in hosts")
            for host in extra_hosts:
                if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host):
                    raise ValueError("invalid sign-in host")
                endpoints.add((host, 443))

        self._collect_model_gateway(config.get("model_gateway_endpoints"), endpoints)

        trace_redis_url = config.get("ai_trace_redis_url")
        if not is_blank(trace_redis_url):
            endpoints.add(service_endpoint(trace_redis_url, REDIS_SCHEMES, allow_credentials=True))

    def configured_endpoints(self):
        endpoints = {
            ("tenant-db", 3306),
            ("tenant-redis-cache", 6379),
            ("tenant-redis-queue", 6379),
        }
        common = self._read_config(self._sites_path / "common_site_config.json")
        for site in self._environ["ATONOTA_TENANT_SITES"].split():
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", site):
                raise ValueError("invalid site name")
            config = {**common, **self._read_config(self._sites_path / site / "site_config.json")}
            self._collect_site_endpoints(config, endpoints)

        mail_host = (self._environ.get("TENANT_EGRESS_SMTP_HOST") or "").strip()
        mail_port = (self._environ.get("TENANT_EGRESS_SMTP_PORT") or "").strip()
        if mail_host and mail_port:
            smtp_port = int(mail_port)
            if not valid_port(smtp_port):
                raise ValueError("invalid TCP port")
            endpoints.add((mail_host, smtp_port))
        elif mail_host or mail_port:
            raise ValueError("configure both SMTP host and port")

        # CC-P351: HTTP and HTTPS leave through the allowlisted egress proxy (tenant-egress-proxy.py).
        proxy = (self._environ.get("TENANT_EGRESS_PROXY") or "").strip()
        if proxy:
            proxy_host, separator, proxy_port = proxy.rpartition(":")
            if not separator or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", proxy_host):
                raise ValueError("invalid egress proxy")
            if not proxy_port.isdigit() or not valid_port(int(proxy_port)):
                raise ValueError("invalid TCP port")
            endpoints.add((proxy_host, int(proxy_port)))

        sentry_dsn = (self._environ.get("FRAPPE_SENTRY_DSN") or "").strip()
        if sentry_dsn:
            endpoints.add(service_endpoint(sentry_dsn, HTTPS_SCHEMES, allow_credentials=True))
        return sorted(endpoints)

    def resolve_endpoints(self, endpoints):
        resolved = set()
        for host, port in endpoints:
            if not valid_port(port):
                raise ValueError("invalid TCP port")
            addresses = set()
            try:
                records = self._address_lookup(host, port, type=socket.SOCK_STREAM)
            except socket.gaierror:
                if host == "pdf-renderer":
                    # This service has an optional profile. No address means no renderer access.
                    continue
                raise
            for address_record in records:
                address = ipaddress.ip_address(address_record[4][0])
                # The bridge is IPv4. Do not allow unroutable or special endpoints.
                if address.version == 4 and not (
                    address.is_loopback or address.is_link_local or address.is_multicast
                    or address.is_unspecified or address.is_reserved
                ):
                    addresses.add((str(address), port))
            if not addresses:
                raise ValueError("service has no permitted IPv4 address")
            resolved.update(addresses)
        return sorted(resolved)

    def resolved_endpoints(self):
        return self.resolve_endpoints(self.configured_endpoints())


def configured_endpoints():
    return TenantEgressPolicy(SITES, os.environ, config_reader=read_config).configured_endpoints()


def resolve_endpoints(endpoints):
    return TenantEgressPolicy(
        SITES, os.environ, config_reader=read_config, address_lookup=socket.getaddrinfo
    ).resolve_endpoints(endpoints)


def install_policy(endpoints):
    table = "inet tenant_egress"
    chain = f"{table} output"
    rules = [
        f"add table {table}",
        f"delete table {table}",
        f"add table {table}",
        # Inspect DNS before the runtime rewrites the port to its resolver socket.
        f"add chain {chain} {{ type filter hook output priority -150; policy drop; }}",
        f"add rule {chain} ct direction reply ct state established accept",
        f"add rule {chain} ip daddr 127.0.0.11 udp dport 53 accept",
        f"add rule {chain} ip daddr 127.0.0.11 tcp dport 53 accept",
        f"add rule {chain} ip daddr 127.0.0.1 tcp dport 8000 accept",
    ]
    for address, port in endpoints:
        address = ipaddress.ip_address(address)
        port = int(port)
        if address.version != 4 or not 1 <= port <= 65535:
            raise ValueError("invalid policy endpoint")
        rules.append(f"add rule {chain} ip daddr {address} tcp dport {port} accept")
    subprocess.run(["/usr/sbin/nft", "-f", "-"], input="\n".join(rules) + "\n", text=True, check=True)


if __name__ == "__main__":
    mode, *arguments = sys.argv[1:]
    if mode == "resolve" and not arguments:
        print(json.dumps(resolve_endpoints(configured_endpoints())))
    elif mode == "apply":
        install_policy([tuple(arguments)])
    elif mode == "start" and arguments:
        # Read site files as frappe. Only validated, numeric endpoints reach the root step.
        output = subprocess.check_output([*DROP_PRIVILEGES, PYTHON, "-I", SCRIPT, "resolve"])
        install_policy(json.loads(output))
        os.execv(DROP_PRIVILEGES[0], [*DROP_PRIVILEGES, "/usr/local/bin/entrypoint.sh", *arguments])
    else:
        sys.exit("invalid tenant egress command")
