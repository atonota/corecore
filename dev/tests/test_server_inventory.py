# SPDX-License-Identifier: MIT
"""G-3 Hetzner server inventory as Press records.

The expected values come from the G-3 requirement text and from the Press
v0.154.1 (7a4384d5) DocType definitions, not from the code under test.
"""

import copy
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
INVENTORY = DEV / "server_inventory.json"
SCRIPT = DEV / "server_inventory.py"
DOMAIN = "example.test"

# Select options copied from Press v0.154.1 (7a4384d5) DocType JSON files.
SERVER_PROVIDERS = {
    "Generic",
    "Scaleway",
    "AWS EC2",
    "OCI",
    "Hetzner",
    "Vodacom",
    "DigitalOcean",
    "Frappe Compute",
}
SMALL_PROVIDERS = {"Generic", "Scaleway", "AWS EC2", "OCI"}
CLUSTER_PROVIDERS = {"AWS EC2", "Generic", "OCI", "Hetzner", "DigitalOcean", "Frappe Compute"}
PROVIDERS = {
    "Server": SERVER_PROVIDERS,
    "Proxy Server": SERVER_PROVIDERS,
    "Database Server": SERVER_PROVIDERS,
    "Registry Server": SMALL_PROVIDERS,
    "Monitor Server": SMALL_PROVIDERS,
    "Log Server": SMALL_PROVIDERS,
}
# Registry Server has no cluster field in Press v0.154.1.
HAS_CLUSTER = {"Server", "Proxy Server", "Database Server", "Monitor Server", "Log Server"}


