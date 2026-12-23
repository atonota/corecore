#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Gate 5c: tracked files may not grow past the file size limits (AJA-1339).

The gate measures only the files that Git tracks. It reads them from the work tree. Untracked and
ignored files do not count. Links and submodules are not files, so the gate skips them.

The limits live in dev/gates/limits.json:
- maxLines: the line limit. Files with a NUL byte are binary, so their lines are not counted.
- maxBytes: the byte limit. It holds for every tracked file.

The project owner has not decided the limits yet. The file holds the proposed values with
"status": "proposed". Until the decision the gate rejects only growth:
- Files that are over a limit today are listed in dev/gates/baseline/file-size.json. A listed
  file may stay at its listed size or shrink. It may not grow.
- A file that is not listed may not pass a limit.
- A listed file that is no longer over the limit must leave the list in the same change.
  Otherwise its entry would let a later file at the same path grow without a finding.
- With --base-ref the list may not grow against the target commit. CI or the committer passes
  the target commit. A pull request may only remove or lower entries.

The list has the format of the reviewed naming baseline (dev/naming/baseline.json): a JSON list
of {"path", "rule", "message", "count"} entries, one per line. Here "count" is the measured
line or byte count of the file.

Exit codes: 0 means no finding. 1 means a finding. 2 means the gate could not finish, for
example because Git or a settings file is missing. The gate always prints a summary.

Check the work tree:          python3 -I dev/gates/file_size.py
Check against the target:     python3 -I dev/gates/file_size.py --base-ref origin/main
Lower the list after a fix:   python3 -I dev/gates/file_size.py --update
--update writes every current finding, so review the diff: it must only remove or lower entries.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIMITS_PATH = "dev/gates/limits.json"
BASELINE_PATH = "dev/gates/baseline/file-size.json"
LIMITS_SECTION = "fileSize"
# The only status the gate knows. A decided limit needs a new gate rule first (AJA-1339).
PROPOSED = "proposed"
LINE_RULE = "max-lines"
BYTE_RULE = "max-bytes"
MESSAGES = {
    LINE_RULE: "The file has more lines than the line limit.",
    BYTE_RULE: "The file has more bytes than the byte limit.",
}
ENTRY_KEYS = {"path", "rule", "message", "count"}
# Git file modes of a regular file. 120000 is a link and 160000 is a submodule.
FILE_MODES = {"100644", "100755"}


class GateError(Exception):
    """The gate could not finish its check."""


def git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, check=False)
    except OSError as error:
        raise GateError(f"git could not start: {error}") from error


def positive_int(candidate) -> bool:
    return isinstance(candidate, int) and not isinstance(candidate, bool) and candidate > 0


def parse_limits(text: str, source: str) -> tuple[int, int]:
    try:
        document = json.loads(text)
    except ValueError as error:
        raise GateError(f"{source} is not valid JSON: {error}") from error
    section = document.get(LIMITS_SECTION) if isinstance(document, dict) else None
    if not isinstance(section, dict):
        raise GateError(f"{source} must hold a {LIMITS_SECTION!r} object")
    if section.get("status") != PROPOSED:
        raise GateError(
            f"{source}: {LIMITS_SECTION}.status must be {PROPOSED!r}. The gate only knows the proposed "
            "limits, so it rejects growth only. A decided limit needs a new gate rule first."
        )
    max_lines = section.get("maxLines")
    max_bytes = section.get("maxBytes")
    if not positive_int(max_lines) or not positive_int(max_bytes):
        raise GateError(f"{source}: maxLines and maxBytes must be positive integers")
    return max_lines, max_bytes


def read_limits(root: Path) -> tuple[int, int]:
    path = root / LIMITS_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise GateError(f"cannot read {LIMITS_PATH}: {error}") from error
    return parse_limits(text, LIMITS_PATH)


def entry_key(entry: dict) -> tuple[str, str, str]:
    return entry["path"], entry["rule"], entry["message"]


