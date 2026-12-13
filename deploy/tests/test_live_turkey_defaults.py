# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-41 (deploy/live/turkey_defaults.py).

These tests need no container. The trial itself runs against the open live-like environment in
deploy/parity/tests/test_turkey_defaults.py.
"""

import ast
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "parity"))

import secret_files  # noqa: E402
import turkey_defaults  # noqa: E402

SITE = "demo.test"
SETUP = DEPLOY.parent / "apps/platform_core/platform_core/config/turkey_setup.py"
# Calls that change a site. The probe of the trial may hold none of them.
WRITERS = {"set_single_value", "set_default", "set_value", "commit", "save", "insert", "delete", "sql"}


def right_site(brand="Acme"):
    """What the probe reports about a site that holds every default."""
    return {
        "settings": dict(turkey_defaults.EXPECTED),
        "defaults": dict(turkey_defaults.EXPECTED),
        "language": "en-GB",
        "brand": brand,
        "app_name": brand,
        "erpnext": True,
        "company": {"country": "Türkiye", "default_currency": "TRY", "currency_enabled": True},
    }


def report_of(entry):
    return {"project": "made-up", "sites": {SITE: entry}}


class FakeDocker:
    """Answers the docker calls of the trial with a made-up probe report.

    A line of running is "<id> <service>" for a container of the service, "<id> <service> True"
    for a container that "compose run" started, and "<id>" for a container without a service.
    Every container belongs to the project made-up.
    """

    def __init__(self, command=("docker",), sites=None, running="aaa tenant-web\nbbb tenant-frontend\n"):
        self.command = list(command)
        self.running = running
        self.sites = {SITE: right_site()} if sites is None else sites
        self.calls = []

    def listed(self, arguments):
        """What docker ps prints for these arguments: it follows the label filters."""
        asked = [word[len("label="):].split("=", 1) for word in arguments if word.startswith("label=")]
        printed = []
        for line in filter(None, self.running.split("\n")):
            identifier, *more = line.split()
            labels = {"com.docker.compose.project": "made-up"}
            if more:
                labels["com.docker.compose.service"] = more[0]
                labels["com.docker.compose.oneoff"] = more[1] if more[1:] else "False"
            if all(labels.get(name) == held for name, held in asked):
                printed.append(identifier)
        return "".join(identifier + "\n" for identifier in printed)

    def run(self, *arguments, text_input=None):
        self.calls.append((arguments, text_input))
        if arguments[0] == "ps":
            return types.SimpleNamespace(stdout=self.listed(arguments))
        if arguments[0] == "inspect":
            return types.SimpleNamespace(stdout="sha256:made-up\n")
        printed = "a line of the bench\n" + json.dumps({"sites": self.sites}) + "\n"
        return types.SimpleNamespace(stdout=printed)


class FakeBench:
    """Stands in for the frappe module. One site fails at the step that the test names."""

    def __init__(self, failing_site="", failing_step=""):
        self.failing_site, self.failing_step = failing_site, failing_step
        self.site = ""
        self.closed = []
        self.db = self
        self.conf = {"identity_brand_name": "Acme"}

    def fail_at(self, step):
        # "read+close" names two steps.
        if self.site == self.failing_site and step in self.failing_step.split("+"):
            if step == "close":
                raise RuntimeError("db.internal.example did not close")
            raise ConnectionError("db.internal.example refused the connection")

    def init(self, site):
        self.site = site
        self.fail_at("open")

    def connect(self):
        self.fail_at("connect")

    def destroy(self):
        self.closed.append(self.site)
        self.fail_at("close")

    def get_single_value(self, doctype, name, cache=True):
        self.fail_at("read")
        if cache:
            raise AssertionError("the reading must not come from the cache")
        if doctype == "Global Defaults":
            return {"country": "Türkiye", "default_currency": "TRY"}[name]
        return {"language": "en-GB", "app_name": "Acme"}.get(name) or turkey_defaults.EXPECTED[name]

    def get_default(self, name):
        return turkey_defaults.EXPECTED[name]

    def get_value(self, doctype, name, field):
        return 1 if (doctype, name, field) == ("Currency", "TRY", "enabled") else 0

    def get_installed_apps(self):
        return ["frappe", "erpnext"]


class ExpectedTableTest(unittest.TestCase):
    def written_by_the_app(self):
        tree = ast.parse(SETUP.read_text(encoding="utf-8"))
        tables = [node for node in tree.body if isinstance(node, ast.Assign)
                  and [getattr(target, "id", "") for target in node.targets] == ["SYSTEM_SETTINGS"]]
        self.assertEqual(len(tables), 1)
        return ast.literal_eval(tables[0].value)

    def test_trial_expects_what_the_app_writes(self):
        self.assertEqual(turkey_defaults.EXPECTED, self.written_by_the_app())

    def test_trial_expects_ten_fields_and_no_language(self):
        self.assertEqual(len(turkey_defaults.EXPECTED), 10)
        self.assertNotIn("language", turkey_defaults.EXPECTED)

    def test_company_defaults_come_from_the_same_table(self):
        self.assertEqual((turkey_defaults.COUNTRY, turkey_defaults.CURRENCY), ("Türkiye", "TRY"))


class FindingsTest(unittest.TestCase):
    def kinds(self, entry):
        return [finding["kind"] for finding in turkey_defaults.findings_of(report_of(entry))]

    def test_site_with_every_default_has_no_finding(self):
        self.assertEqual(turkey_defaults.findings_of(report_of(right_site())), [])

    def test_each_wrong_setting_is_one_finding_that_names_the_field(self):
        for name in turkey_defaults.EXPECTED:
            with self.subTest(name=name):
                entry = right_site()
                entry["settings"][name] = "other"
                found = turkey_defaults.findings_of(report_of(entry))
                self.assertEqual([finding["kind"] for finding in found], ["wrong setting"])
                self.assertIn(f"System Settings {name} is 'other'", found[0]["what"])
                self.assertEqual(found[0]["site"], SITE)

    def test_each_wrong_default_is_one_finding_that_names_the_default(self):
        for name in turkey_defaults.EXPECTED:
            with self.subTest(name=name):
                entry = right_site()
                entry["defaults"][name] = ""
                found = turkey_defaults.findings_of(report_of(entry))
                self.assertEqual([finding["kind"] for finding in found], ["wrong default"])
                self.assertIn(f"the site default {name} is ''", found[0]["what"])

    def test_missing_setting_is_a_finding(self):
        entry = right_site()
        del entry["settings"]["time_zone"]
        self.assertEqual(self.kinds(entry), ["wrong setting"])

    def test_wizard_precision_is_a_finding(self):
        # The setup wizard writes three decimal places for this country.
        entry = right_site()
        entry["settings"]["float_precision"] = "3"
        self.assertEqual(self.kinds(entry), ["wrong setting"])

    def test_wrong_company_country_is_a_finding(self):
        entry = right_site()
        entry["company"]["country"] = "Turkey"
        self.assertEqual(self.kinds(entry), ["wrong company default"])

    def test_wrong_company_currency_is_a_finding(self):
        entry = right_site()
        entry["company"]["default_currency"] = "USD"
        self.assertEqual(self.kinds(entry), ["wrong company default"])

    def test_disabled_currency_is_a_finding(self):
        entry = right_site()
        entry["company"]["currency_enabled"] = False
        self.assertEqual(self.kinds(entry), ["currency off"])

    def test_site_with_erpnext_and_no_company_reading_is_a_finding(self):
        entry = right_site()
        del entry["company"]
        self.assertEqual(self.kinds(entry), ["not read"])

    def test_site_without_erpnext_needs_no_company_defaults(self):
        entry = right_site()
        del entry["company"]
        entry["erpnext"] = False
        self.assertEqual(self.kinds(entry), [])

    def test_other_app_name_than_the_brand_is_a_finding(self):
        entry = right_site()
        entry["app_name"] = "Frappe"
        self.assertEqual(self.kinds(entry), ["wrong brand name"])

    def test_site_without_a_brand_keeps_its_app_name(self):
        entry = right_site(brand="")
        entry["app_name"] = "Frappe"
        self.assertEqual(self.kinds(entry), [])

    def test_language_of_the_site_is_never_a_finding(self):
        for language in ("en-GB", "tr", ""):
            with self.subTest(language=language):
                entry = right_site()
                entry["language"] = language
                self.assertEqual(self.kinds(entry), [])

    def test_site_that_could_not_be_read_is_one_finding_and_the_other_site_is_judged(self):
        wrong = right_site()
        wrong["settings"]["currency"] = "USD"
        report = {"sites": {"a.test": {"unreadable": "OperationalError"}, "b.test": wrong}}
        found = [(finding["kind"], finding["site"], finding["what"])
                 for finding in turkey_defaults.findings_of(report)]
        self.assertEqual(found, [
            ("not read", "a.test", "the site could not be read (OperationalError)"),
            ("wrong setting", "b.test", "System Settings currency is 'USD', not 'TRY'"),
        ])

    def test_every_site_is_judged(self):
        second = right_site()
        second["defaults"]["currency"] = "USD"
        found = turkey_defaults.findings_of({"sites": {"a.test": right_site(), "b.test": second}})
        self.assertEqual([(finding["site"], finding["kind"]) for finding in found],
                         [("b.test", "wrong default")])


class ReadSitesTest(unittest.TestCase):
    SITES = ["a.test", "b.test", "c.test"]
    TASK = {"names": sorted(turkey_defaults.EXPECTED), "currency": "TRY"}

    def reading(self, bench):
        return turkey_defaults.read_sites(bench, self.TASK, dict.fromkeys(self.SITES, ""))

    @staticmethod
    def looking(answers):
        """Stands in for os.stat: an error class in <answers> is raised for its settings file."""

        def look(path):
            answer = answers[path.partition("/")[0]]
            if answer is not None:
                raise answer("made-up")
            if not path.endswith("/site_config.json"):
                raise AssertionError(path)

        return look

    def test_folder_with_a_settings_file_is_a_site_and_other_names_are_not(self):
        answers = {"b.test": None, "assets": FileNotFoundError, "apps.txt": NotADirectoryError,
                   "a.test": None}
        found = turkey_defaults.find_sites(answers, self.looking(answers))
        self.assertEqual(found, {"a.test": "", "b.test": ""})
        self.assertEqual(list(found), ["a.test", "b.test"])

    def test_folder_whose_settings_file_cannot_be_looked_at_stays_and_is_never_opened(self):
        answers = {"a.test": None, "locked.test": PermissionError, "c.test": None}
        found = turkey_defaults.find_sites(answers, self.looking(answers))
        self.assertEqual(found, {"a.test": "", "c.test": "", "locked.test": "PermissionError"})
        bench = FakeBench()
        report = turkey_defaults.read_sites(bench, self.TASK, found)
        self.assertEqual(report["sites"]["locked.test"], {"unreadable": "PermissionError"})
        self.assertEqual(report["sites"]["c.test"], right_site())
        self.assertEqual(bench.closed, ["a.test", "c.test"])
        kinds = [(finding["kind"], finding["site"]) for finding in turkey_defaults.findings_of(report)]
        self.assertEqual(kinds, [("not read", "locked.test")])

    def test_reading_of_right_sites_has_no_finding(self):
        bench = FakeBench()
        report = self.reading(bench)
        self.assertEqual(report["sites"], {site: right_site() for site in self.SITES})
        self.assertEqual(turkey_defaults.findings_of(report), [])
        self.assertEqual(bench.closed, self.SITES)

    def test_reading_goes_on_after_a_site_that_fails(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="b.test", failing_step=step)
                report = self.reading(bench)
                unreadable = {"unreadable": "ConnectionError"}
                self.assertEqual(
                    report["sites"], {"a.test": right_site(), "b.test": unreadable, "c.test": right_site()})
                self.assertEqual(bench.closed, self.SITES)

    def test_site_that_cannot_be_closed_is_unreadable_and_the_next_site_is_read(self):
        bench = FakeBench(failing_site="b.test", failing_step="close")
        report = self.reading(bench)
        self.assertEqual(report["sites"], {
            "a.test": right_site(), "b.test": {"unreadable": "RuntimeError"}, "c.test": right_site()})
        self.assertEqual(bench.closed, self.SITES)

    def test_site_that_fails_at_reading_and_at_closing_keeps_the_error_of_the_reading(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="a.test", failing_step=step + "+close")
                report = self.reading(bench)
                self.assertEqual(report["sites"], {
                    "a.test": {"unreadable": "ConnectionError"}, "b.test": right_site(),
                    "c.test": right_site()})
                self.assertNotIn("db.internal.example", json.dumps(report))

    def test_settings_file_that_is_a_link_without_a_target_still_makes_a_site(self):
        with tempfile.TemporaryDirectory() as folder:
            sites = Path(folder)
            for name in ("a.test", "broken.test", "assets"):
                (sites / name).mkdir()
            (sites / "a.test" / "site_config.json").write_text("{}", encoding="utf-8")
            (sites / "broken.test" / "site_config.json").symlink_to(sites / "gone.json")
            (sites / "apps.txt").write_text("", encoding="utf-8")

            def look(path):
                return os.lstat(sites / path)

            self.assertEqual(turkey_defaults.find_sites(os.listdir(sites), look),
                             {"a.test": "", "broken.test": ""})

    def test_report_of_an_unreadable_site_holds_the_kind_of_the_error_and_not_its_text(self):
        report = self.reading(FakeBench(failing_site="a.test", failing_step="connect"))
        self.assertNotIn("db.internal.example", json.dumps(report))
        self.assertEqual(report["sites"]["a.test"], {"unreadable": "ConnectionError"})


class ProbeTest(unittest.TestCase):
    def test_probe_carries_the_reading_function_and_calls_it(self):
        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        defined = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        self.assertEqual(defined, ["find_sites", "read_sites"])
        called = {node.func.id for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertLessEqual({"find_sites", "read_sites"}, called)
        used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        # os.stat follows a link, so a settings file without a target would look like no file.
        self.assertIn("lstat", used)
        self.assertEqual(used & {"isfile", "stat", "exists"}, set())

    def test_probe_is_python_that_writes_nothing(self):
        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        called = {node.func.attr for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        self.assertEqual(called & WRITERS, set())
        self.assertIn("get_single_value", called)
        self.assertIn("get_default", called)

    def test_probe_closes_every_site_it_opens(self):
        tree = ast.parse(turkey_defaults.SETTINGS_PROBE)
        closing = [node for node in ast.walk(tree) if isinstance(node, ast.Try) and node.finalbody]
        self.assertEqual(len(closing), 1)
        called_at_the_end = {node.func.id for node in ast.walk(closing[0].finalbody[0])
                             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertEqual(called_at_the_end, {"close"})
        closer = [node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "close"]
        self.assertEqual(len(closer), 1)
        self.assertIn("destroy", {node.func.attr for node in ast.walk(closer[0])
                                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)})


class RunTrialTest(unittest.TestCase):
    def record_of(self, entry):
        trial_report = turkey_defaults.run_trial(FakeDocker(sites={SITE: entry}), "made-up")
        return list(turkey_defaults.lines(trial_report))

    def test_trial_runs_the_probe_in_tenant_web_with_the_ten_names(self):
        docker = FakeDocker()
        report = turkey_defaults.run_trial(docker, "made-up")
        arguments, sent = docker.calls[-1]
        self.assertEqual(arguments, ("exec", "-i", "aaa", secret_files.BENCH_PYTHON, "-I", "-c",
                                     turkey_defaults.SETTINGS_PROBE))
        self.assertEqual(json.loads(sent), {"names": sorted(turkey_defaults.EXPECTED), "currency": "TRY"})
        self.assertEqual(report["project"], "made-up")
        self.assertEqual(report["findings"], [])

    def test_trial_needs_only_the_tenant_web_container(self):
        # eee is a one-off container of the same service, ddd has no service.
        docker = FakeDocker(running="ccc tenant-db\nddd\neee tenant-web True\naaa tenant-web\n")
        report = turkey_defaults.run_trial(docker, "made-up")
        self.assertEqual(report["findings"], [])
        self.assertEqual(docker.calls[-1][0][:3], ("exec", "-i", "aaa"))
        self.assertEqual([arguments[0] for arguments, _ in docker.calls], ["ps", "exec"])
        self.assertEqual(docker.calls[0][0], (
            "ps", "--filter", "label=com.docker.compose.project=made-up",
            "--filter", "label=com.docker.compose.service=tenant-web",
            "--filter", "label=com.docker.compose.oneoff=False", "--format", "{{.ID}}"))

    def test_project_without_tenant_web_stops_the_trial(self):
        for running in ("bbb tenant-frontend\n", "eee tenant-web True\nddd\n", ""):
            with self.subTest(running=running):
                with self.assertRaisesRegex(secret_files.TrialError, "runs no tenant-web container"):
                    turkey_defaults.run_trial(FakeDocker(running=running), "made-up")
        with self.assertRaisesRegex(secret_files.TrialError, "the project other runs no tenant-web"):
            turkey_defaults.run_trial(FakeDocker(), "other")

    def test_record_says_when_the_company_defaults_of_a_site_with_erpnext_were_not_read(self):
        entry = right_site()
        del entry["company"]
        record = self.record_of(entry)
        self.assertIn(
            f"4/5 company defaults of {SITE}: ERPNext is installed, but the defaults were not read", record)
        self.assertEqual(record[-1], "FAIL")

    def test_bench_without_a_site_stops_the_trial(self):
        with self.assertRaisesRegex(secret_files.TrialError, "no site"):
            turkey_defaults.run_trial(FakeDocker(sites={}), "made-up")

    def test_record_of_a_right_site_ends_with_pass(self):
        record = list(turkey_defaults.lines(turkey_defaults.run_trial(FakeDocker(), "made-up")))
        self.assertEqual(record[-2:], ["findings: 0", "PASS"])
        self.assertIn(f"2/5 System Settings of {SITE}: 10 of 10 fields hold the expected text", record)
        self.assertIn(f"3/5 site defaults of {SITE}: 10 of 10 defaults hold the expected text", record)
        self.assertIn(
            f"4/5 company defaults of {SITE}: country Türkiye; currency TRY; TRY enabled: yes", record)
        self.assertIn(f"5/5 brand name of {SITE}: app_name holds the brand name: yes", record)
        self.assertIn(f"      language of {SITE}: en-GB (not judged, decision 44)", record)

    def test_record_of_a_wrong_site_names_the_finding_and_ends_with_fail(self):
        entry = right_site()
        entry["settings"]["date_format"] = "mm-dd-yyyy"
        record = self.record_of(entry)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])
        self.assertIn(f"2/5 System Settings of {SITE}: 9 of 10 fields hold the expected text", record)
        self.assertIn(
            f"FINDING wrong setting: {SITE}: System Settings date_format is 'mm-dd-yyyy', not 'dd.mm.yyyy'",
            record)

    def test_record_names_the_site_that_could_not_be_read_and_ends_with_fail(self):
        docker = FakeDocker(sites={"a.test": {"unreadable": "OperationalError"}, "b.test": right_site()})
        record = list(turkey_defaults.lines(turkey_defaults.run_trial(docker, "made-up")))
        self.assertIn("2/5 System Settings of a.test: the site could not be read (OperationalError)", record)
        self.assertIn("2/5 System Settings of b.test: 10 of 10 fields hold the expected text", record)
        self.assertEqual([line for line in record if " of a.test" in line and line[0] in "345"], [])
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_says_which_steps_had_nothing_to_read(self):
        entry = right_site(brand="")
        del entry["company"]
        entry["erpnext"] = False
        record = self.record_of(entry)
        self.assertIn(f"4/5 company defaults of {SITE}: ERPNext is not installed; nothing to read", record)
        self.assertIn(
            f"5/5 brand name of {SITE}: the site settings hold no brand name; nothing to compare", record)
        self.assertEqual(record[-1], "PASS")


class CommandTest(unittest.TestCase):
    def ended(self, sites):
        printed, complained = io.StringIO(), io.StringIO()
        made = copy.deepcopy(sites)
        with mock.patch.object(turkey_defaults, "Docker", lambda command: FakeDocker(command, made)), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up", "--docker", "docker --context other"])
        return code, printed.getvalue(), complained.getvalue()

    def test_right_site_ends_with_zero(self):
        code, printed, _complained = self.ended({SITE: right_site()})
        self.assertEqual((code, printed.splitlines()[-1]), (0, "PASS"))

    def test_wrong_site_ends_with_one(self):
        entry = right_site()
        entry["defaults"]["time_zone"] = "UTC"
        code, printed, _complained = self.ended({SITE: entry})
        self.assertEqual((code, printed.splitlines()[-1]), (1, "FAIL"))

    def test_trial_that_cannot_run_ends_with_two(self):
        code, printed, complained = self.ended({})
        self.assertEqual((code, printed), (2, ""))
        self.assertIn("turkey-defaults: the tenant bench has no site", complained)

        # A docker command that does not exist reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = turkey_defaults.main(["--project", "made-up", "--docker", "/no-such-folder/docker"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "turkey-defaults: the docker command did not start (FileNotFoundError)\n")

    def test_environment_knows_the_trial_and_its_script_can_run(self):
        import parity

        self.assertEqual(parity.TRIALS["turkey-defaults"], "turkey_defaults.py")
        self.assertNotIn("turkey-defaults", parity.NEEDS_SECRET_FOLDER)
        self.assertTrue(os.access(DEPLOY / "live" / parity.TRIALS["turkey-defaults"], os.X_OK))


if __name__ == "__main__":
    unittest.main()
