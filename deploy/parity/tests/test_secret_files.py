"""G-112 in the open live-like environment: a secret stays in its own file (AJA-6575).

Run with "deploy/parity/parity.py test" after "parity.py up". The checks are the steps of the
live trial deploy/live/secret_files.py; this file runs them against the real site of the
environment and adds what only a test may do: a real sign-in and a planted secret.
Decision: the "karar" document of AJA-6558, class "dagitim", row G-112.
"""

import json
import os
import sys
import unittest
import uuid
from pathlib import Path

PARITY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(PARITY))
sys.path.insert(0, str(PARITY.parent / "live"))

import parity  # noqa: E402
import secret_files  # noqa: E402

LIVE = os.environ.get("PARITY_LIVE") == "1"
BENCH = "/home/frappe/frappe-bench"
SITE_SECRETS = ["db_password", "keycloak_client_secret", "keycloak_service_client_secret",
                "kimlik_deletion_hmac_key", "mobile_cursor_key"]

# Writes the database password of the site into the named file; the text never leaves the container.
PLANT = r"""
import json, os, sys
site, target = sys.argv[1], sys.argv[2]
held = json.load(open(f"/home/frappe/frappe-bench/sites/{site}/site_config.json"))
with open(target, "w") as stream:
    stream.write("connect failed for password " + held["db_password"] + "\n")
os.chmod(target, 0o644)
"""


def trial(**options):
    return secret_files.run_trial(
        secret_files.Docker(parity.docker_command()), parity.PROJECT, parity.STATE, **options)


def kinds(report):
    return sorted({(finding["kind"], finding["name"]) for finding in report["findings"]})


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class SecretFilesTest(unittest.TestCase):
    """The real site, after a real sign-in: no secret outside its own file."""

    @classmethod
    def setUpClass(cls):
        cls.site = parity.sites()[0]
        cls.docker = secret_files.Docker(parity.docker_command())
        admin = parity.state_value("site.env", "ADMIN_PASSWORD")
        cls.report = trial(sign_in={"user": "Administrator", "password": admin})

    def test_trial_signs_in_with_the_real_administrator_password(self):
        """The password passes through the real sign-in path before the files are read."""
        self.assertEqual(self.report["requests"][self.site]["sign_in"], [200, "Logged In"])

    def test_no_secret_is_outside_its_own_file(self):
        self.assertEqual(self.report["findings"], [])

    def test_trial_knows_every_secret_of_the_environment(self):
        names = set(self.report["secrets"])
        self.assertLessEqual({f"{self.site}:{key}" for key in SITE_SECRETS}, names)
        self.assertLessEqual({"tenant-db.env:MARIADB_ROOT_PASSWORD", "site.env:ADMIN_PASSWORD"}, names)
        self.assertLessEqual({"canary:sign-in", "canary:api-header"}, names)
        self.assertEqual(self.report["short"], [])

    def test_secret_files_are_closed_to_other_accounts(self):
        homes = {home["path"]: home["mode"] for home in self.report["homes"]}
        self.assertEqual(homes[f"{BENCH}/sites/{self.site}/site_config.json"], "0o600")
        self.assertEqual({entry["mode"] for entry in self.report["secret_files"]}, {"0o600"})
        self.assertEqual(sorted(entry["name"] for entry in self.report["secret_files"]),
                         ["site.env", "tenant-db.env", "tenant.env"])

    def test_trial_reads_the_log_files_and_every_container(self):
        """An empty search would pass too, so the test checks what the trial read."""
        services = {"tenant-web", "tenant-socket", "tenant-worker", "tenant-frontend"}
        self.assertEqual(set(self.report["file_checks"]), services)
        web = self.report["file_checks"]["tenant-web"]
        for name in (f"{BENCH}/logs/bench.log", f"{BENCH}/logs/database.log",
                     f"{BENCH}/sites/{self.site}/logs/database.log"):
            self.assertIn(name, web["logs"])
        self.assertGreater(web["files"], 20)
        self.assertGreater(web["processes"], 0)
        self.assertEqual(set(self.report["containers"]), set(parity.STACK_SERVICES + parity.EXTRA_SERVICES))
        self.assertGreater(self.report["containers"]["tenant-web"]["log_lines"], 0)

    def test_wrong_password_and_token_are_refused(self):
        requests = self.report["requests"][self.site]
        self.assertEqual(requests["refused_sign_in"], 401)
        self.assertIn(requests["refused_header"], (401, 403))

    def test_site_files_are_not_served(self):
        served = self.report["requests"][self.site]["served"]
        self.assertGreaterEqual(len(served), 5)
        for entry in served:
            self.assertNotEqual(entry["status"], 200, entry["path"])
            self.assertFalse(entry["leaks"], entry["path"])


@unittest.skipUnless(LIVE, "needs the open environment: deploy/parity/parity.py test")
class PlantedSecretTest(unittest.TestCase):
    """The trial must fail when a secret does fall into a file."""

    def setUp(self):
        self.site = parity.sites()[0]
        self.targets = [f"{BENCH}/logs/planted-{uuid.uuid4().hex}.log",
                        f"{BENCH}/sites/{self.site}/public/files/planted-{uuid.uuid4().hex}.txt"]
        self.addCleanup(parity.compose, "exec", "-T", "tenant-web", "rm", "-f", *self.targets, capture=True)

    def test_planted_database_password_is_found_in_a_log_and_in_a_public_file(self):
        for target in self.targets:
            parity.run_python("tenant-web", PLANT, self.site, target)
        report = trial()
        found = {(finding["name"], finding["where"]) for finding in report["findings"]
                 if finding["kind"] == "file"}
        for target in self.targets:
            self.assertIn((f"{self.site}:db_password", f"tenant-web:{target}"), found)
        text = "\n".join(secret_files.lines(report))
        self.assertIn("FAIL", text)
        self.assertNotIn(self.database_password(), text)
        self.assertNotIn(self.database_password(), json.dumps(report))

    def database_password(self):
        code = ("import json,sys;print(json.load(open(f'/home/frappe/frappe-bench/sites/{sys.argv[1]}"
                "/site_config.json'))['db_password'])")
        return parity.run_python("tenant-web", code, self.site).strip()


if __name__ == "__main__":
    unittest.main()