def load():
    spec = importlib.util.spec_from_file_location("server_inventory", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def by_doctype(records, doctype):
    return [r for r in records if r["doctype"] == doctype]


def one(records, doctype, hostname):
    found = [r for r in by_doctype(records, doctype) if r["fields"]["hostname"] == hostname]
    if len(found) != 1:
        raise AssertionError(f"expected one {doctype} {hostname}, found {len(found)}")
    return found[0]


class InventoryFileTest(unittest.TestCase):
    """The inventory file names every server type that G-3 asks for."""

    def setUp(self):
        self.inv = load()
        self.data = json.loads(INVENTORY.read_text(encoding="utf-8"))
        self.records = self.inv.render(self.data, DOMAIN)

    def test_requirement_and_press_version_are_recorded(self):
        self.assertEqual(self.data["requirement"], "G-3")
        self.assertIn("7a4384d5", self.data["press_ref"])

    def test_every_g3_server_type_is_present(self):
        one(self.records, "Proxy Server", "n1")
        one(self.records, "Database Server", "m1")
        one(self.records, "Server", "f1")
        one(self.records, "Registry Server", "r1")
        self.assertEqual(len(by_doctype(self.records, "Monitor Server")), 1)
        self.assertEqual(len(by_doctype(self.records, "Log Server")), 1)

    def test_f1_takes_new_sites_and_links_proxy_and_database(self):
        f1 = one(self.records, "Server", "f1")["fields"]
        self.assertEqual(f1["use_for_new_sites"], 1)
        self.assertEqual(f1["proxy_server"], f"n1.{DOMAIN}")
        self.assertEqual(f1["database_server"], f"m1.{DOMAIN}")
        new_sites = [r for r in by_doctype(self.records, "Server") if r["fields"].get("use_for_new_sites")]
        self.assertEqual(len(new_sites), 1)

    def test_build_server_is_x86_64(self):
        builds = [r for r in by_doctype(self.records, "Server") if r["fields"].get("use_for_build")]
        self.assertGreaterEqual(len(builds), 1)
        for build in builds:
            self.assertEqual(build["fields"]["platform"], "x86_64")

    def test_names_follow_press_hostname_and_domain(self):
        for record in self.records:
            if record["doctype"] == "Cluster":
                continue
            fields = record["fields"]
            self.assertEqual(record["name"], f"{fields['hostname']}.{DOMAIN}")
            self.assertEqual(fields["domain"], DOMAIN)

    def test_no_address_or_password_is_written(self):
        for record in self.records:
            for field in ("ip", "private_ip", "agent_password", "monitoring_password"):
                self.assertNotIn(field, record["fields"], record["name"])


class PlacementTest(unittest.TestCase):
    """Bare-metal servers use the Generic cluster, Hetzner Cloud VMs the Hetzner cluster."""

    def setUp(self):
        self.inv = load()
        self.data = json.loads(INVENTORY.read_text(encoding="utf-8"))

    def check_records(self, records, cloud):
        clusters = {r["name"]: r["fields"]["cloud_provider"] for r in by_doctype(records, "Cluster")}
        for record in records:
            doctype, fields = record["doctype"], record["fields"]
            if doctype == "Cluster":
                self.assertIn(fields["cloud_provider"], CLUSTER_PROVIDERS)
                continue
            expected = "Hetzner" if fields["hostname"] in cloud else "Generic"
            self.assertIn(fields["provider"], PROVIDERS[doctype], record["name"])
            if doctype in HAS_CLUSTER:
                self.assertEqual(clusters[fields["cluster"]], expected, record["name"])
            else:
                self.assertNotIn("cluster", fields, record["name"])
            if "Hetzner" in PROVIDERS[doctype]:
                self.assertEqual(fields["provider"], expected, record["name"])
            else:
                self.assertEqual(fields["provider"], "Generic", record["name"])

    def test_default_is_bare_metal_in_generic_cluster(self):
        records = self.inv.render(self.data, DOMAIN)
        self.check_records(records, cloud=set())
        self.assertEqual([r["name"] for r in by_doctype(records, "Cluster")], ["Generic"])

    def test_cloud_servers_go_to_hetzner_cluster(self):
        cloud = {"f1", "r1", "monitor1"}
        records = self.inv.render(self.data, DOMAIN, cloud=cloud)
        self.check_records(records, cloud=cloud)
        self.assertEqual(sorted(r["name"] for r in by_doctype(records, "Cluster")), ["Generic", "Hetzner"])

    def test_unknown_cloud_hostname_is_refused(self):
        with self.assertRaises(ValueError):
            self.inv.render(self.data, DOMAIN, cloud={"zz9"})


class ValidationTest(unittest.TestCase):
    """A broken inventory is refused before any record is printed."""

    def setUp(self):
        self.inv = load()
        self.data = json.loads(INVENTORY.read_text(encoding="utf-8"))

    def broken(self, change):
        inventory = copy.deepcopy(self.data)
        change(inventory["servers"])
        with self.assertRaises(ValueError):
            self.inv.render(inventory, DOMAIN)

    def test_missing_server_type_is_refused(self):
        self.broken(lambda servers: servers.remove(next(s for s in servers if s["doctype"] == "Log Server")))

    def test_two_new_site_servers_are_refused(self):
        def change(servers):
            build = next(s for s in servers if s["fields"].get("use_for_build"))
            build["fields"]["use_for_new_sites"] = 1

        self.broken(change)

    def test_arm_build_server_is_refused(self):
        def change(servers):
            next(s for s in servers if s["fields"].get("use_for_build"))["fields"]["platform"] = "arm64"

        self.broken(change)

    def test_link_to_missing_proxy_is_refused(self):
        def change(servers):
            next(s for s in servers if s["hostname"] == "f1")["fields"]["proxy_server"] = "n9"

        self.broken(change)

    def test_duplicate_hostname_is_refused(self):
        self.broken(lambda servers: servers.append(copy.deepcopy(servers[0])))

    def test_secret_field_is_refused(self):
        def change(servers):
            servers[0]["fields"]["agent_password"] = "not-a-real-secret"

        self.broken(change)

    def test_bad_domain_is_refused(self):
        for domain in ("", "Example.Test", "a..b", "-x.test"):
            with self.subTest(domain=domain), self.assertRaises(ValueError):
                self.inv.render(self.data, domain)


class CommandLineTest(unittest.TestCase):
    """The script prints the records as JSON and does not connect to any server."""

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, check=False
        )

    def test_prints_records(self):
        out = self.run_script("--domain", DOMAIN, "--cloud", "f1")
        self.assertEqual(out.returncode, 0, out.stderr)
        records = json.loads(out.stdout)["records"]
        self.assertEqual(one(records, "Server", "f1")["fields"]["cluster"], "Hetzner")

    def test_bad_input_exits_with_error(self):
        out = self.run_script("--domain", DOMAIN, "--cloud", "zz9")
        self.assertEqual(out.returncode, 2)
        self.assertIn("zz9", out.stderr)


if __name__ == "__main__":
    unittest.main()
