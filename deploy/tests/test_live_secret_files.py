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


class FileProbeTest(unittest.TestCase):
    """The file search of the trial on a made-up bench: only a whole path may be left out."""

    FORMER_NAMES = ("apps", "env", "node_modules", "assets", ".git", "__pycache__")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(os.path.realpath(folder.name))
        self.bench = self.root / "bench"
        self.site = self.bench / "sites" / "demo.test"
        self.site.mkdir(parents=True)
        config = self.site / "site_config.json"
        config.write_text(json.dumps({"db_password": SITE_MADE_UP, "db_name": "demo"}), encoding="utf-8")
        config.chmod(0o600)

    def plant(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"connect failed for password {SITE_MADE_UP}\n", encoding="utf-8")
        return str(path)

    def probe(self, skipped):
        task = {"name_rule": secret_files.NAME_RULE, "shortest": secret_files.SHORTEST, "secrets": {},
                "roots": [str(self.root)], "skipped": [str(path) for path in skipped]}
        finished = subprocess.run(
            [sys.executable, "-I", "-c", secret_files.FILE_PROBE], input=json.dumps(task), capture_output=True,
            text=True, check=True, env={**os.environ, "ATONOTA_SITES_PATH": str(self.bench / "sites")})
        return json.loads(finished.stdout)

    def test_folder_name_alone_never_hides_a_secret(self):
        """QA of AJA-6575: a secret under public/files/assets was served and the trial said PASS."""
        planted = []
        for name in self.FORMER_NAMES:
            planted.append(self.plant(self.site / "public" / "files" / name / "planted.txt"))
            planted.append(self.plant(self.site / "private" / "files" / name / "planted.txt"))
            planted.append(self.plant(self.bench / "logs" / name / "planted.log"))
            planted.append(self.plant(self.root / "tmp" / name / "deep" / "planted.log"))
        planted.append(self.plant(self.bench / "sites" / "assets" / "planted.txt"))
        report = self.probe([self.bench / "apps", self.bench / "env"])
        found = {finding["where"] for finding in report["findings"] if finding["kind"] == "file"}
        self.assertEqual(sorted(set(planted) - found), [])

    def test_only_the_named_whole_path_is_left_out_and_the_report_names_it(self):
        inside = self.plant(self.bench / "apps" / "frappe" / "planted.txt")
        same_name = self.plant(self.site / "public" / "apps" / "planted.txt")
        report = self.probe([self.bench / "apps", self.bench / "env"])
        found = {finding["where"] for finding in report["findings"]}
        self.assertNotIn(inside, found)
        self.assertIn(same_name, found)
        # bench/env does not exist here; the report names only what the search did leave out.
        self.assertEqual(report["skipped"], [str(self.bench / "apps")])

    def test_link_to_a_folder_or_a_file_outside_the_searched_folders_is_followed(self):
        """sites/assets of the bench is such a link; a link must not hide its target."""
        searched, outside = self.root / "bench", self.root / "elsewhere"
        in_folder = self.plant(outside / "folder" / "planted.txt")
        in_file = self.plant(outside / "single.txt")
        in_code = self.plant(self.bench / "apps" / "frappe" / "public" / "planted.txt")
        (searched / "sites" / "assets").symlink_to(outside / "folder")
        (searched / "logs").mkdir()
        (searched / "logs" / "linked.log").symlink_to(outside / "single.txt")
        (searched / "sites" / "code").symlink_to(self.bench / "apps" / "frappe" / "public")
        task_root, self.root = self.root, searched
        report = self.probe([self.bench / "apps"])
        self.root = task_root
        found = {finding["where"] for finding in report["findings"]}
        self.assertIn(in_folder, found)
        self.assertIn(str(searched / "logs" / "linked.log"), found)
        self.assertNotIn(in_file, found)
        # A link into the code opens that folder to the search (QA of AJA-6575, AJA-6761).
        self.assertIn(in_code, found)

    def test_public_folder_behind_a_link_of_sites_assets_is_read(self):
        """QA of AJA-6575: the site served apps/frappe/frappe/public/<file> as /assets/frappe/<file>."""
        public = self.bench / "apps" / "frappe" / "frappe" / "public"
        served = self.plant(public / "deep" / "planted.txt")
        code = self.plant(self.bench / "apps" / "frappe" / "frappe" / "planted.py")
        (self.bench / "assets").mkdir()
        (self.bench / "assets" / "frappe").symlink_to(public)
        # A link back to the folder itself must not send the search round and round.
        (public / "again").symlink_to(public)
        (self.bench / "sites" / "assets").symlink_to(self.bench / "assets")
        report = self.probe([self.bench / "apps", self.bench / "env"])
        found = {finding["where"] for finding in report["findings"] if finding["kind"] == "file"}
        self.assertIn(served, found)
        # The rest of the code stays left out, and the report still says so.
        self.assertNotIn(code, found)
        self.assertEqual(report["skipped"], [str(self.bench / "apps")])

    def test_file_link_into_a_left_out_folder_is_read(self):
        """The walk never reads the target at its own place, so the link must not hide it."""
        self.plant(self.bench / "apps" / "frappe" / "single.txt")
        link = self.site / "public" / "files" / "linked.txt"
        link.parent.mkdir(parents=True)
        link.symlink_to(self.bench / "apps" / "frappe" / "single.txt")
        report = self.probe([self.bench / "apps"])
        self.assertIn(str(link), {finding["where"] for finding in report["findings"] if finding["kind"] == "file"})

    def test_trial_reads_the_shared_memory_folder(self):
        """QA of AJA-6575: any account can write /dev/shm and the trial did not read it."""
        self.assertIn("/dev/shm", secret_files.SEARCHED_FOLDERS)

    @unittest.skipIf(os.geteuid() == 0, "root reads a closed folder")
    def test_closed_folder_is_a_finding_when_the_account_can_write_its_parent(self):
        """QA of AJA-6575: a secret lay in a folder with mode 000 and the trial did not name it."""
        hidden = self.bench / "logs" / "closed"
        self.plant(hidden / "planted.log")
        image = self.root / "image"
        (image / "closed").mkdir(parents=True)
        for folder, mode in ((hidden, 0), (image / "closed", 0), (image, 0o555)):
            folder.chmod(mode)
            self.addCleanup(folder.chmod, 0o755)
        report = self.probe([self.bench / "apps"])
        closed = [(finding["where"], finding["name"]) for finding in report["findings"]
                  if finding["kind"] == "unreadable folder"]
        # A closed folder of the image, in a folder the account cannot write, is only named.
        self.assertEqual(closed, [(str(hidden), "-")])
        self.assertEqual(report["closed"], sorted([str(hidden), str(image / "closed")]))

    def test_trial_leaves_out_only_the_code_and_the_python_of_the_bench(self):
        self.assertEqual(secret_files.SKIPPED_FOLDERS,
                         ["/home/frappe/frappe-bench/apps", "/home/frappe/frappe-bench/env"])
        self.assertIn('"skipped": SKIPPED_FOLDERS', (DEPLOY / "live/secret_files.py").read_text(encoding="utf-8"))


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
            "file_checks": {"tenant-web": {"files": 5, "unreadable": 0, "logs": ["/x/bench.log"], "processes": 2,
                                           "skipped": ["/x/apps"], "closed": ["/x/closed"]}},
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

    def test_report_names_the_folders_that_were_not_read(self):
        self.assertIn("      not read /x/apps", list(secret_files.lines(self.report([]))))

    def test_report_names_the_folders_that_the_bench_account_cannot_read(self):
        self.assertIn("      closed to the bench account /x/closed", list(secret_files.lines(self.report([]))))


