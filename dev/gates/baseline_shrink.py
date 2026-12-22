#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Gate: the reviewed baselines may only shrink against the target commit (AJA-1342).

A baseline lists the old findings that a gate still accepts. Each baseline is a JSON list of
{"path", "rule", "message", "count"} entries. The gate compares every baseline in BASELINES with
the same file in the target commit:
- An entry that the target commit does not have fails the gate.
- A count that is higher than in the target commit fails the gate.
- A removed entry or a lower count passes.
- A baseline that the target commit does not have yet is skipped with a note.

The naming gate and the file size gate run the same growth check on their own baseline. This
gate checks all listed baselines in one place, without a scan. A new baseline must be added to
BASELINES; the test checks that every listed baseline exists.

Exit codes: 0 means no finding. 1 means a baseline grew. 2 means the gate could not finish,
for example because a baseline is missing or broken, or the target commit is not in the checkout.

    python3 -I dev/gates/baseline_shrink.py --base-ref origin/main
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINES = (
    "dev/naming/baseline.json",
    "dev/gates/baseline/file-size.json",
)
ENTRY_KEYS = {"path", "rule", "message", "count"}


class GateError(Exception):
    """The gate could not finish its check."""


def git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, check=False)
    except OSError as error:
        raise GateError(f"git could not start: {error}") from error


def parse_baseline(text: str, source: str) -> dict[tuple[str, str, str], int]:
    try:
        entries = json.loads(text)
    except ValueError as error:
        raise GateError(f"{source} is not valid JSON: {error}") from error
    if not isinstance(entries, list):
        raise GateError(f"{source} must hold a JSON list")
    allowed: dict[tuple[str, str, str], int] = {}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            raise GateError(f"{source} has a bad entry: {entry}")
        key = (entry["path"], entry["rule"], entry["message"])
        count = entry["count"]
        if (
            not all(isinstance(part, str) for part in key)
            or not isinstance(count, int)
            or isinstance(count, bool)
            or count < 1
            or key in allowed
        ):
            raise GateError(f"{source} has a bad entry: {entry}")
        allowed[key] = count
    return allowed


def read_current(root: Path, path: str) -> dict[tuple[str, str, str], int]:
    try:
        text = (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise GateError(f"cannot read {path}: {error}") from error
    return parse_baseline(text, path)


def check_target(root: Path, ref: str) -> None:
    if not ref or ref.startswith("-"):
        raise GateError(f"bad target commit: {ref!r}")
    if git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode != 0:
        raise GateError(f"target commit {ref} is not in this checkout")


def read_target(root: Path, ref: str, path: str) -> dict[tuple[str, str, str], int] | None:
    """Return the baseline of the target commit, or None when that commit has no such file."""
    if git(root, "cat-file", "-e", f"{ref}:{path}").returncode != 0:
        return None
    shown = git(root, "show", f"{ref}:{path}")
    if shown.returncode != 0:
        detail = shown.stderr.decode("utf-8", "replace").strip()
        raise GateError(f"git could not read {path} at {ref}: {detail}")
    try:
        text = shown.stdout.decode("utf-8")
    except UnicodeDecodeError as error:
        raise GateError(f"{path} at {ref} is not UTF-8: {error}") from error
    return parse_baseline(text, f"{path} at {ref}")


def growth(path: str, current: dict, target: dict) -> list[str]:
    errors = []
    for key, count in sorted(current.items()):
        name = f"{key[0]} [{key[1]}]"
        if key not in target:
            errors.append(f"{path}: new entry {name} {key[2]}")
        elif count > target[key]:
            errors.append(f"{path}: {name} {key[2]} grew from {target[key]} to {count}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root. Default: this repository.")
    parser.add_argument("--base-ref", required=True, help="Target commit. Its baselines are read with git.")
    arguments = parser.parse_args(argv)
    root = arguments.root.resolve()
    errors: list[str] = []
    checked = 0
    try:
        check_target(root, arguments.base_ref)
        for path in BASELINES:
            current = read_current(root, path)
            target = read_target(root, arguments.base_ref, path)
            if target is None:
                print(f"Note: {path} is not in the target commit. Its growth check is skipped.")
                continue
            checked += 1
            errors.extend(growth(path, current, target))
    except GateError as error:
        print(f"Baseline shrink gate could not finish: {error}", file=sys.stderr)
        return 2

    for error in errors:
        print(f"Error: {error}")
    if errors:
        print("A baseline may only shrink. Fix the finding instead of listing it.")
    print(
        f"Baseline shrink gate: {checked} of {len(BASELINES)} baselines checked against "
        f"{arguments.base_ref}, {len(errors)} errors."
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