def parse_baseline(text: str, source: str) -> dict[tuple[str, str, str], int]:
    try:
        entries = json.loads(text)
    except ValueError as error:
        raise GateError(f"{source} is not valid JSON: {error}") from error
    if not isinstance(entries, list):
        raise GateError(f"{source} must hold a JSON list")
    allowed: dict[tuple[str, str, str], int] = {}
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or set(entry) != ENTRY_KEYS
            or not isinstance(entry["path"], str)
            or MESSAGES.get(entry["rule"]) != entry["message"]
            or not positive_int(entry["count"])
            or entry_key(entry) in allowed
        ):
            raise GateError(f"{source} has a bad entry: {entry}")
        allowed[entry_key(entry)] = entry["count"]
    return allowed


def read_baseline(root: Path) -> dict[tuple[str, str, str], int]:
    path = root / BASELINE_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise GateError(f"cannot read {BASELINE_PATH}: {error}") from error
    return parse_baseline(text, BASELINE_PATH)


def read_base_baseline(root: Path, ref: str) -> dict[tuple[str, str, str], int] | None:
    """Return the list of the target commit, or None when that commit has no list yet."""
    if not ref or ref.startswith("-"):
        raise GateError(f"bad target commit: {ref!r}")
    if git(root, "cat-file", "-e", f"{ref}^{{commit}}").returncode != 0:
        raise GateError(f"target commit {ref} is not in this checkout")
    if git(root, "cat-file", "-e", f"{ref}:{BASELINE_PATH}").returncode != 0:
        return None
    shown = git(root, "show", f"{ref}:{BASELINE_PATH}")
    if shown.returncode != 0:
        detail = shown.stderr.decode("utf-8", "replace").strip()
        raise GateError(f"git could not read {BASELINE_PATH} at {ref}: {detail}")
    return parse_baseline(shown.stdout.decode("utf-8"), f"{BASELINE_PATH} at {ref}")


def tracked_files(root: Path) -> tuple[list[str], int]:
    """Return the tracked regular files and the number of skipped links and submodules."""
    listed = git(root, "ls-files", "--stage", "-z")
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", "replace").strip()
        raise GateError(f"git ls-files failed in {root}: {detail}")
    paths: dict[str, None] = {}
    skipped = set()
    for record in listed.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not record:
            continue
        header, _tab, path = record.partition("\t")
        mode = header.split(" ", 1)[0]
        if mode in FILE_MODES:
            paths[path] = None
        else:
            skipped.add(path)
    if not paths and not skipped:
        raise GateError(f"Git tracks no file in {root}, so there is nothing to measure")
    return list(paths), len(skipped - set(paths))


def count_lines(content: bytes) -> int | None:
    """Count text lines. A last line without a newline counts too. Binary files return None."""
    if b"\0" in content:
        return None
    newlines = content.count(b"\n")
    return newlines + 1 if content and not content.endswith(b"\n") else newlines


def make_finding(path: str, rule: str, count: int) -> dict:
    return {"path": path, "rule": rule, "message": MESSAGES[rule], "count": count}


def scan(root: Path, max_lines: int, max_bytes: int) -> tuple[list[dict], int, list[str], int]:
    """Measure the tracked files. Return the findings, the measured count, missing paths, skips."""
    paths, skipped = tracked_files(root)
    findings = []
    missing = []
    measured = 0
    for path in sorted(paths):
        file_path = root / path
        if not file_path.exists() and not file_path.is_symlink():
            missing.append(path)
            continue
        if file_path.is_symlink() or not file_path.is_file():
            skipped += 1
            continue
        try:
            content = file_path.read_bytes()
        except OSError as error:
            raise GateError(f"cannot read {path}: {error}") from error
        measured += 1
        line_count = count_lines(content)
        if line_count is not None and line_count > max_lines:
            findings.append(make_finding(path, LINE_RULE, line_count))
        if len(content) > max_bytes:
            findings.append(make_finding(path, BYTE_RULE, len(content)))
    if not measured and not missing:
        raise GateError("no tracked regular file could be measured")
    return findings, measured, missing, skipped


