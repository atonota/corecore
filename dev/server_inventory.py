# SPDX-License-Identifier: MIT
"""Server inventory for G-3: the Hetzner servers as Press records.

server_inventory.json lists the servers. This script checks the list and prints
one Press record per server, plus the Cluster records they use:

- bare-metal servers go to the Cluster "Generic" (cloud_provider Generic),
- Hetzner Cloud VMs go to the Cluster "Hetzner" (cloud_provider Hetzner).

The field names and Select options follow Press v0.154.1 (7a4384d5). Registry,
Monitor and Log Server have no "Hetzner" provider option there, so they keep
provider "Generic" even on Hetzner Cloud. Registry Server has no cluster field.

The script does not connect to any server. It never prints IP addresses or
passwords; the DevOps owner enters them in Press.

Usage: python3 -I server_inventory.py --domain example.test [--cloud f1 --cloud r1]
"""

import argparse
import json
import re
import sys
from pathlib import Path

INVENTORY = Path(__file__).resolve().parent / "server_inventory.json"

ALL_PROVIDERS = (
    "Generic",
    "Scaleway",
    "AWS EC2",
    "OCI",
    "Hetzner",
    "Vodacom",
    "DigitalOcean",
    "Frappe Compute",
)
SMALL_PROVIDERS = ("Generic", "Scaleway", "AWS EC2", "OCI")
PROVIDERS = {
    "Server": ALL_PROVIDERS,
    "Proxy Server": ALL_PROVIDERS,
    "Database Server": ALL_PROVIDERS,
    "Registry Server": SMALL_PROVIDERS,
    "Monitor Server": SMALL_PROVIDERS,
    "Log Server": SMALL_PROVIDERS,
}
NO_CLUSTER = {"Registry Server"}
PLATFORMS = ("x86_64", "arm64")
# Fields a Server may link to, with the DocType of the target.
LINKS = {"proxy_server": "Proxy Server", "database_server": "Database Server"}
# Addresses and passwords are entered in Press, never in this inventory.
FORBIDDEN = {
    "ip",
    "private_ip",
    "agent_password",
    "monitoring_password",
    "domain",
    "cluster",
    "provider",
    "name",
}
CLUSTERS = {False: "Generic", True: "Hetzner"}
HOSTNAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
DOMAIN = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$")


def check(servers):
    """Raise ValueError when the inventory misses a G-3 server or breaks a Press rule."""
    hostnames = [server["hostname"] for server in servers]
    for hostname in hostnames:
        if not HOSTNAME.match(hostname):
            raise ValueError(f"bad hostname: {hostname!r}")
    if len(set(hostnames)) != len(hostnames):
        raise ValueError("hostnames must be unique")
    doctypes = {server["doctype"] for server in servers}
    unknown = doctypes - set(PROVIDERS)
    if unknown:
        raise ValueError(f"unknown doctype: {sorted(unknown)}")
    missing = set(PROVIDERS) - doctypes
    if missing:
        raise ValueError(f"missing server type: {sorted(missing)}")
    kinds = {server["hostname"]: server["doctype"] for server in servers}
    for server in servers:
        fields = server["fields"]
        secret = FORBIDDEN & set(fields)
        if secret:
            raise ValueError(f"{server['hostname']}: field set by the script or in Press: {sorted(secret)}")
        if server["doctype"] != "Server":
            continue
        if fields.get("platform") not in PLATFORMS:
            raise ValueError(f"{server['hostname']}: platform must be one of {PLATFORMS}")
        for field, doctype in LINKS.items():
            if kinds.get(fields.get(field)) != doctype:
                raise ValueError(f"{server['hostname']}: {field} must name a {doctype}")
    app_servers = [server["fields"] for server in servers if server["doctype"] == "Server"]
    if sum(1 for fields in app_servers if fields.get("use_for_new_sites")) != 1:
        raise ValueError("exactly one Server must have use_for_new_sites")
    builds = [fields for fields in app_servers if fields.get("use_for_build")]
    if not builds:
        raise ValueError("a Server with use_for_build is required")
    if any(fields["platform"] != "x86_64" for fields in builds):
        raise ValueError("the build Server must be x86_64")


def render(inventory, domain, cloud=()):
    """Return the Cluster and server records for `domain`; `cloud` names the Hetzner Cloud VMs."""
    if not isinstance(domain, str) or not DOMAIN.match(domain):
        raise ValueError(f"bad domain: {domain!r}")
    servers = inventory["servers"]
    check(servers)
    cloud = set(cloud)
    unknown = cloud - {server["hostname"] for server in servers}
    if unknown:
        raise ValueError(f"unknown cloud hostname: {sorted(unknown)}")

    records, used_clusters = [], set()
    for server in servers:
        doctype, hostname = server["doctype"], server["hostname"]
        on_cloud = hostname in cloud
        provider = "Hetzner" if on_cloud and "Hetzner" in PROVIDERS[doctype] else "Generic"
        fields = {"hostname": hostname, "domain": domain, "title": server["title"], "provider": provider}
        if doctype not in NO_CLUSTER:
            fields["cluster"] = CLUSTERS[on_cloud]
            used_clusters.add(on_cloud)
        for key, setting in server["fields"].items():
            fields[key] = f"{setting}.{domain}" if key in LINKS else setting
        records.append({"doctype": doctype, "name": f"{hostname}.{domain}", "fields": fields})

    clusters = [
        {"doctype": "Cluster", "name": CLUSTERS[on_cloud], "fields": {"cloud_provider": CLUSTERS[on_cloud]}}
        for on_cloud in sorted(used_clusters)
    ]
    return clusters + records


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--domain", required=True, help="Press Root Domain of the servers")
    parser.add_argument("--cloud", action="append", default=[], help="hostname of a Hetzner Cloud VM")
    args = parser.parse_args(argv)
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    try:
        records = render(inventory, args.domain, args.cloud)
    except ValueError as error:
        parser.error(str(error))
    out = {"requirement": inventory["requirement"], "press_ref": inventory["press_ref"], "records": records}
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
