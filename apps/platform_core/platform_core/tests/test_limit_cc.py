# SPDX-License-Identifier: MIT
"""LIMIT-CC: a code file has at most 999 lines. CI fails a file with 1000 lines.

Tests and generated source count too. Data files and third-party sources do not count.
An old large file is listed in `dev/ai_readiness/file_length_baseline.json`. It may only shrink,
and its exception must go once it is back under the limit.

The examples run in an isolated temporary Git repository. No production data and no network are used.
The command under test is `dev/bin/ai-readiness`, the command the CI job "ai-readiness" runs.
"""

import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[4]
READINESS = BACKEND / "dev/bin/ai-readiness"
CHECKER = BACKEND / "dev/ai_readiness/file_length.py"
BASELINE = "dev/ai_readiness/file_length_baseline.json"


def _load():
	if str(CHECKER.parent) not in sys.path:
		sys.path.insert(0, str(CHECKER.parent))
	spec = importlib.util.spec_from_file_location("file_length", CHECKER)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def _run(command):
	"""Run the CI command the way the job does. The command list holds only fixed paths."""
	return subprocess.run(command, capture_output=True, text=True, check=False)


def _lines(count):
	return "".join(f"value_{number} = {number}\n" for number in range(count))


class LimitExamples(unittest.TestCase):
	"""Run the checker in an isolated repository that holds only the example files."""

	def setUp(self):
		temporary = tempfile.TemporaryDirectory()
		self.addCleanup(temporary.cleanup)
		self.root = Path(temporary.name)
		self.checker = _load()
		self.checker.git_output(self.root, "init", "--quiet")

	def write(self, name, text):
		path = self.root / name
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_text(text, encoding="utf-8")
		self.checker.git_output(self.root, "add", "--", name)

	def baseline(self, files):
		self.write(BASELINE, json.dumps({"limit": 999, "files": files}))

	def check(self, *extra):
		"""Run the checker's command line entry point and capture its report."""
		report = io.StringIO()
		with contextlib.redirect_stdout(report), contextlib.redirect_stderr(report):
			code = self.checker.main(["--root", str(self.root), *extra])
		return code, report.getvalue()

	def test_999_lines_pass(self):
		self.write("apps/demo/demo/module.py", _lines(999))
		self.write("apps/demo/demo/tests/test_module.py", _lines(999))
		code, report = self.check()
		self.assertEqual(code, 0, report)
		self.assertEqual(report, "")

	def test_1000_lines_fail(self):
		self.write("apps/demo/demo/module.py", _lines(1000))
		code, report = self.check()
		self.assertEqual(code, 1)
		self.assertIn("apps/demo/demo/module.py:1000 [file-length]", report)
		self.assertIn("1000 lines", report)

	def test_tests_generated_and_scripts_count(self):
		self.write("apps/demo/demo/tests/test_big.py", _lines(1000))
		self.write("apps/demo/demo/public/app.bundle.js", _lines(1000))
		self.write("e2e/stack", "#!/usr/bin/env python3\n" + _lines(999))
		code, report = self.check()
		self.assertEqual(code, 1)
		for name in ("tests/test_big.py", "app.bundle.js", "e2e/stack"):
			self.assertIn(name, report)

	def test_data_and_third_party_do_not_count(self):
		self.write("apps/demo/demo/fixtures/rows.json", "[\n" + "1,\n" * 1200 + "2\n]\n")
		self.write("apps/demo/demo/translations/tr.csv", "a,b\n" * 1200)
		self.write("apps/demo/demo/public/vendor/lib.js", _lines(1200))
		self.write("apps/demo/demo/public/lib.min.js", _lines(1200))
		(self.root / "apps/demo/demo/untracked.py").write_text(_lines(1200), encoding="utf-8")
		code, report = self.check()
		self.assertEqual(code, 0, report)

	def test_old_large_file_may_only_shrink(self):
		self.baseline({"apps/demo/demo/old.py": 1200})
		self.write("apps/demo/demo/old.py", _lines(1200))
		self.assertEqual(self.check()[0], 0)

		self.write("apps/demo/demo/old.py", _lines(1201))
		grown_code, grown = self.check()
		self.assertEqual(grown_code, 1)
		self.assertIn("grew from 1200 to 1201", grown)

		self.write("apps/demo/demo/old.py", _lines(1100))
		shrunk_code, shrunk = self.check()
		self.assertEqual(shrunk_code, 1)
		self.assertIn("Lower its ceiling", shrunk)
		self.assertEqual(self.check("--update")[0], 0)
		self.assertEqual(self.check()[0], 0)
		saved = json.loads((self.root / BASELINE).read_text(encoding="utf-8"))
		self.assertEqual(saved["files"], {"apps/demo/demo/old.py": 1100})

	def test_zero_debt_leaves_no_exception(self):
		self.baseline({"apps/demo/demo/old.py": 1200, "apps/demo/demo/gone.py": 1300})
		self.write("apps/demo/demo/old.py", _lines(999))
		code, report = self.check()
		self.assertEqual(code, 1)
		self.assertIn("apps/demo/demo/old.py", report)
		self.assertIn("apps/demo/demo/gone.py", report)
		self.assertIn("Remove its exception", report)
		self.assertEqual(self.check("--update")[0], 0)
		saved = json.loads((self.root / BASELINE).read_text(encoding="utf-8"))
		self.assertEqual(saved["files"], {})

	def test_update_never_raises_a_ceiling_or_adds_a_file(self):
		self.baseline({"apps/demo/demo/old.py": 1200})
		self.write("apps/demo/demo/old.py", _lines(1300))
		self.write("apps/demo/demo/new.py", _lines(1000))
		self.assertEqual(self.check("--update")[0], 1)
		saved = json.loads((self.root / BASELINE).read_text(encoding="utf-8"))
		self.assertEqual(saved["files"], {"apps/demo/demo/old.py": 1200})

	def test_ci_command_runs_the_limit(self):
		self.write("apps/demo/demo/module.py", _lines(1000))
		completed = _run([shutil.which("bash"), str(READINESS), "--root", str(self.root)])
		self.assertNotEqual(completed.returncode, 0)
		self.assertIn("apps/demo/demo/module.py:1000 [file-length]", completed.stderr)


class LimitRules(unittest.TestCase):
	def test_counted_lines(self):
		count = _load().count_lines
		self.assertEqual(count(b""), 0)
		self.assertEqual(count(b"a"), 1)
		self.assertEqual(count(b"a\n" * 999), 999)
		self.assertEqual(count(b"a\n" * 999 + b"b"), 1000)

	def test_repository_meets_the_limit(self):
		module = _load()
		findings = module.check(BACKEND)
		self.assertEqual([finding.text() for finding in findings], [])
		files = json.loads((BACKEND / BASELINE).read_text(encoding="utf-8"))["files"]
		self.assertTrue(all(count > module.LIMIT for count in files.values()))


if __name__ == "__main__":
	unittest.main()