class DockerBytesTest(unittest.TestCase):
    def test_run_bytes_hands_on_every_byte_that_the_command_printed(self):
        # Reading as text would turn "\\r" into a line end and the byte 0xff into another sign.
        echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read() + b'one\\rtwo\\xff\\r\\nend')"
        docker = secret_files.Docker((sys.executable, "-I", "-c", echo))
        self.assertEqual(docker.run_bytes(bytes_input=b"in\r\n"), b"in\r\none\rtwo\xff\r\nend")

    def test_run_bytes_stops_with_the_complaint_of_a_command_that_failed(self):
        # The complaint is the end of what the command wrote as its error: 400 signs at most.
        failing = "import sys; sys.stderr.buffer.write(b'x' * 500 + b' no \\xff bench\\n'); sys.exit(3)"
        docker = secret_files.Docker((sys.executable, "-I", "-c", failing))
        with self.assertRaises(secret_files.TrialError) as stopped:
            docker.run_bytes("exec", "-i", "aaa", bytes_input=b"")
        self.assertEqual(str(stopped.exception), "docker exec -i failed: " + "x" * 389 + " no \ufffd bench")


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
        trials = "['backup-encryption', 'desk-policy', 'secret-files', 'turkey-defaults']"
        self.assertEqual(" ".join(self.load()[1:]), trials)
        self.assertTrue((DEPLOY / "live/secret_files.py").is_file())
        self.assertTrue(os.access(DEPLOY / "live/secret_files.py", os.X_OK))


if __name__ == "__main__":
    unittest.main()
