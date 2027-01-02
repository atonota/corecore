# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-53 (deploy/live/desk_policy.py).

This module checks the text of the probe.

These tests need no container. The trial reads the report of its probe with probe_report of
deploy/live/turkey_defaults.py: test_live_turkey_defaults.py holds the checks of the bytes.
Shared made-up data lives in live_desk_policy_fakes.py.
"""

import ast
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# The made-up data puts deploy/live and deploy/parity on the path of the import.
from live_desk_policy_fakes import PROBE_CALLS, TASK, right_site, FakeDocker, Misuse, FakeBench
import desk_policy
import secret_files
import turkey_defaults


class ProbeTest(unittest.TestCase):
    def entered_without_the_setting(self, text):
        """The folders that the text of a probe enters when the setting of the folder is not there."""
        entered = []

        def enter(folder):
            entered.append(folder)
            raise Misuse(folder)

        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder, "probe.py")
            probe.write_text(text, encoding="utf-8")
            with mock.patch.dict(sys.modules, {"frappe": FakeBench()}), mock.patch.dict(os.environ), \
                    mock.patch.object(os, "chdir", enter), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))):
                os.environ.pop("ATONOTA_SITES_PATH", None)
                with self.assertRaises(Misuse):
                    runpy.run_path(str(probe), run_name="__main__")
        return entered

    def test_probe_text_enters_the_folder_of_the_live_bench_without_the_setting(self):
        live = ["/home/frappe/frappe-bench/sites"]
        self.assertEqual(self.entered_without_the_setting(desk_policy.POLICY_PROBE), live)
        # The probe of the other trial enters the same folder.
        self.assertEqual(self.entered_without_the_setting(turkey_defaults.SETTINGS_PROBE), live)

    def test_probe_calls_only_the_reading_functions_of_the_framework(self):
        def dotted(node):
            if isinstance(node, ast.Name):
                return node.id
            return dotted(node.value) + "." + node.attr if isinstance(node, ast.Attribute) else ""

        tree = ast.parse(desk_policy.POLICY_PROBE)
        called = {dotted(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        self.assertEqual({name for name in called if name.startswith("frappe.")}, PROBE_CALLS)
        # The probe reaches the framework under these names and under no other: also not for a
        # value that it only reads.
        reached = {dotted(node) for node in ast.walk(tree)
                   if isinstance(node, ast.Attribute) and dotted(node).startswith("frappe.")}
        self.assertEqual(reached, PROBE_CALLS | {"frappe.db"})
        # The probe gives the framework no other name. Every place that names it reaches into it,
        # but for one: the call of the reading takes it once.
        roots = [node.value for node in ast.walk(tree) if isinstance(node, ast.Attribute)]
        bare = [node for node in ast.walk(tree)
                if isinstance(node, ast.Name) and node.id == "frappe" and node not in roots]
        handed = [given for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and dotted(node.func) == "read_policy"
                  for given in [*node.args, *(keyword.value for keyword in node.keywords)]
                  if dotted(given) == "frappe"]
        self.assertEqual(bare, handed)
        self.assertEqual(len(handed), 1)
        # The probe keeps no part of the framework under another name: whatever it reaches, it calls.
        used = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)] + roots
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and dotted(node).startswith("frappe."):
                self.assertIn(node, used)
        # The framework has one name in the probe: no line imports it, or a part of it, under another.
        imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
        framework = [(alias.name, alias.asname) for node in imports for alias in node.names
                     if "frappe" in (alias.name.split(".")[0],
                                     (getattr(node, "module", "") or "").split(".")[0])]
        self.assertEqual(set(framework), {("frappe", None)})

    @contextlib.contextmanager
    def probe_files(self, sites=("b.test", "a.test")):
        """A made-up sites folder and the text of the probe beside it."""
        with tempfile.TemporaryDirectory() as folder:
            bench_sites = Path(folder, "sites")
            for name in (*sites, "assets"):
                (bench_sites / name).mkdir(parents=True)
            for name in sites:
                (bench_sites / name / "site_config.json").write_text("{}", encoding="utf-8")
            probe = Path(folder, "probe.py")
            probe.write_text(desk_policy.POLICY_PROBE, encoding="utf-8")
            yield probe, bench_sites

    @contextlib.contextmanager
    def first_output(self):
        """Put a file behind the first output of this process, and give both outputs back afterwards."""
        kept_output, kept_errors = os.dup(1), os.dup(2)
        sys.stdout.flush()
        sys.stderr.flush()
        with tempfile.TemporaryFile() as channel:
            os.dup2(channel.fileno(), 1)
            try:
                yield channel
            finally:
                os.dup2(kept_output, 1)
                os.dup2(kept_errors, 2)
                os.close(kept_output)
                os.close(kept_errors)

    def printed_by_the_probe(self, bench, sites=("b.test", "a.test"), ends=None):
        """Run the text of the probe itself on a made-up sites folder, and return the bytes of its report.

        The report stands on the first output of the process. What the framework writes on sys.stdout
        is kept in self.framework_printed. With <ends> the probe has to end with an error of that class.
        """
        printed = io.StringIO()
        started_in = os.getcwd()
        with self.probe_files(sites) as (probe, bench_sites), self.first_output() as channel:
            try:
                with mock.patch.dict(sys.modules, {"frappe": bench}), \
                        mock.patch.dict(os.environ, {"ATONOTA_SITES_PATH": str(bench_sites)}), \
                        mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))), \
                        contextlib.redirect_stdout(printed), \
                        (self.assertRaises(ends) if ends else contextlib.nullcontext()) as ending:
                    runpy.run_path(str(probe), run_name="__main__")
                # The error with which the probe ended: its code is the exit code of the process.
                self.probe_end = ending.exception if ends else None
            finally:
                os.chdir(started_in)
            channel.seek(0)
            written = channel.read()
        self.framework_printed = printed.getvalue()
        return written

    def test_probe_text_reads_the_sites_of_the_folder_and_ends_with_the_report(self):
        # The bench prints a warning without a line end. The warning stays off the channel of the report.
        bench = FakeBench(noise="a warning of the bench")
        printed = self.printed_by_the_probe(bench)
        self.assertEqual(self.framework_printed, "a warning of the bench" * 2)
        self.assertNotIn(b"a warning of the bench", printed)
        report = turkey_defaults.probe_report(printed, desk_policy.is_site_entry)
        wanted = right_site() | {"managers_without_operator_role": 1}
        self.assertEqual(report, {"sites": {"a.test": wanted, "b.test": wanted}})
        self.assertEqual(bench.closed, ["a.test", "b.test"])

    def test_probe_text_reports_a_site_that_fails_and_reads_the_next_one(self):
        printed = self.printed_by_the_probe(FakeBench(failing_site="a.test", failing_step="connect"))
        report = turkey_defaults.probe_report(printed, desk_policy.is_site_entry)
        self.assertEqual(report["sites"]["a.test"], {"unreadable": "ConnectionError"})
        self.assertIn("settings", report["sites"]["b.test"])
        self.assertNotIn(b"db.internal.example", printed)

    def test_probe_that_the_framework_ends_at_a_site_prints_no_report_and_the_trial_ends_with_two(self):
        class Failing(FakeDocker):
            def run_bytes(self, *arguments, bytes_input):
                raise secret_files.TrialError("docker exec -i failed: ")

        for step in ("open", "connect", "read", "close"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="a.test", failing_step=step, error=SystemExit)
                printed = self.printed_by_the_probe(bench, ends=SystemExit).decode("ascii")
                # No report, and no site after the one where the process ended.
                self.assertEqual(printed, "")
                self.assertNotIn("b.test", bench.closed)
                # The process ends with the code 0 and this answer, or with another code and a docker
                # command that failed. The trial cannot run either way, and it names no finding.
                ends = ((lambda command: FakeDocker(command, answer=printed),
                         "the probe did not end with a report of the sites"),
                        (Failing, "the probe failed in the tenant-web container"))
                for docker, message in ends:
                    written, complained = io.StringIO(), io.StringIO()
                    with mock.patch.object(desk_policy, "Docker", docker), \
                            contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
                        code = desk_policy.main(["--project", "made-up"])
                    self.assertEqual((code, written.getvalue()), (2, ""))
                    self.assertEqual(complained.getvalue(), f"desk-policy: {message}\n")

        # The framework prints a line that looks like a report and asks for the code 0. The probe still
        # ends with an error code, so docker fails and the trial ends with 2 and prints no PASS.
        def ends_with_zero(text):
            return SystemExit(0)

        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site(), "b.test": right_site()}}) + "\n"
        bench = FakeBench(failing_site="a.test", failing_step="read", noise=look_alike, error=ends_with_zero)
        printed = self.printed_by_the_probe(bench, ends=SystemExit)
        self.assertEqual((printed, self.framework_printed), (b"", look_alike))
        probe_code = self.probe_end.code
        self.assertNotIn(probe_code, (None, 0))

        class EndsAsTheProbe(FakeDocker):
            # Like docker: the command fails when the process ends with an error code.
            def run_bytes(self, *arguments, bytes_input):
                if probe_code not in (None, 0):
                    raise secret_files.TrialError("docker exec -i failed: ")
                return printed

        written, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", EndsAsTheProbe), \
                contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, written.getvalue()), (2, ""))

    def test_probe_that_the_framework_ends_at_its_import_ends_with_an_error_code(self):
        # The import prints a line that looks like a report and asks for the code 0.
        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site()}}) + "\n"
        printed = io.StringIO()
        started_in = os.getcwd()
        with self.probe_files(sites=()) as (probe, bench_sites), self.first_output() as channel:
            folder = str(probe.parent)
            Path(folder, "frappe.py").write_text(
                f"import sys\nsys.stdout.write({look_alike!r})\nsys.exit(0)\n", encoding="utf-8")
            try:
                with mock.patch.dict(sys.modules), mock.patch.object(sys, "path", [folder, *sys.path]), \
                        mock.patch.dict(os.environ, {"ATONOTA_SITES_PATH": str(bench_sites)}), \
                        mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))), \
                        contextlib.redirect_stdout(printed), self.assertRaises(SystemExit) as ending:
                    sys.modules.pop("frappe", None)
                    runpy.run_path(str(probe), run_name="__main__")
            finally:
                os.chdir(started_in)
            channel.seek(0)
            self.assertEqual(channel.read(), b"")
        self.assertEqual(printed.getvalue(), look_alike)
        self.assertNotIn(ending.exception.code, (None, 0))

    def test_probe_that_the_framework_leaves_at_once_writes_no_report_and_the_trial_ends_with_two(self):
        # The framework writes a line that looks like a report on both outputs, sends it out and ends
        # the process at once: no error is left to catch. A wrapper of docker joins the two outputs
        # into one, and that one output stays empty.
        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site(), "b.test": right_site()}}) + "\n"

        def leaves_at_once(text):
            for output in (sys.stdout, sys.stderr):
                output.write(look_alike)
                output.flush()
            os._exit(0)

        bench = FakeBench(failing_site="a.test", failing_step="read", error=leaves_at_once)
        with self.probe_files() as (probe, bench_sites), tempfile.TemporaryFile() as channel:
            child = os.fork()
            if child == 0:
                # The child runs the probe as its own process and never comes back to the tests.
                try:
                    os.dup2(channel.fileno(), 1)
                    os.dup2(channel.fileno(), 2)
                    sys.stdout = open(1, "w", encoding="utf-8", closefd=False)
                    sys.stderr = open(2, "w", encoding="utf-8", closefd=False)
                    sys.stdin = io.StringIO(json.dumps(TASK))
                    sys.modules["frappe"] = bench
                    os.environ["ATONOTA_SITES_PATH"] = str(bench_sites)
                    runpy.run_path(str(probe), run_name="__main__")
                finally:
                    os._exit(3)
            _, ended = os.waitpid(child, 0)
            channel.seek(0)
            printed = channel.read()
        self.assertEqual((os.waitstatus_to_exitcode(ended), printed), (0, b""))
        written, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, output=printed)), \
                contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, written.getvalue()), (2, ""))


if __name__ == "__main__":
    unittest.main()
