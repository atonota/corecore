# SPDX-License-Identifier: MIT
"""Gate 5c: tracked files may not grow past the file size limits (AJA-1339).

The gate is dev/gates/file_size.py. These tests build small Git repositories with low limits and
run the gate on them. The last test runs the gate on this repository with the real limits.

Run without Frappe:

    python3.14 -B -m unittest dev/tests/test_file_size_gate.py
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATE_PATH = ROOT / "dev" / "gates" / "file_size.py"
LIMITS_PATH = ROOT / "dev" / "gates" / "limits.json"
BASELINE_PATH = ROOT / "dev" / "gates" / "baseline" / "file-size.json"
SECURITY_SCANS_PATH = ROOT / "dev" / "security" / "scans.py"
BANDIT_EXCEPTIONS_PATH = ROOT / "dev" / "security" / "bandit-exceptions.json"
# Files of this gate that start processes. The security gate runs Bandit on them.
PROCESS_SOURCES = ("dev/gates/file_size.py", "dev/tests/test_file_size_gate.py")
# The repository tests must not read the developer's Git settings.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
SMALL_LIMITS = {"fileSize": {"status": "proposed", "maxLines": 5, "maxBytes": 400}}
LINE_MESSAGE = "The file has more lines than the line limit."
BYTE_MESSAGE = "The file has more bytes than the byte limit."


def load_gate():
    if not GATE_PATH.is_file():
        raise AssertionError(f"{GATE_PATH.relative_to(ROOT)} does not exist")
    spec = importlib.util.spec_from_file_location("file_size_gate", GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        text=True,
        check=True,
        env=GIT_ENV,
    )
    return completed.stdout


def lines(count: int) -> str:
    return "".join(f"line {number}\n" for number in range(count))


def entry(path: str, rule: str, count: int) -> dict:
    message = LINE_MESSAGE if rule == "max-lines" else BYTE_MESSAGE
    return {"path": path, "rule": rule, "message": message, "count": count}


class Sandbox:
    """A throwaway Git repository with the gate's limit and baseline files."""

    def __init__(self, root: Path):
        self.root = root
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.name", "Gate Test")
        git(root, "config", "user.email", "gate@example.test")
        self.write_json("dev/gates/limits.json", SMALL_LIMITS)
        self.write_json("dev/gates/baseline/file-size.json", [])
        self.write("README.md", "small\n")
        self.commit("start")

    def write(self, relative: str, text: str | bytes) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        return path

    def write_json(self, relative: str, document) -> Path:
        # One line, so the settings files stay under the small line limit.
        return self.write(relative, json.dumps(document) + "\n")

    def baseline(self, *entries: dict) -> None:
        self.write_json("dev/gates/baseline/file-size.json", list(entries))

    def track(self, *relatives: str) -> None:
        git(self.root, "add", "--", *relatives)

    def commit(self, message: str) -> str:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD").strip()


class FileSizeGateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gate = load_gate()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Sandbox(Path(directory.name))

    def run_gate(self, *arguments: str) -> tuple[int, str]:
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = self.gate.main(["--root", str(self.repo.root), *arguments])
        return code, stream.getvalue()

    def assert_gate(self, expected: int, *arguments: str) -> str:
        code, output = self.run_gate(*arguments)
        self.assertEqual(code, expected, output)
        # The gate never passes or fails silently.
        self.assertTrue(output.strip(), "the gate printed nothing")
        return output

    def test_small_tracked_files_pass_with_a_summary(self):
        output = self.assert_gate(0)
        self.assertIn("tracked files checked", output)

    def test_untracked_large_file_is_not_measured(self):
        self.repo.write("notes/big.txt", lines(50))
        self.assert_gate(0)

    def test_ignored_large_file_is_not_measured(self):
        self.repo.write(".gitignore", "build/\n")
        self.repo.write("build/out.txt", lines(50))
        self.repo.commit("ignore build")
        self.assert_gate(0)

    def test_new_file_over_the_line_limit_fails(self):
        self.repo.write("apps/long.py", lines(6))
        self.repo.track("apps/long.py")
        output = self.assert_gate(1)
        self.assertIn("apps/long.py", output)
        self.assertIn("max-lines", output)

    def test_file_at_the_line_limit_passes(self):
        self.repo.write("apps/edge.py", lines(5))
        self.repo.track("apps/edge.py")
        self.assert_gate(0)

    def test_last_line_without_newline_is_counted(self):
        self.repo.write("apps/tail.py", lines(5) + "no newline")
        self.repo.track("apps/tail.py")
        output = self.assert_gate(1)
        self.assertIn("apps/tail.py", output)

    def test_new_file_over_the_byte_limit_fails(self):
        self.repo.write("apps/wide.txt", "x" * 401)
        self.repo.track("apps/wide.txt")
        output = self.assert_gate(1)
        self.assertIn("apps/wide.txt", output)
        self.assertIn("max-bytes", output)

    def test_binary_file_lines_are_not_counted(self):
        self.repo.write("assets/icon.bin", b"\0\n" * 40)
        self.repo.track("assets/icon.bin")
        self.assert_gate(0)

    def test_binary_file_bytes_are_counted(self):
        self.repo.write("assets/photo.bin", b"\0" * 401)
        self.repo.track("assets/photo.bin")
        output = self.assert_gate(1)
        self.assertIn("assets/photo.bin", output)

    def test_baseline_file_at_its_size_passes(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        self.repo.commit("old file")
        self.assert_gate(0)

    def test_baseline_file_that_grew_fails(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        self.repo.commit("old file")
        self.repo.write("apps/old.py", lines(9))
        output = self.assert_gate(1)
        self.assertIn("apps/old.py", output)
        self.assertIn("9", output)

    def test_baseline_file_that_shrank_passes_with_a_note(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        self.repo.commit("old file")
        self.repo.write("apps/old.py", lines(7))
        output = self.assert_gate(0)
        self.assertIn("apps/old.py", output)
        self.assertIn("--update", output)

    def test_baseline_file_back_under_the_limit_fails_until_the_entry_goes(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        self.repo.commit("old file")
        self.repo.write("apps/old.py", lines(3))
        output = self.assert_gate(1)
        self.assertIn("apps/old.py", output)

    def test_deleted_baseline_file_fails_until_the_entry_goes(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        self.repo.commit("old file")
        git(self.repo.root, "rm", "-q", "apps/old.py")
        output = self.assert_gate(1)
        self.assertIn("apps/old.py", output)

    def test_baseline_entry_does_not_cover_the_other_rule(self):
        self.repo.write("apps/old.py", lines(60))
        self.repo.baseline(entry("apps/old.py", "max-lines", 60))
        self.repo.commit("old file")
        output = self.assert_gate(1)
        self.assertIn("max-bytes", output)

    def test_update_writes_the_baseline_list_format(self):
        self.repo.write("apps/long.py", lines(30))
        self.repo.write("apps/wide.txt", "x" * 450)
        self.repo.track("apps/long.py", "apps/wide.txt")
        self.assert_gate(0, "--update")
        path = self.repo.root / "dev/gates/baseline/file-size.json"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(
            json.loads(text),
            [
                entry("apps/long.py", "max-lines", 30),
                entry("apps/wide.txt", "max-bytes", 450),
            ],
        )
        # One entry per line, like the other reviewed baselines in this repository.
        self.assertEqual(len(text.splitlines()), 4)
        self.assert_gate(0)

    def test_update_writes_an_empty_list_when_nothing_is_large(self):
        self.repo.baseline(entry("apps/gone.py", "max-lines", 8))
        self.assert_gate(0, "--update")
        path = self.repo.root / "dev/gates/baseline/file-size.json"
        self.assertEqual(path.read_text(encoding="utf-8"), "[]\n")

    def test_baseline_may_not_grow_against_the_target_commit(self):
        base = git(self.repo.root, "rev-parse", "HEAD").strip()
        self.repo.write("apps/long.py", lines(30))
        self.repo.track("apps/long.py")
        self.assert_gate(0, "--update")
        output = self.assert_gate(1, "--base-ref", base)
        self.assertIn("apps/long.py", output)
        self.assertIn("baseline", output)

    def test_baseline_count_may_not_rise_against_the_target_commit(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        base = self.repo.commit("old file")
        self.repo.write("apps/old.py", lines(9))
        self.assert_gate(0, "--update")
        output = self.assert_gate(1, "--base-ref", base)
        self.assertIn("apps/old.py", output)

    def test_shrinking_baseline_passes_against_the_target_commit(self):
        self.repo.write("apps/old.py", lines(8))
        self.repo.baseline(entry("apps/old.py", "max-lines", 8))
        base = self.repo.commit("old file")
        self.repo.write("apps/old.py", lines(7))
        self.assert_gate(0, "--update")
        self.assert_gate(0, "--base-ref", base)

    def test_target_commit_without_a_baseline_is_reported(self):
        git(self.repo.root, "rm", "-q", "dev/gates/baseline/file-size.json")
        base = self.repo.commit("no baseline yet")
        self.repo.baseline()
        self.repo.track("dev/gates/baseline/file-size.json")
        output = self.assert_gate(0, "--base-ref", base)
        self.assertIn("no baseline", output)

    def test_unknown_target_commit_stops_the_gate(self):
        self.assert_gate(2, "--base-ref", "0" * 40)

    def test_option_like_target_commit_stops_the_gate(self):
        self.assert_gate(2, "--base-ref=--output=x")

    def test_missing_limits_stop_the_gate(self):
        (self.repo.root / "dev/gates/limits.json").unlink()
        self.assert_gate(2)

    def test_bad_limits_stop_the_gate(self):
        for limits in (
            {},
            {"fileSize": {"status": "proposed", "maxLines": 0, "maxBytes": 100}},
            {"fileSize": {"status": "proposed", "maxLines": 5}},
            {"fileSize": {"status": "proposed", "maxLines": "800", "maxBytes": 100}},
            {"fileSize": {"status": "proposed", "maxLines": True, "maxBytes": 100}},
            {"fileSize": {"status": "final", "maxLines": 5, "maxBytes": 100}},
            {"fileSize": {"maxLines": 5, "maxBytes": 100}},
        ):
            with self.subTest(limits=limits):
                self.repo.write_json("dev/gates/limits.json", limits)
                self.assert_gate(2)

    def test_limits_that_are_not_json_stop_the_gate(self):
        self.repo.write("dev/gates/limits.json", "{")
        self.assert_gate(2)

    def test_missing_baseline_stops_the_gate(self):
        (self.repo.root / "dev/gates/baseline/file-size.json").unlink()
        self.assert_gate(2)

    def test_bad_baseline_stops_the_gate(self):
        for document in (
            {},
            [{"path": "a.py", "rule": "max-lines", "count": 9}],
            [entry("a.py", "max-lines", 0)],
            [{**entry("a.py", "max-lines", 9), "line": 1}],
            [entry("a.py", "max-lines", 9), entry("a.py", "max-lines", 10)],
            [{**entry("a.py", "max-lines", 9), "count": "9"}],
            [entry("a.py", "max-size", 9)],
        ):
            with self.subTest(document=document):
                self.repo.write_json("dev/gates/baseline/file-size.json", document)
                self.assert_gate(2)

    def test_folder_outside_git_stops_the_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory)
            (outside / "dev/gates/baseline").mkdir(parents=True)
            (outside / "dev/gates/limits.json").write_text(json.dumps(SMALL_LIMITS), encoding="utf-8")
            (outside / "dev/gates/baseline/file-size.json").write_text("[]\n", encoding="utf-8")
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                code = self.gate.main(["--root", str(outside)])
            self.assertEqual(code, 2, stream.getvalue())

    def test_repository_without_tracked_files_stops_the_gate(self):
        git(self.repo.root, "rm", "-q", "-r", "--cached", ".")
        self.assert_gate(2)

    def test_tracked_file_missing_from_the_work_tree_is_reported(self):
        self.repo.write("apps/later.py", "x\n")
        self.repo.commit("later")
        (self.repo.root / "apps/later.py").unlink()
        output = self.assert_gate(0)
        self.assertIn("missing", output)

    def test_command_line_exit_codes(self):
        self.repo.write("apps/long.py", lines(6))
        self.repo.track("apps/long.py")
        completed = subprocess.run(
            [sys.executable, "-B", str(GATE_PATH), "--root", str(self.repo.root)],
            capture_output=True,
            text=True,
            check=False,
            env=GIT_ENV,
        )
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)


class RepositoryFileSizeTest(unittest.TestCase):
    """This repository passes its own gate with the proposed limits."""

    def test_limits_hold_the_proposed_values(self):
        limits = json.loads(LIMITS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(limits["fileSize"]["status"], "proposed")
        self.assertEqual(limits["fileSize"]["maxLines"], 800)
        self.assertEqual(limits["fileSize"]["maxBytes"], 512 * 1024)

    def test_repository_passes_the_gate(self):
        gate = load_gate()
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            code = gate.main(["--root", str(ROOT)])
        self.assertEqual(
            code,
            0,
            stream.getvalue()
            + "\nA new file over the limit must shrink or be split. A file that left the list must also "
            "leave dev/gates/baseline/file-size.json: run python3 dev/gates/file_size.py --update.",
        )


def subprocess_findings(relative: str) -> tuple[str, ast.Module, list[tuple[str, int]]]:
    """Return the Bandit rules that each subprocess use in the file triggers.

    B404 is the import. B603 is every subprocess.run call. B607 is a call whose command list starts
    with a program name without a path.
    """
    source = (ROOT / relative).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=relative)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(alias.name == "subprocess" for alias in node.names):
            found.append(("B404", node.lineno))
            continue
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "run"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ):
            continue
        found.append(("B603", node.lineno))
        command = node.args[0] if node.args else None
        if isinstance(command, ast.List) and command.elts:
            program = command.elts[0]
            name = program.value if isinstance(program, ast.Constant) else None
            if isinstance(name, str) and "/" not in name:
                found.append(("B607", node.lineno))
    return source, tree, found


class SecurityReviewTest(unittest.TestCase):
    """The security gate fails on a Bandit finding without a reviewed exception."""

    def test_subprocess_uses_have_bandit_exceptions(self):
        spec = importlib.util.spec_from_file_location("security_scans", SECURITY_SCANS_PATH)
        scans = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scans)
        entries = json.loads(BANDIT_EXCEPTIONS_PATH.read_text(encoding="utf-8"))
        reviewed = {
            (
                exception["rule"],
                exception["file"],
                exception["code"],
                exception["statementSha256"],
            ): exception.get("occurrences", 1)
            for exception in entries
        }
        for relative in PROCESS_SOURCES:
            source, tree, found = subprocess_findings(relative)
            self.assertTrue(found, relative)
            grouped = Counter(
                (rule, relative, *scans.bandit_source_signature(source, tree, line)) for rule, line in found
            )
            for key, count in grouped.items():
                with self.subTest(rule=key[0], file=key[1], code=key[2]):
                    self.assertEqual(
                        reviewed.get(key),
                        count,
                        f"Add a reviewed entry to {BANDIT_EXCEPTIONS_PATH.relative_to(ROOT)}: "
                        f"statementSha256 {key[3]}",
                    )


if __name__ == "__main__":
    unittest.main()
