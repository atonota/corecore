"""G-151 support lifecycle plan, monthly report and upgrade schedule."""

import contextlib
import copy
import datetime
import importlib.util
import io
import json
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


def dated(key, name, support_ends):
    return {
        "id": key,
        "name": name,
        "version": "1",
        "support_model": "dated",
        "support_ends": support_ends,
        "source": f"https://example.invalid/{key}",
        "checked_on": "2026-12-01",
    }


def sample():
    return {
        "requirement": "G-151",
        "warning_months": 6,
        "components": [
            dated("old-db", "Old database", "2026-01-31"),
            dated("soon-os", "Soon system", "2027-06-02"),
            dated("fresh-runtime", "Fresh runtime", "2027-06-03"),
            {
                "id": "rolling-proxy",
                "name": "Rolling proxy",
                "version": "4",
                "support_model": "latest-only",
                "source": "https://example.invalid/rolling-proxy",
                "checked_on": "2026-12-01",
            },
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

    def statuses(self, plan):
        return {row["id"]: row["status"] for row in self.lifecycle.classify(plan, AS_OF)}

    def test_expired_component_is_marked(self):
        self.assertEqual(self.statuses(sample())["old-db"], "expired")

    def test_component_ending_within_six_months_is_marked(self):
        statuses = self.statuses(sample())
        self.assertEqual(statuses["soon-os"], "ending")
        self.assertEqual(statuses["fresh-runtime"], "supported")

    def test_last_supported_day_is_not_expired(self):
        plan = sample()
        plan["components"][0]["support_ends"] = AS_OF.isoformat()
        self.assertEqual(self.statuses(plan)["old-db"], "ending")

    def test_component_without_published_date_is_tracked(self):
        self.assertEqual(self.statuses(sample())["rolling-proxy"], "tracked")

    def test_month_end_does_not_overflow(self):
        self.assertEqual(self.lifecycle.add_months(datetime.date(2026, 8, 31), 6), datetime.date(2027, 2, 28))


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()

    def problems(self, change):
        plan = sample()
        change(plan)
        return self.lifecycle.validate(plan)

    def test_sample_is_valid(self):
        self.assertEqual(self.lifecycle.validate(sample()), [])

    def test_missing_support_end_date_is_refused(self):
        problems = self.problems(lambda plan: plan["components"][0].pop("support_ends"))
        self.assertTrue(any("old-db" in problem and "support_ends" in problem for problem in problems))

    def test_missing_check_date_is_refused(self):
        problems = self.problems(lambda plan: plan["components"][3].pop("checked_on"))
        self.assertTrue(any("rolling-proxy" in problem and "checked_on" in problem for problem in problems))

    def test_malformed_date_is_refused(self):
        for bad in ("2027", "31.01.2027", "2027-02-30", "", None, 20270131):
            with self.subTest(bad=bad):
                problems = self.problems(lambda plan, bad=bad: plan["components"][0].update(support_ends=bad))
                self.assertTrue(any("support_ends" in problem for problem in problems))

    def test_missing_source_is_refused(self):
        problems = self.problems(lambda plan: plan["components"][1].update(source=" "))
        self.assertTrue(any("soon-os" in problem and "source" in problem for problem in problems))

    def test_source_that_is_not_a_web_address_is_refused(self):
        bad_sources = (
            "TODO",
            "",
            "endoflife.date/python",
            "https://",
            "https:///python",
            "https://:443/python",
            "https:endoflife.date/python",
            "ftp://example.invalid/python",
            "javascript:alert(1)",
            "https://example .invalid/python",
            " https://example.invalid/python",
            "https://[example.invalid/python",
            "https://example.invalid:port/python",
            "https://example.invalid:99999/python",
            None,
            42,
            ["https://example.invalid/python"],
        )
        for bad in bad_sources:
            with self.subTest(bad=bad):
                problems = self.problems(lambda plan, bad=bad: plan["components"][1].update(source=bad))
                self.assertTrue(any("soon-os" in problem and "source" in problem for problem in problems))

    def test_http_and_https_sources_are_accepted(self):
        for good in (
            "http://example.invalid",
            "HTTPS://Example.invalid/python?page=2#table",
            "https://example.invalid:8443/python",
        ):
            with self.subTest(good=good):
                self.assertEqual(
                    self.problems(lambda plan, good=good: plan["components"][1].update(source=good)),
                    [],
                )

    def test_source_check_opens_no_connection(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for word in ("urlopen", "socket", "http.client", "requests"):
            self.assertNotIn(word, source)

    def test_unknown_support_model_is_refused(self):
        problems = self.problems(lambda plan: plan["components"][3].update(support_model="none"))
        self.assertTrue(any("support_model" in problem for problem in problems))

    def test_duplicate_id_is_refused(self):
        problems = self.problems(lambda plan: plan["components"].append(copy.deepcopy(plan["components"][0])))
        self.assertTrue(any("duplicate" in problem for problem in problems))

    def test_emergency_patch_must_not_wait_for_the_schedule(self):
        for bad in (True, None, "false"):
            with self.subTest(bad=bad):
                problems = self.problems(
                    lambda plan, bad=bad: plan["rules"]["emergency_security_patch"].update(
                        waits_for_schedule=bad
                    )
                )
                self.assertTrue(any("emergency_security_patch" in problem for problem in problems))
        problems = self.problems(lambda plan: plan["rules"].pop("emergency_security_patch"))
        self.assertTrue(any("emergency_security_patch" in problem for problem in problems))

    def test_every_upgrade_needs_rc_evidence(self):
        problems = self.problems(lambda plan: plan["upgrade_schedule"][0].update(evidence="none"))
        self.assertTrue(any("evidence" in problem for problem in problems))
        problems = self.problems(lambda plan: plan.update(upgrade_schedule=[]))
        self.assertTrue(any("upgrade_schedule" in problem for problem in problems))

    def test_missing_requirement_is_refused(self):
        problems = self.problems(lambda plan: plan.pop("requirement"))
        self.assertTrue(any(problem.startswith("requirement:") for problem in problems))
        for bad in ("", "  ", None, 151, ["G-151"]):
            with self.subTest(bad=bad):
                problems = self.problems(lambda plan, bad=bad: plan.update(requirement=bad))
                self.assertTrue(any(problem.startswith("requirement:") for problem in problems))

    def test_schedule_cadence_must_be_a_known_text(self):
        for bad in ([], ["monthly"], {}, {"monthly": 1}, None, 1, "weekly"):
            with self.subTest(bad=bad):
                problems = self.problems(
                    lambda plan, bad=bad: plan["upgrade_schedule"][0].update(cadence=bad)
                )
                self.assertTrue(
                    any("upgrade_schedule[0]" in problem and "cadence" in problem for problem in problems)
                )

    def test_canary_cadence_must_be_a_known_text(self):
        for bad in ([], ["nightly"], {}, {"nightly": 1}, None, 1, "weekly"):
            with self.subTest(bad=bad):
                problems = self.problems(
                    lambda plan, bad=bad: plan["rules"]["next_version_canary"].update(cadence=bad)
                )
                self.assertTrue(
                    any("next_version_canary" in problem and "cadence" in problem for problem in problems)
                )

    def test_one_bad_cadence_does_not_hide_other_problems(self):
        def change(plan):
            plan["upgrade_schedule"][0].update(cadence=[])
            plan["rules"]["next_version_canary"].update(cadence=[])
            plan["rules"]["emergency_security_patch"].update(waits_for_schedule=True)

        problems = self.problems(change)
        self.assertTrue(any("upgrade_schedule[0]" in problem for problem in problems))
        self.assertTrue(any("next_version_canary" in problem for problem in problems))
        self.assertTrue(any("emergency_security_patch" in problem for problem in problems))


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
            "## 6 ay içinde bitecekler"
        )
        ending, _, rest = rest.partition("## Desteği sürenler")
        self.assertIn("Old database", expired)
        self.assertNotIn("Soon system", expired)
        self.assertIn("Soon system", ending)
        self.assertNotIn("Fresh runtime", ending)
        self.assertIn("Fresh runtime", rest)
        self.assertIn("https://example.invalid/old-db", expired)

    def test_report_states_schedule_and_emergency_rule(self):
        report = self.lifecycle.build_report(sample(), AS_OF)
        self.assertIn("core minor", report)
        self.assertIn("Acil güvenlik yaması takvimi beklemez", report)
        self.assertIn("G-142", report)

    def test_empty_risk_sections_say_so(self):
        plan = sample()
        del plan["components"][:2]
        report = self.lifecycle.build_report(plan, AS_OF)
        self.assertEqual(report.count("Bu bölümde bileşen yok."), 2)


class CommandTest(unittest.TestCase):
    """The command runs in this process, so the test starts no other program."""

    def setUp(self):
        self.lifecycle = load_module()

    def run_script(self, *args, plan=None):
        with tempfile.TemporaryDirectory() as directory:
            argv = list(args)
            if plan is not None:
                path = Path(directory) / "lifecycle.json"
                path.write_text(json.dumps(plan), encoding="utf-8")
                argv += ["--data", str(path)]
            printed, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors):
                try:
                    code = self.lifecycle.main(argv)
                except SystemExit as stop:
                    code = stop.code
            return code, printed.getvalue(), errors.getvalue()

    def test_repository_data_gives_a_stable_report(self):
        first = self.run_script("--as-of", "2026-12-02")
        second = self.run_script("--as-of", "2026-12-02")
        self.assertEqual(first[0], 0, first[2])
        self.assertEqual(first[1], second[1])
        self.assertIn("# Aylık destek yaşam döngüsü raporu", first[1])

    def test_record_without_date_stops_the_report(self):
        plan = sample()
        del plan["components"][0]["support_ends"]
        code, printed, errors = self.run_script("--as-of", "2026-12-02", plan=plan)
        self.assertEqual(code, 1)
        self.assertEqual(printed, "")
        self.assertIn("support_ends", errors)

    def test_record_with_placeholder_source_stops_the_report(self):
        plan = sample()
        plan["components"][0]["source"] = "TODO"
        code, printed, errors = self.run_script("--as-of", "2026-12-02", plan=plan)
        self.assertEqual((code, printed), (1, ""))
        self.assertIn("old-db: source", errors)

    def test_record_without_requirement_stops_the_report(self):
        plan = sample()
        del plan["requirement"]
        code, printed, errors = self.run_script("--as-of", "2026-12-02", plan=plan)
        self.assertEqual((code, printed), (1, ""))
        self.assertIn("requirement", errors)

    def test_list_cadence_stops_the_report_with_a_message(self):
        plan = sample()
        plan["upgrade_schedule"][0]["cadence"] = []
        plan["rules"]["next_version_canary"]["cadence"] = []
        code, printed, errors = self.run_script("--as-of", "2026-12-02", plan=plan)
        self.assertEqual((code, printed), (1, ""))
        self.assertIn("upgrade_schedule[0]", errors)
        self.assertIn("next_version_canary", errors)

    def test_unreadable_file_stops_the_report(self):
        code, printed, _ = self.run_script("--as-of", "2026-12-02", plan="not an object")
        self.assertEqual((code, printed), (1, ""))

    def test_bad_as_of_date_is_refused(self):
        code, _, _ = self.run_script("--as-of", "02.12.2026", plan=sample())
        self.assertEqual(code, 2)

    def test_output_file_is_written_once_asked(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "report.md"
            code, printed, errors = self.run_script("--as-of", "2026-12-02", "--out", str(out), plan=sample())
            self.assertEqual(code, 0, errors)
            self.assertEqual(printed, "")
            self.assertIn("Old database", out.read_text(encoding="utf-8"))

    def refuse_same_file(self, directory, out, cwd=None):
        """Run the command with --out naming the data file in some way."""
        lifecycle_file = Path(directory) / "lifecycle.json"
        before = lifecycle_file.read_bytes()
        printed, errors = io.StringIO(), io.StringIO()
        with contextlib.ExitStack() as stack:
            if cwd is not None:
                stack.enter_context(contextlib.chdir(cwd))
            stack.enter_context(contextlib.redirect_stdout(printed))
            stack.enter_context(contextlib.redirect_stderr(errors))
            argv = ["--as-of", "2026-12-02", "--data", str(lifecycle_file), "--out", str(out)]
            code = self.lifecycle.main(argv)
        self.assertEqual((code, printed.getvalue()), (1, ""))
        self.assertIn("--out", errors.getvalue())
        self.assertEqual(lifecycle_file.read_bytes(), before)

    def data_directory(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / "lifecycle.json").write_text(json.dumps(sample()), encoding="utf-8")
        return Path(directory.name).resolve()

    def test_output_on_the_data_file_is_refused(self):
        directory = self.data_directory()
        self.refuse_same_file(directory, directory / "lifecycle.json")

    def test_relative_output_on_the_data_file_is_refused(self):
        directory = self.data_directory()
        (directory / "reports").mkdir()
        self.refuse_same_file(directory, Path("reports") / ".." / "lifecycle.json", cwd=directory)

    def test_symbolic_link_to_the_data_file_is_refused(self):
        directory = self.data_directory()
        link = directory / "report.md"
        link.symlink_to(directory / "lifecycle.json")
        self.refuse_same_file(directory, link)

    def test_hard_link_to_the_data_file_is_refused(self):
        directory = self.data_directory()
        link = directory / "report.md"
        link.hardlink_to(directory / "lifecycle.json")
        self.refuse_same_file(directory, link)


class RepositoryDataTest(unittest.TestCase):
    def setUp(self):
        self.lifecycle = load_module()
        self.plan = json.loads(DATA.read_text(encoding="utf-8"))

    def test_repository_data_is_valid(self):
        self.assertEqual(self.lifecycle.validate(self.plan), [])
        self.assertEqual(self.plan["requirement"], "G-151")
        self.assertEqual(self.plan["warning_months"], 6)

    def test_every_repository_source_is_a_web_address(self):
        for record in self.plan["components"]:
            with self.subTest(component=record["id"]):
                self.assertRegex(record["source"], r"\Ahttps://[a-z0-9.-]+\.[a-z]+(/\S*)?\Z")

    def test_emergency_patch_does_not_wait(self):
        rule = self.plan["rules"]["emergency_security_patch"]
        self.assertIs(rule["waits_for_schedule"], False)
        self.assertEqual(rule["requirement"], "G-142")

    def test_core_minor_upgrade_is_monthly(self):
        cadences = {entry["id"]: entry["cadence"] for entry in self.plan["upgrade_schedule"]}
        self.assertEqual(cadences["core-minor"], "monthly")
        self.assertEqual(cadences["tenant-tool-tag"], "monthly")

    def test_script_schedules_nothing(self):
        source = SCRIPT.read_text(encoding="utf-8")
        for word in ("crontab", "launchd", "systemd", "schedule.every", "sleep("):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
