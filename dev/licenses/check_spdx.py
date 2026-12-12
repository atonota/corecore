#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check that source files carry an SPDX license header (G-118).

A source file names its license in its first five lines, on a line that starts with
"#", "//", "/*" or "*", for example "# SPDX-License-Identifier: MIT". The check reads only
the text of those lines. It parses no language and runs no other process. It catches a
forgotten header. It is not a security boundary against a deliberate bypass.

The expected license comes from the part that holds the file. The parts and their licenses
live in the PARTS table of dev/tests/test_license_files.py. A file outside every part follows
the MIT license of the repository root.

Files that existed without a header are listed in dev/licenses/spdx-baseline.txt and pass.
A baseline line whose file is gone, or whose file now has a header, fails. A person sees a
new baseline line in the pull request diff.

Run from the repository root: python3 -I dev/licenses/check_spdx.py
"""

import functools
import importlib.util
import itertools
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[1]
PARTS_SOURCE = REPOSITORY / "dev" / "tests" / "test_license_files.py"

BASELINE_NAME = "dev/licenses/spdx-baseline.txt"
ROOT_LICENSE = "MIT"
HEADER_LINES = 5
SUFFIXES = (".py", ".js", ".ts", ".tsx", ".sh")

# Generated, installed or copied-in folders. Their files are not ours to label.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "vendor",
        "third_party",
        "generated",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        "fixtures",
    }
)


@functools.cache
def load_parts():
    """Import the PARTS table from the license file test instead of copying it."""
    spec = importlib.util.spec_from_file_location("license_files_table", PARTS_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.PARTS


def part_licenses():
    return {part: spec[1] for part, spec in load_parts().items()}


def expected_license(relative):
    """Return the license of the deepest part that holds the posix path `relative`."""
    best_part = ""
    best_license = ROOT_LICENSE
    for part, spdx in part_licenses().items():
        if relative.startswith(part + "/") and len(part) > len(best_part):
            best_part, best_license = part, spdx
    return best_license


COMMENT_STARTS = ("#", "//", "/*", "*")
MARKER = "SPDX-License-Identifier:"


def header_licenses(path):
    """Return the SPDX identifier of each comment line among the first lines of `path`.

    This is plain text matching, not a parser. It catches a forgotten header, not a deliberate trick.
    """
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        lines = list(itertools.islice(handle, HEADER_LINES))
    licenses = []
    for line in lines:
        text = line.strip()
        if text.startswith(COMMENT_STARTS) and MARKER in text:
            name = text.split(MARKER, 1)[1].strip()
            licenses.append(name.removesuffix("*/").strip())
    return licenses


def source_files(root):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if name.endswith(SUFFIXES):
                yield (Path(folder) / name).relative_to(root).as_posix()


def read_baseline(root):
    path = root / BASELINE_NAME
    if not path.is_file():
        return None
    return baseline_paths(path.read_text(encoding="utf-8"))


def baseline_paths(contents):
    lines = (line.strip() for line in contents.splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def check(root):
    """Return a sorted list of problems for the repository at `root`."""
    root = Path(root)
    problems = []
    baseline = read_baseline(root)
    if baseline is None:
        return [f"{BASELINE_NAME}: baseline file is missing"]

    seen = set()
    for relative in source_files(root):
        seen.add(relative)
        try:
            headers = header_licenses(root / relative)
        except OSError as error:
            # One unreadable file must not hide the problems of the others.
            problems.append(f"{relative}: could not read the file ({error.strerror})")
            continue
        expected = expected_license(relative)
        if not headers:
            if relative not in baseline:
                problems.append(f"{relative}: no SPDX-License-Identifier header ({expected})")
            continue
        for found in headers:
            if found != expected:
                problems.append(f"{relative}: SPDX header says {found}, expected {expected}")
        if relative in baseline and all(found == expected for found in headers):
            problems.append(f"{relative}: has a header now, remove it from {BASELINE_NAME}")

    for relative in sorted(baseline - seen):
        problems.append(f"{relative}: listed in {BASELINE_NAME} but not a checked source file")
    return sorted(problems)


def main():
    problems = check(REPOSITORY)
    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        print(f"{len(problems)} SPDX problem(s)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
