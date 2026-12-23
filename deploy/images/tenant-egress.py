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


def read_config(path):
    try:
        with path.open(encoding="utf-8") as config:
            return json.load(config)
    except FileNotFoundError:
        return {}


def tls_endpoint(url, default_port, schemes):
    parsed = urlsplit(url)
    if parsed.scheme not in schemes or not parsed.hostname or parsed.username is not None:
        raise ValueError("invalid service URL")
    return parsed.hostname, parsed.port if parsed.port is not None else default_port


def configured_endpoints():
    endpoints = {("tenant-db", 3306), ("tenant-redis-cache", 6379), ("tenant-redis-queue", 6379)}
    common = read_config(SITES / "common_site_config.json")
    for site in os.environ["ATONOTA_TENANT_SITES"].split():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", site):
            raise ValueError("invalid site name")
        config = {**common, **read_config(SITES / site / "site_config.json")}
        identity_url = config.get("keycloak_internal_url") or config.get("keycloak_public_url")
        if identity_url:
            host, port = tls_endpoint(identity_url, 443, {"https"})
            if port != 443:
                raise ValueError("identity service must use TCP port 443")
            endpoints.add((host, port))

        renderer_url = config.get("chromium_websocket_url")
        if renderer_url and os.environ.get("TENANT_EGRESS_PDF") == "1":
            host, port = tls_endpoint(renderer_url, 9222, {"ws"})
            if host != "pdf-renderer":
                raise ValueError("PDF renderer must use its internal service name")
            endpoints.add((host, port))

    mail_host = os.environ.get("TENANT_EGRESS_SMTP_HOST", "").strip()
    mail_port = os.environ.get("TENANT_EGRESS_SMTP_PORT", "").strip()
    if mail_host and mail_port:
        endpoints.add((mail_host, int(mail_port)))
    elif mail_host or mail_port:
        raise ValueError("configure both SMTP host and port")
    return sorted(endpoints)


def resolve_endpoints(endpoints):
    resolved = set()
    for host, port in endpoints:
        if not 1 <= port <= 65535:
            raise ValueError("invalid TCP port")
        addresses = set()
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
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
