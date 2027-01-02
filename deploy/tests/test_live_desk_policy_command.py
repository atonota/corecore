# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-53 (deploy/live/desk_policy.py).

This module checks the run of the trial and its command.

These tests need no container. The trial reads the report of its probe with probe_report of
deploy/live/turkey_defaults.py: test_live_turkey_defaults.py holds the checks of the bytes.
Shared made-up data lives in live_desk_policy_fakes.py.
"""

import contextlib
import copy
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# The made-up data puts deploy/live and deploy/parity on the path of the import.
from live_desk_policy_fakes import DEPLOY, SITE, TASK, right_site, FakeDocker, FakeBench
import desk_policy
import secret_files


class RunTrialTest(unittest.TestCase):
    def record_of(self, entry):
        trial_report = desk_policy.run_trial(FakeDocker(sites={SITE: entry}), "made-up")
        return list(desk_policy.lines(trial_report))

    def test_trial_runs_the_probe_in_tenant_web_with_the_task(self):
        docker = FakeDocker(running="ccc tenant-db\naaa tenant-web\n")
        report = desk_policy.run_trial(docker, "made-up")
        arguments, sent = docker.calls[-1]
        self.assertEqual(arguments, ("exec", "-i", "aaa", secret_files.BENCH_PYTHON, "-I", "-B", "-c",
                                     desk_policy.POLICY_PROBE))
        self.assertEqual(json.loads(sent), TASK)
        # The probe writes the names of an entry in the order of the task, and the trial takes an entry
        # only in the order of the alphabet. So the task that is sent gives an entry that the trial takes.
        entry = desk_policy.read_policy(FakeBench(), json.loads(sent), {SITE: ""})["sites"][SITE]
        self.assertTrue(desk_policy.is_site_entry(entry))
        self.assertEqual([call[0] for call, _ in docker.calls], ["ps", "exec"])
        self.assertEqual((report["project"], report["findings"]), ("made-up", []))

    def test_project_without_tenant_web_stops_the_trial(self):
        with self.assertRaisesRegex(secret_files.TrialError, "runs no tenant-web container"):
            desk_policy.run_trial(FakeDocker(running="bbb tenant-frontend\n"), "made-up")

    def test_bench_without_a_site_stops_the_trial(self):
        with self.assertRaises(secret_files.TrialError):
            desk_policy.run_trial(FakeDocker(sites={}), "made-up")

    def test_record_of_a_right_site_ends_with_pass(self):
        record = self.record_of(right_site())
        self.assertEqual(record, [
            "G-53 live trial: only platform operators open the Desk",
            f"project: made-up; sites: {SITE}",
            "1/5 container: tenant-web is running",
            f"2/5 System Settings of {SITE}: 3 of 3 fields hold the expected number",
            f"3/5 home page of {SITE}: is the panel: yes",
            f"4/5 hooks of {SITE}: 3 of 3 hooks are in place",
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0",
            "findings: 0",
            "PASS",
        ])

    def test_record_of_a_wrong_site_names_the_finding_and_ends_with_fail(self):
        entry = right_site()
        entry["settings"]["enable_onboarding"] = False
        entry["home_page"] = False
        entry["hooks"]["auth_hooks"] = "missing"
        record = self.record_of(entry)
        self.assertIn(f"2/5 System Settings of {SITE}: 2 of 3 fields hold the expected number", record)
        self.assertIn(f"3/5 home page of {SITE}: is the panel: no", record)
        self.assertIn(f"4/5 hooks of {SITE}: 2 of 3 hooks are in place", record)
        self.assertIn(f"FINDING wrong setting: {SITE}: System Settings enable_onboarding is not 0", record)
        self.assertEqual(record[-2:], ["findings: 3", "FAIL"])

    def test_record_of_two_sites_names_each_site_and_each_finding(self):
        wrong = right_site()
        wrong["operator_role"] = {"disabled": False, "desk_access": False}
        wrong["tenant_admin_role"] = {"disabled": False, "desk_access": True}
        wrong["managers_without_operator_role"] = 7
        docker = FakeDocker(sites={"b.test": wrong, "a.test": right_site()})
        record = list(desk_policy.lines(desk_policy.run_trial(docker, "made-up")))
        self.assertEqual(record, [
            "G-53 live trial: only platform operators open the Desk",
            "project: made-up; sites: a.test, b.test",
            "1/5 container: tenant-web is running",
            "2/5 System Settings of a.test: 3 of 3 fields hold the expected number",
            "3/5 home page of a.test: is the panel: yes",
            "4/5 hooks of a.test: 3 of 3 hooks are in place",
            "5/5 roles of a.test: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0",
            "2/5 System Settings of b.test: 3 of 3 fields hold the expected number",
            "3/5 home page of b.test: is the panel: yes",
            "4/5 hooks of b.test: 3 of 3 hooks are in place",
            "5/5 roles of b.test: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: yes; "
            "users with System Manager and without Platform Operator: 7",
            "FINDING wrong role: b.test: the role Platform Operator is off or does not open the Desk",
            "FINDING wrong role: b.test: the role Tenant Admin has the Desk switch on",
            "FINDING manager outside: b.test: 7 enabled users hold System Manager without the role "
            "Platform Operator",
            "findings: 3",
            "FAIL",
        ])

    def test_record_counts_a_hook_that_another_hook_follows_as_not_in_place(self):
        entry = right_site()
        entry["hooks"]["website_path_resolver"] = "followed"
        entry["hooks"]["auth_hooks"] = "followed"
        record = self.record_of(entry)
        self.assertIn(f"4/5 hooks of {SITE}: 1 of 3 hooks are in place", record)
        self.assertEqual(record[-2:], ["findings: 2", "FAIL"])

    def test_record_names_the_site_that_could_not_be_read_and_ends_with_fail(self):
        record = self.record_of({"unreadable": "OperationalError"})
        self.assertIn(
            f"2/5 System Settings of {SITE}: the site could not be read (OperationalError)", record)
        self.assertEqual([line for line in record if line[0] in "345"], [])
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_of_missing_roles_says_no(self):
        entry = right_site()
        entry["operator_role"] = None
        entry["tenant_admin_role"] = None
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertEqual(record[-2:], ["findings: 2", "FAIL"])

    def test_record_of_a_tenant_administrator_role_that_is_off_and_opens_the_desk_says_yes(self):
        # The finding and the line of the record say the same: the switch of the Desk is on.
        entry = right_site()
        entry["tenant_admin_role"] = {"disabled": True, "desk_access": True}
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: yes; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertIn(f"FINDING wrong role: {SITE}: the role Tenant Admin has the Desk switch on", record)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_of_an_operator_role_that_is_off_says_no(self):
        entry = right_site()
        entry["operator_role"] = {"disabled": True, "desk_access": True}
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])


class CommandTest(unittest.TestCase):
    def ended(self, sites, answer=None):
        printed, complained = io.StringIO(), io.StringIO()
        made = copy.deepcopy(sites)
        self.started = []

        def fake(command):
            self.started.append(command)
            return FakeDocker(command, made, answer=answer)

        with mock.patch.object(desk_policy, "Docker", fake), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "docker --context other"])
        return code, printed.getvalue(), complained.getvalue()

    def test_right_site_ends_with_zero(self):
        code, printed, complained = self.ended({SITE: right_site()})
        self.assertEqual((code, printed.splitlines()[-1], complained), (0, "PASS", ""))
        self.assertEqual(self.started, [["docker", "--context", "other"]])

    def test_wrong_site_ends_with_one(self):
        entry = right_site()
        entry["home_page"] = False
        code, printed, _complained = self.ended({SITE: entry})
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))

    def test_trial_whose_every_site_could_not_be_read_ends_with_one(self):
        # The trial ran and each site is a finding. That is FAIL, not a trial that could not run.
        sites = {name: {"unreadable": "OperationalError"} for name in ("a.test", "b.test")}
        code, printed, _complained = self.ended(sites)
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 2", "FAIL"]))

    def test_site_name_with_a_line_end_adds_no_line_to_the_record(self):
        code, printed, _complained = self.ended({"a.test\nPASS": {"unreadable": "OSError"}})
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))
        self.assertEqual([line for line in printed.splitlines() if line == "PASS"], [])
        self.assertIn("a.test\\nPASS", printed)

    def test_finding_names_one_of_two_sites_that_differ_only_in_a_line_end(self):
        # The first name holds a line end. The second holds a backslash and the letter n.
        labels = {"a\nb": "a\\nb", "a\\nb": "a\\\\nb"}
        wrong = right_site()
        wrong["home_page"] = False
        for failing, other in (("a\nb", "a\\nb"), ("a\\nb", "a\nb")):
            with self.subTest(failing=failing):
                code, printed, _complained = self.ended({failing: wrong, other: right_site()})
                record = printed.splitlines()
                self.assertEqual((code, record[-2:]), (1, ["findings: 1", "FAIL"]))
                self.assertEqual(record[1], "project: made-up; sites: a\\nb, a\\\\nb")
                self.assertEqual(
                    [line for line in record if line.startswith("FINDING")],
                    [f"FINDING wrong home page: {labels[failing]}: "
                     "Website Settings home_page is not 'panel'"])
                said = {failing: "no", other: "yes"}
                self.assertEqual(
                    [line for line in record if line.startswith("3/5")],
                    [f"3/5 home page of {labels[name]}: is the panel: {said[name]}" for name in sorted(said)])
                # Every line of a step names its site by the label.
                for step in ("2/5 System Settings", "3/5 home page", "4/5 hooks", "5/5 roles"):
                    self.assertEqual([line.split(":")[0] for line in record if line.startswith(step)],
                                     [f"{step} of {labels[name]}" for name in sorted(said)])

    def test_site_that_could_not_be_read_is_named_by_its_label(self):
        code, printed, _complained = self.ended({"a\\nb": {"unreadable": "OSError"}})
        record = printed.splitlines()
        self.assertEqual((code, record[-2:]), (1, ["findings: 1", "FAIL"]))
        self.assertEqual(record[3:5], [
            "2/5 System Settings of a\\\\nb: the site could not be read (OSError)",
            "FINDING not read: a\\\\nb: the site could not be read (OSError)"])

    def test_list_of_the_sites_names_a_site_by_its_label_also_when_no_name_holds_a_line_end(self):
        code, printed, _complained = self.ended({"a\\nb": right_site()})
        self.assertEqual((code, printed.splitlines()[1]), (0, "project: made-up; sites: a\\\\nb"))

    def test_no_two_site_names_share_a_label_and_a_label_is_one_line_of_plain_signs(self):
        names = ["a.test", "a\nb", "a\\nb", "a\\\nb", "a\\\\nb", "a\rb", "a\\rb", "a\tb", "a\\tb",
                 "a\x00b", "a\\x00b", "a\x7fb", "\u015fube.test", "\\u015fube.test", "\udc80.test",
                 "\\udc80.test", "a b", "a\u2028b", "\U0001f600.test", "\\", "\\\\"]
        labels = [desk_policy.site_label(name) for name in names]
        self.assertEqual(len(set(labels)), len(names))
        for label in labels:
            self.assertTrue(label.isascii() and label.isprintable(), label)
        self.assertEqual(labels[0], "a.test")
        self.assertEqual(desk_policy.site_label(SITE), SITE)

    def test_help_ends_with_zero_and_starts_no_docker_command(self):
        printed = io.StringIO()
        with mock.patch.object(desk_policy, "Docker") as docker, contextlib.redirect_stdout(printed), \
                self.assertRaises(SystemExit) as ended:
            desk_policy.main(["--help"])
        self.assertEqual(ended.exception.code, 0)
        self.assertIn("--project", printed.getvalue())
        # The help is the one of this trial: it shows its own usage lines.
        self.assertIn("desk_policy.py --project", printed.getvalue())
        docker.assert_not_called()

    def test_message_of_the_trial_goes_to_the_output_when_the_error_output_is_closed(self):
        printed = io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                mock.patch.object(sys, "stderr", None), contextlib.redirect_stdout(printed):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()),
                         (2, "desk-policy: the project made-up runs no tenant-web container\n"))

    def test_project_name_with_a_line_end_adds_no_line_to_the_message(self):
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up\nPASS"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(),
                         "desk-policy: the project made-up\\nPASS runs no tenant-web container\n")

    def test_record_and_message_are_printed_on_an_output_that_knows_only_ascii(self):
        def narrow():
            return io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)

        class Branch(FakeDocker):
            """Its containers belong to the project that the test names."""

            def listed(self, arguments):
                asked = [word.replace("project=şube", "project=made-up") for word in arguments]
                return super().listed(asked)

        sites = {"şube.test": right_site()}
        printed, complained = narrow(), narrow()
        with mock.patch.object(desk_policy, "Docker", lambda command: Branch(command, sites)), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "şube"])
        record = printed.buffer.getvalue().decode("ascii")
        self.assertEqual((code, record.splitlines()[-1]), (0, "PASS"))
        self.assertEqual(record.splitlines()[1], "project: \\u015fube; sites: \\u015fube.test")
        self.assertIn("3/5 home page of \\u015fube.test: is the panel: yes", record)

        printed, complained = narrow(), narrow()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "şube"])
        self.assertEqual((code, printed.buffer.getvalue()), (2, b""))
        self.assertEqual(complained.buffer.getvalue().decode("ascii"),
                         "desk-policy: the project \\u015fube runs no tenant-web container\n")

    def test_complaint_of_a_probe_that_failed_stays_out_of_the_record(self):
        complaint = "docker exec -i failed: Access denied for user 'made-up-user'@'db.internal.example'"

        class Failing(FakeDocker):
            def run_bytes(self, *arguments, bytes_input):
                raise secret_files.TrialError(complaint)

        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", Failing), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(), "desk-policy: the probe failed in the tenant-web container\n")

    def test_trial_that_cannot_run_ends_with_two(self):
        code, printed, complained = self.ended({})
        self.assertEqual((code, printed), (2, ""))
        # The message names the trial and takes one line. Its words are no rule of the trial.
        self.assertTrue(complained.startswith("desk-policy: ") and complained.count("\n") == 1
                        and complained.endswith("\n"))

        # A docker command that does not exist reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "/no-such-folder/docker"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "desk-policy: the docker command did not start (FileNotFoundError)\n")

        # docker ps printed a NUL sign: Python does not start a command with such an argument.
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "run_trial", side_effect=ValueError("embedded null byte")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "desk-policy: the docker command did not start (ValueError)\n")

        # A docker command that ends with an error reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "false"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(), "desk-policy: docker ps --filter failed: \n")

        # An answer without a report read no site either. A switch as text is no report: the
        # text "false" would read as true, and a role that opens no Desk would pass.
        operator = right_site()["operator_role"] | {"desk_access": "false"}
        not_in_the_form = [json.dumps({"sites": {SITE: entry}}) + "\n"
                           for entry in (right_site() | {"operator_role": operator}, {"unreadable": False})]
        # Two reports in the form, the second one passing: the trial takes neither of them.
        two_reports = "".join(json.dumps({"sites": {SITE: entry}}) + "\n\n"
                              for entry in (right_site() | {"home_page": False}, right_site()))[:-1]
        for answer in ("", "the wrapper is done\n", *not_in_the_form, two_reports):
            with self.subTest(answer=answer):
                code, printed, complained = self.ended({SITE: right_site()}, answer=answer)
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "desk-policy: the probe did not end with a report of the sites\n")

    def test_docker_argument_that_is_no_command_ends_with_two_before_docker_runs(self):
        for words in ('docker --context "parity', "docker --context 'parity", "", "   "):
            with self.subTest(words=words):
                printed, complained = io.StringIO(), io.StringIO()
                with mock.patch.object(desk_policy, "Docker") as docker, \
                        contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained), \
                        self.assertRaises(SystemExit) as ended:
                    desk_policy.main(["--project", "made-up", "--docker", words])
                self.assertEqual((ended.exception.code, printed.getvalue()), (2, ""))
                self.assertIn("--docker is not a command", complained.getvalue())
                docker.assert_not_called()

    def test_environment_knows_the_trial_and_its_script_is_executable(self):
        import parity

        self.assertEqual(parity.TRIALS["desk-policy"], "desk_policy.py")
        self.assertNotIn("desk-policy", parity.NEEDS_SECRET_FOLDER)
        self.assertTrue(os.access(DEPLOY / "live" / parity.TRIALS["desk-policy"], os.X_OK))


class NoBytecodeTest(unittest.TestCase):
    def test_trial_writes_no_bytecode_file_for_the_modules_that_it_imports(self):
        """The trial runs from a fresh copy of its folder, with a Python that writes bytecode files."""
        live = Path(desk_policy.__file__).resolve().parent
        copied = ["desk_policy.py", "secret_files.py", "turkey_defaults.py"]
        with tempfile.TemporaryDirectory() as folder:
            for name in copied:
                shutil.copy(live / name, folder)
            others = {name: module for name, module in sys.modules.items()
                      if name not in ("secret_files", "turkey_defaults")}
            # A Python that keeps its bytecode files in a folder of their own would hide the files.
            with mock.patch.object(sys, "dont_write_bytecode", False), \
                    mock.patch.object(sys, "pycache_prefix", None), \
                    mock.patch.object(sys, "path", list(sys.path)), \
                    mock.patch.dict(sys.modules, others, clear=True):
                started = runpy.run_path(str(Path(folder, "desk_policy.py")))
                imported = {Path(sys.modules[name].__file__).resolve().parent
                            for name in ("secret_files", "turkey_defaults")}
            self.assertEqual(imported, {Path(folder).resolve()})
            self.assertIn("run_trial", started)
            self.assertEqual(sorted(entry.name for entry in Path(folder).iterdir()), copied)


if __name__ == "__main__":
    unittest.main()
