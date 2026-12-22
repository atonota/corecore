# SPDX-License-Identifier: MIT
"""Gate: the reviewed baselines may only shrink against the target commit (AJA-1342).

The gate is dev/gates/baseline_shrink.py. It reads every baseline in BASELINES from the work tree
and from the target commit. A new entry or a higher count fails the gate.

Run without Frappe:

    python3.14 -B -m unittest dev/tests/test_baseline_shrink_gate.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATE_PATH = ROOT / "dev" / "gates" / "baseline_shrink.py"
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
NAMING = "dev/naming/baseline.json"
FILE_SIZE = "dev/gates/baseline/file-size.json"


def load_gate():
    if not GATE_PATH.is_file():
        raise AssertionError(f"{GATE_PATH.relative_to(ROOT)} does not exist")
    spec = importlib.util.spec_from_file_location("baseline_shrink_gate", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments], capture_output=True, text=True, check=True, env=GIT_ENV
    )
    return completed.stdout


def entry(path: str, count: int, rule: str = "discouraged-name", message: str = "Use a name.") -> dict:
    return {"path": path, "rule": rule, "message": message, "count": count}


class Sandbox:
    def __init__(self, root: Path):
        self.root = root
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.name", "Gate Test")
        git(root, "config", "user.email", "gate@example.test")

    def write(self, path: str, entries) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        text = entries if isinstance(entries, str) else json.dumps(entries)
        target.write_text(text, encoding="utf-8")

    def commit(self) -> str:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "base")
        return git(self.root, "rev-parse", "HEAD").strip()


class BaselineShrinkGateTest(unittest.TestCase):
    def setUp(self):
        self.gate = load_gate()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.sandbox = Sandbox(Path(directory.name))

    def run_gate(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = self.gate.main(["--root", str(self.sandbox.root), *arguments])
        return code, output.getvalue()

    def base_with(self, naming, file_size=None) -> str:
        self.sandbox.write(NAMING, naming)
        self.sandbox.write(FILE_SIZE, file_size if file_size is not None else [])
        return self.sandbox.commit()

    def test_both_baselines_are_checked(self):
        self.assertEqual(tuple(self.gate.BASELINES), (NAMING, FILE_SIZE))

    def test_every_baseline_exists_in_this_repository(self):
        for path in self.gate.BASELINES:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())

    def test_unchanged_baselines_pass(self):
        base = self.base_with([entry("a.py", 2)], [entry("big.md", 900, "max-lines", "Long.")])
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 0, output)
        self.assertIn("0 errors", output)

    def test_a_lower_count_and_a_removed_entry_pass(self):
        base = self.base_with([entry("a.py", 2), entry("b.py", 1)])
        self.sandbox.write(NAMING, [entry("a.py", 1)])
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 0, output)

    def test_a_new_entry_fails(self):
        base = self.base_with([entry("a.py", 2)])
        self.sandbox.write(NAMING, [entry("a.py", 2), entry("new.py", 1)])
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 1, output)
        self.assertIn(f"{NAMING}: new entry new.py [discouraged-name]", output)

    def test_a_higher_count_fails(self):
        base = self.base_with([], [entry("big.md", 900, "max-lines", "Long.")])
        self.sandbox.write(FILE_SIZE, [entry("big.md", 901, "max-lines", "Long.")])
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 1, output)
        self.assertIn(f"{FILE_SIZE}: big.md [max-lines] Long. grew from 900 to 901", output)

    def test_a_baseline_missing_at_the_target_is_skipped(self):
        self.sandbox.write(NAMING, [entry("a.py", 2)])
        base = self.sandbox.commit()
        self.sandbox.write(FILE_SIZE, [entry("big.md", 900, "max-lines", "Long.")])
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 0, output)
        self.assertIn(f"{FILE_SIZE} is not in the target commit", output)

    def test_a_baseline_missing_from_the_work_tree_cannot_finish(self):
        base = self.base_with([entry("a.py", 2)])
        (self.sandbox.root / NAMING).unlink()
        code, output = self.run_gate("--base-ref", base)
        self.assertEqual(code, 2, output)

    def test_a_broken_baseline_cannot_finish(self):
        base = self.base_with([entry("a.py", 2)])
        for broken in ("{", json.dumps({"path": "a.py"}), json.dumps([{"path": "a.py", "count": 1}])):
            with self.subTest(broken=broken):
                self.sandbox.write(NAMING, broken)
                code, _ = self.run_gate("--base-ref", base)
                self.assertEqual(code, 2)

    def test_a_count_that_is_not_a_positive_number_cannot_finish(self):
        base = self.base_with([entry("a.py", 2)])
        for count in (0, -1, True, "2"):
            with self.subTest(count=count):
                self.sandbox.write(NAMING, [entry("a.py", count)])
                code, _ = self.run_gate("--base-ref", base)
                self.assertEqual(code, 2)

    def test_a_duplicate_entry_cannot_finish(self):
        base = self.base_with([entry("a.py", 2)])
        self.sandbox.write(NAMING, [entry("a.py", 1), entry("a.py", 1)])
        code, _ = self.run_gate("--base-ref", base)
        self.assertEqual(code, 2)

    def test_a_bad_or_missing_target_cannot_finish(self):
        self.base_with([entry("a.py", 2)])
        for ref in ("", "-x", "no-such-ref"):
            with self.subTest(ref=ref):
                code, _ = self.run_gate(f"--base-ref={ref}")
                self.assertEqual(code, 2)

    def test_base_ref_is_required(self):
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            self.gate.main(["--root", str(self.sandbox.root)])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
