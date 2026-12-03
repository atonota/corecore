"""File checks for the live trial of G-112 (deploy/live/secret_files.py, AJA-6575).

These tests need no container. The trial itself runs against the open live-like environment in
deploy/parity/tests/test_secret_files.py.
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "remote"))

import secret_files  # noqa: E402
import settings  # noqa: E402

MADE_UP = "Uydurma-Deneme-Sirri-0123456789"
SITE_MADE_UP = "Baska-Uydurma-Site-Sirri-9876543210"


class SecretNameTest(unittest.TestCase):
    def test_every_secret_of_the_production_lists_is_known_by_its_name(self):
        """A value the list describes as a secret, a key or a password must be searched."""
        missed = []
        for path in sorted((DEPLOY / "settings").glob("*.production.env.example")):
            for entry in settings.parse_list(path):
                described = any(word in str(entry.value).lower() for word in ("sırrı", "parola", "anahtarı"))
                if described and not secret_files.is_secret_name(entry.key):
                    missed.append(f"{path.name}:{entry.key}")
        self.assertEqual(missed, [])

    def test_names_and_addresses_are_not_secrets(self):
        for name in ("keycloak_client_id", "host_name", "FRAPPE_DB_HOST", "keycloak_public_url", "db_name"):
            self.assertFalse(secret_files.is_secret_name(name), name)
        for name in ("db_password", "encryption_key", "kimlik_deletion_hmac_key", "MARIADB_ROOT_PASSWORD"):
            self.assertTrue(secret_files.is_secret_name(name), name)


class SearchTest(unittest.TestCase):
    def test_secret_is_found_plain_in_a_url_and_in_json(self):
        known = {"one": "a b/c+d=e&f\"g-12345"}
        for text in ("x a b/c+d=e&f\"g-12345 y", "pwd=a%20b%2Fc%2Bd%3De%26f%22g-12345",
                     json.dumps({"pwd": known["one"]})):
            self.assertEqual(secret_files.held_in(text, known), ["one"], text)
        self.assertEqual(secret_files.held_in("nothing here", known), [])


class SecretFolderTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def write(self, name, text, mode=0o600):
        path = self.folder / name
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)

    def test_secrets_are_read_by_name_and_an_open_file_is_a_finding(self):
        self.write("tenant-db.env", f"# note\nMARIADB_ROOT_PASSWORD='{MADE_UP}'\nFRAPPE_DB_HOST=tenant-db\n")
        self.write("open.env", "API_TOKEN=short\nSMTP_PASSWORD=<parola>\n", mode=0o644)
        known, files, short, findings = secret_files.read_secret_folder(self.folder)
        self.assertEqual(known, {"tenant-db.env:MARIADB_ROOT_PASSWORD": MADE_UP})
        self.assertEqual(short, ["open.env:API_TOKEN"])
        self.assertEqual([entry["mode"] for entry in files], ["0o644", "0o600"])
        self.assertEqual([(finding["kind"], finding["mode"]) for finding in findings], [("open secret file", "0o644")])

    def test_missing_or_empty_folder_stops_the_trial(self):
        for folder in (self.folder, self.folder / "none"):
            with self.assertRaises(secret_files.TrialError):
                secret_files.read_secret_folder(folder)


class ConfigurationTest(unittest.TestCase):
    """docker inspect: a secret may be only the variable of its own env file."""

    def findings(self, service, env, command=None):
        inspected = {"Config": {"Env": env, "Cmd": command, "Labels": {}}, "Args": [], "Path": "run"}
        found = secret_files.configuration_findings(
            service, inspected, {"tenant-db.env:MARIADB_ROOT_PASSWORD": MADE_UP}, {"site:db_password": SITE_MADE_UP})
        return [(finding["kind"], finding["name"]) for finding in found]

    def test_own_variable_of_the_database_is_allowed(self):
        self.assertEqual(self.findings("tenant-db", [f"MARIADB_ROOT_PASSWORD={MADE_UP}", "LANG=C"]), [])

    def test_other_service_other_variable_and_command_are_findings(self):
        root = "tenant-db.env:MARIADB_ROOT_PASSWORD"
        self.assertEqual(self.findings("mailpit", [f"MARIADB_ROOT_PASSWORD={MADE_UP}"]),
                         [("container environment", root)])
        self.assertEqual(self.findings("tenant-db", [f"DEBUG_NOTE={MADE_UP}"]), [("container environment", root)])
        self.assertEqual(self.findings("tenant-db", [], command=["mariadbd", f"--password={MADE_UP}"]),
                         [("container configuration", root)])
        self.assertEqual(self.findings("tenant-web", [f"DB={SITE_MADE_UP}"]),
                         [("container environment", "site:db_password")])


class ReportTest(unittest.TestCase):
    def report(self, findings):
        return {
            "project": "fs-parity", "sites": ["demo.test"], "containers": {"tenant-web": {"log_lines": 3}},
            "file_checks": {"tenant-web": {"files": 5, "unreadable": 0, "logs": ["/x/bench.log"], "processes": 2}},
            "secret_files": [{"name": "tenant-db.env", "mode": "0o600", "secrets": ["MARIADB_ROOT_PASSWORD"]}],
            "homes": [{"path": "/x/site_config.json", "mode": "0o600", "secrets": ["db_password"]}],
            "requests": {"demo.test": {"refused_sign_in": 401, "refused_header": 401,
                                       "served": [{"path": "/site_config.json", "status": 404, "leaks": False}]}},
            "short": [], "secrets": ["demo.test:db_password"], "findings": findings,
        }

    def test_report_ends_with_pass_or_fail(self):
        self.assertEqual(list(secret_files.lines(self.report([])))[-2:], ["findings: 0", "PASS"])
        finding = {"kind": "file", "name": "demo.test:db_password", "where": "tenant-web:/x/a.log", "mode": "0o644"}
        text = list(secret_files.lines(self.report([finding])))
        self.assertEqual(text[-1], "FAIL")
        self.assertIn("FINDING file: secret demo.test:db_password in tenant-web:/x/a.log (mode 0o644)", text)


class ScriptTest(unittest.TestCase):
    def test_script_uses_only_the_standard_library_and_its_probes_are_python(self):
        tree = ast.parse((DEPLOY / "live/secret_files.py").read_text(encoding="utf-8"))
        imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                    for alias in node.names}
        imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(imported, set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else imported)
        for probe in (secret_files.FILE_PROBE, secret_files.HTTP_PROBE):
            ast.parse(probe)

    def test_script_stops_with_a_message_when_the_folder_is_missing(self):
        finished = subprocess.run(
            [sys.executable, "-I", str(DEPLOY / "live/secret_files.py"), "--project", "none",
             "--secret-folder", "/nonexistent-secret-folder", "--docker", "false"],
            capture_output=True, text=True, check=False)
        self.assertEqual(finished.returncode, 2)
        self.assertIn("secret-files:", finished.stderr)

    def test_site_setup_takes_the_database_password_out_of_the_logs(self):
        """Frappe logs CREATE USER with the password; site_setup.py removes it (parity test proves it)."""
        text = (DEPLOY / "parity/site_setup.py").read_text(encoding="utf-8")
        self.assertIn('glob("database.log*")', text)
        self.assertIn('config["db_password"]', text)


class ParityCommandTest(unittest.TestCase):
    def load(self, tag=None):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import parity; print(parity.LOCAL_TAG, sorted(parity.TRIALS))"
        environment = {key: text for key, text in os.environ.items() if key != "PARITY_LOCAL_TAG"}
        if tag is not None:
            environment["PARITY_LOCAL_TAG"] = tag
        return subprocess.run([sys.executable, "-I", "-B", "-c", code, str(DEPLOY / "parity")],
                              capture_output=True, text=True, check=True, env=environment).stdout.split()

    def test_each_checkout_may_build_under_its_own_tag(self):
        """One shared tag lets a second build take the pinned image away from the first checkout."""
        self.assertEqual(self.load()[0], "fs-parity-tenant:local")
        self.assertEqual(self.load("")[0], "fs-parity-tenant:local")
        self.assertEqual(self.load("fs-parity-tenant:aja0")[0], "fs-parity-tenant:aja0")

    def test_every_trial_names_a_script_of_the_live_folder(self):
        self.assertEqual(self.load()[1:], ["['secret-files']"])
        self.assertTrue((DEPLOY / "live/secret_files.py").is_file())
        self.assertTrue(os.access(DEPLOY / "live/secret_files.py", os.X_OK))


if __name__ == "__main__":
    unittest.main()
