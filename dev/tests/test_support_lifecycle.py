"""G-151 support lifecycle data, monthly report and upgrade schedule."""

import copy
import datetime
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEV = Path(__file__).resolve().parents[1]
SCRIPT = DEV / "support_lifecycle.py"
DATA = DEV / "support_lifecycle.json"
AS_OF = datetime.date(2026, 12, 2)


def load_module():
    spec = importlib.util.spec_from_file_location("support_lifecycle", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample():
    return {
        "requirement": "G-151",
        "warning_months": 6,
        "components": [
            {"id": "old-db", "name": "Old database", "version": "1", "support_model": "dated",
             "support_ends": "2026-01-31", "source": "https://example.invalid/old", "checked_on": "2026-12-01"},
            {"id": "soon-os", "name": "Soon system", "version": "2", "support_model": "dated",
             "support_ends": "2027-06-02", "source": "https://example.invalid/soon", "checked_on": "2026-12-01"},
            {"id": "fresh-runtime", "name": "Fresh runtime", "version": "3", "support_model": "dated",
             "support_ends": "2027-06-03", "source": "https://example.invalid/fresh", "checked_on": "2026-12-01"},
            {"id": "rolling-proxy", "name": "Rolling proxy", "version": "4", "support_model": "latest-only",
             "source": "https://example.invalid/rolling", "checked_on": "2026-12-01"},
        ],
        "upgrade_schedule": [
            {"target": "core minor", "cadence": "monthly", "method": "rc trial", "evidence": "rc-e2e"},
        ],
        "rules": {
            "emergency_security_patch": {"waits_for_schedule": False, "requirement": "G-142"},
            "next_version_canary": {"environment": "alpha", "cadence": "nightly"},
        },
    }


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()

    def statuses(self, data):
        return {row["id"]: row["status"] for row in self.lifecycle.classify(data, AS_OF)}

    def test_expired_component_is_marked(self):
        self.assertEqual(self.statuses(sample())["old-db"], "expired")

    def test_component_ending_within_six_months_is_marked(self):
        statuses = self.statuses(sample())
        self.assertEqual(statuses["soon-os"], "ending")
        self.assertEqual(statuses["fresh-runtime"], "supported")

    def test_last_supported_day_is_not_expired(self):
        data = sample()
        data["components"][0]["support_ends"] = AS_OF.isoformat()
        self.assertEqual(self.statuses(data)["old-db"], "ending")

    def test_component_without_published_date_is_tracked(self):
        self.assertEqual(self.statuses(sample())["rolling-proxy"], "tracked")

    def test_month_end_does_not_overflow(self):
        self.assertEqual(self.lifecycle.add_months(datetime.date(2026, 8, 31), 6), datetime.date(2027, 2, 28))


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()

    def problems(self, change):
        data = sample()
        change(data)
        return self.lifecycle.validate(data)

    def test_sample_is_valid(self):
        self.assertEqual(self.lifecycle.validate(sample()), [])

    def test_missing_support_end_date_is_refused(self):
        problems = self.problems(lambda data: data["components"][0].pop("support_ends"))
        self.assertTrue(any("old-db" in problem and "support_ends" in problem for problem in problems))

    def test_missing_check_date_is_refused(self):
        problems = self.problems(lambda data: data["components"][3].pop("checked_on"))
        self.assertTrue(any("rolling-proxy" in problem and "checked_on" in problem for problem in problems))

    def test_malformed_date_is_refused(self):
        for value in ("2027", "31.01.2027", "2027-02-30", "", None, 20270131):
            with self.subTest(value=value):
                problems = self.problems(lambda data, value=value: data["components"][0].update(support_ends=value))
                self.assertTrue(any("support_ends" in problem for problem in problems))

    def test_missing_source_is_refused(self):
        problems = self.problems(lambda data: data["components"][1].update(source=" "))
        self.assertTrue(any("soon-os" in problem and "source" in problem for problem in problems))

    def test_unknown_support_model_is_refused(self):
        problems = self.problems(lambda data: data["components"][3].update(support_model="none"))
        self.assertTrue(any("support_model" in problem for problem in problems))

    def test_duplicate_id_is_refused(self):
        problems = self.problems(lambda data: data["components"].append(copy.deepcopy(data["components"][0])))
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_emergency_patch_must_not_wait_for_the_schedule(self):
        for value in (True, None, "false"):
            with self.subTest(value=value):
                problems = self.problems(
                    lambda data, value=value: data["rules"]["emergency_security_patch"].update(
                        waits_for_schedule=value))
                self.assertTrue(any("emergency_security_patch" in problem for problem in problems))
        problems = self.problems(lambda data: data["rules"].pop("emergency_security_patch"))
        self.assertTrue(any("emergency_security_patch" in problem for problem in problems))

    def test_every_upgrade_needs_rc_evidence(self):
        problems = self.problems(lambda data: data["upgrade_schedule"][0].update(evidence="none"))
        self.assertTrue(any("evidence" in problem for problem in problems))
        problems = self.problems(lambda data: data.update(upgrade_schedule=[]))
        self.assertTrue(any("upgrade_schedule" in problem for problem in problems))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()

    def test_fixed_date_gives_the_same_report(self):
        first = self.lifecycle.build_report(sample(), AS_OF)
        shuffled = sample()
        shuffled["components"].reverse()
        self.assertEqual(first, self.lifecycle.build_report(sample(), AS_OF))
        self.assertEqual(first, self.lifecycle.build_report(shuffled, AS_OF))
        self.assertIn("2 Aralık 2026", first)

    def test_report_lists_risky_components_in_their_own_section(self):
        report = self.lifecycle.build_report(sample(), AS_OF)
        expired, ending, rest = report.split("## Destek süresi bitenler")[1].partition(
            "## 6 ay içinde bitecekler")
        ending, _, rest = rest.partition("## Desteği sürenler")
        self.assertIn("Old database", expired)
        self.assertNotIn("Soon system", expired)
        self.assertIn("Soon system", ending)
        self.assertNotIn("Fresh runtime", ending)
        self.assertIn("Fresh runtime", rest)
        self.assertIn("https://example.invalid/old", expired)

    def test_report_states_schedule_and_emergency_rule(self):
        report = self.lifecycle.build_report(sample(), AS_OF)
        self.assertIn("core minor", report)
        self.assertIn("Acil güvenlik yaması takvimi beklemez", report)
        self.assertIn("G-142", report)

    def test_empty_risk_sections_say_so(self):
        data = sample()
        del data["components"][:2]
        report = self.lifecycle.build_report(data, AS_OF)
        self.assertEqual(report.count("Bu bölümde bileşen yok."), 2)


class CommandTest(unittest.TestCase):
    def run_script(self, *args, data=None):
        with tempfile.TemporaryDirectory() as directory:
            command = [sys.executable, "-I", "-B", str(SCRIPT), *args]
            if data is not None:
                path = Path(directory) / "lifecycle.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                command += ["--data", str(path)]
            return subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)

    def test_repository_data_gives_a_stable_report(self):
        first = self.run_script("--as-of", "2026-12-02")
        second = self.run_script("--as-of", "2026-12-02")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertIn("# Aylık destek yaşam döngüsü raporu", first.stdout)

    def test_record_without_date_stops_the_report(self):
        data = sample()
        del data["components"][0]["support_ends"]
        result = self.run_script("--as-of", "2026-12-02", data=data)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("support_ends", result.stderr)

    def test_bad_as_of_date_is_refused(self):
        result = self.run_script("--as-of", "02.12.2026", data=sample())
        self.assertEqual(result.returncode, 2)

    def test_output_file_is_written_once_asked(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "report.md"
            result = self.run_script("--as-of", "2026-12-02", "--out", str(out), data=sample())
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Old database", out.read_text(encoding="utf-8"))


class RepositoryDataTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()
        self.data = json.loads(DATA.read_text(encoding="utf-8"))

    def test_repository_data_is_valid(self):
        self.assertEqual(self.lifecycle.validate(self.data), [])
        self.assertEqual(self.data["requirement"], "G-151")
        self.assertEqual(self.data["warning_months"], 6)

    def test_emergency_patch_does_not_wait(self):
        rule = self.data["rules"]["emergency_security_patch"]
        self.assertIs(rule["waits_for_schedule"], False)
        self.assertEqual(rule["requirement"], "G-142")

    def test_core_minor_upgrade_is_monthly(self):
        cadences = {entry["id"]: entry["cadence"] for entry in self.data["upgrade_schedule"]}
        self.assertEqual(cadences["core-minor"], "monthly")
        self.assertEqual(cadences["tenant-tool-tag"], "monthly")

    def test_script_schedules_nothing(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for word in ("crontab", "launchd", "systemd", "schedule.every", "sleep("):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