def write_baseline(root: Path, findings: list[dict]) -> None:
    entries = sorted(findings, key=entry_key)
    lines = ",\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries)
    path = root / BASELINE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[\n{lines}\n]\n" if entries else "[]\n", encoding="utf-8")


def limit_of(rule: str, max_lines: int, max_bytes: int) -> str:
    return f"{max_lines} lines" if rule == LINE_RULE else f"{max_bytes} bytes"


def unit_of(rule: str) -> str:
    return "lines" if rule == LINE_RULE else "bytes"


def compare(
    findings: list[dict],
    allowed: dict[tuple[str, str, str], int],
    base: dict[tuple[str, str, str], int] | None,
    max_lines: int,
    max_bytes: int,
) -> tuple[list[str], list[str]]:
    """Return the errors and the notes of one gate run."""
    errors = []
    notes = []
    current = {entry_key(finding): finding["count"] for finding in findings}
    if base is not None:
        for key in sorted(allowed):
            if key not in base:
                errors.append(
                    f"the baseline grew: {key[0]} [{key[1]}] is new in {BASELINE_PATH}. "
                    "The target commit does not list it."
                )
            elif allowed[key] > base[key]:
                errors.append(
                    f"the baseline grew: {key[0]} [{key[1]}] allows {allowed[key]} {unit_of(key[1])}, "
                    f"the target commit allows {base[key]}"
                )
    for key, count in sorted(current.items()):
        limit = limit_of(key[1], max_lines, max_bytes)
        if key not in allowed:
            errors.append(
                f"new large file: {key[0]} [{key[1]}] has {count} {unit_of(key[1])}, the limit is {limit}"
            )
        elif count > allowed[key]:
            errors.append(
                f"large file grew: {key[0]} [{key[1]}] has {count} {unit_of(key[1])}, "
                f"the baseline allows {allowed[key]}"
            )
        elif count < allowed[key]:
            notes.append(
                f"{key[0]} [{key[1]}] shrank to {count} {unit_of(key[1])}, "
                f"the baseline allows {allowed[key]}. "
                "Lower the entry with: python3 -I dev/gates/file_size.py --update"
            )
    for key in sorted(set(allowed) - set(current)):
        errors.append(
            f"listed file is no longer over the limit or no longer tracked: {key[0]} [{key[1]}]. "
            f"Remove its entry from {BASELINE_PATH}: python3 -I dev/gates/file_size.py --update"
        )
    return errors, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root. Default: this repository.")
    parser.add_argument("--update", action="store_true", help="Write every current finding to the baseline.")
    parser.add_argument(
        "--base-ref", help="Target commit. Its baseline is read with git; ours must not grow."
    )
    arguments = parser.parse_args(argv)
    root = arguments.root.resolve()
    try:
        max_lines, max_bytes = read_limits(root)
        findings, measured, missing, skipped = scan(root, max_lines, max_bytes)
        if arguments.update:
            write_baseline(root, findings)
            print(f"File size gate: wrote {len(findings)} entries to {BASELINE_PATH}.")
            return 0
        allowed = read_baseline(root)
        base = read_base_baseline(root, arguments.base_ref) if arguments.base_ref is not None else None
    except (GateError, OSError, UnicodeDecodeError) as error:
        print(f"File size gate could not finish: {error}", file=sys.stderr)
        return 2

    if arguments.base_ref is not None and base is None:
        print(f"The target commit has no baseline at {BASELINE_PATH}. The baseline growth check is skipped.")
    errors, notes = compare(findings, allowed, base, max_lines, max_bytes)
    for error in errors:
        print(f"Error: {error}")
    for note in notes:
        print(f"Note: {note}")
    if missing:
        print(f"Note: {len(missing)} tracked files are missing from the work tree and were not measured:")
        for path in missing:
            print(f"  {path}")
    print(
        f"File size gate: {measured} tracked files checked, {skipped} links or submodules skipped, "
        f"limits {max_lines} lines and {max_bytes} bytes (proposed, growth only), "
        f"{len(findings)} findings, {len(allowed)} in the baseline, {len(errors)} errors."
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
