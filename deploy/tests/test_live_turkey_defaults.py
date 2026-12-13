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
    """Answers the docker calls of the trial with a made-up probe report."""

    def __init__(self, command=("docker",), sites=None):
        self.command = list(command)
        self.sites = {SITE: right_site()} if sites is None else sites
        self.calls = []

    def run(self, *arguments, text_input=None):
        self.calls.append((arguments, text_input))
        if arguments[0] == "ps":
            return types.SimpleNamespace(stdout="aaa tenant-web\nbbb tenant-frontend\n")
        if arguments[0] == "inspect":
            return types.SimpleNamespace(stdout="sha256:made-up\n")
        printed = "a line of the bench\n" + json.dumps({"sites": self.sites}) + "\n"
        return types.SimpleNamespace(stdout=printed)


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

    def test_every_site_is_judged(self):
        second = right_site()
        second["defaults"]["currency"] = "USD"
        found = turkey_defaults.findings_of({"sites": {"a.test": right_site(), "b.test": second}})
        self.assertEqual([(finding["site"], finding["kind"]) for finding in found],
                         [("b.test", "wrong default")])


class ProbeTest(unittest.TestCase):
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
        self.assertIn("destroy", {node.func.attr for node in ast.walk(closing[0].finalbody[0])
                                  if isinstance(node, ast.Call)})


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

    def test_environment_knows_the_trial_and_its_script_can_run(self):
        import parity

        self.assertEqual(parity.TRIALS["turkey-defaults"], "turkey_defaults.py")
        self.assertNotIn("turkey-defaults", parity.NEEDS_SECRET_FOLDER)
        self.assertTrue(os.access(DEPLOY / "live" / parity.TRIALS["turkey-defaults"], os.X_OK))


if __name__ == "__main__":
    unittest.main()
