#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check that source files carry an SPDX license header (G-118).

A source file names its license in its first five lines. The marker opens the body of a
comment that starts with "#", "//", "/*" or "*", for example "# SPDX-License-Identifier: MIT".
A marker in the middle of a comment is not a header. The check reads only the text of those
lines. It parses no language and runs no other process. It catches a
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
import stat
import sys
from pathlib import Path, PurePosixPath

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
BLOCK_STARTS = ("/*", "*")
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
        body = comment_body(text)
        if body is not None and body.startswith(MARKER):
            name = body.removeprefix(MARKER).strip()
            # Only a block comment closes with "*/". After "#" or "//" it is part of the name.
            if text.startswith(BLOCK_STARTS):
                name = name.removesuffix("*/").strip()
            licenses.append(name)
    return licenses


def comment_body(text):
    """Return the text after the comment start of `text`, or None for a code line."""
    for start in COMMENT_STARTS:
        if text.startswith(start):
            return text.removeprefix(start).strip()
    return None


def source_files(root, unreadable):
    """Yield checked files under `root`. Add each folder that cannot be read to `unreadable`."""
    for folder, dirs, files in os.walk(root, onerror=unreadable.append):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if name.endswith(SUFFIXES):
                yield (Path(folder) / name).relative_to(root).as_posix()


def read_baseline(root):
    path = root / BASELINE_NAME
    if not path.is_file():
        return None
    # A read error escapes to check(), which reports it and stops the scan.
    return baseline_paths(path.read_text(encoding="utf-8"))


def baseline_paths(contents):
    lines = (line.strip() for line in contents.splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def check(root):
    """Return a sorted list of problems for the repository at `root`."""
    root = Path(root)
    problems = []
    try:
        baseline = read_baseline(root)
    except OSError as error:
        return [f"{BASELINE_NAME}: could not read the baseline file ({error.strerror or error})"]
    except UnicodeDecodeError as error:
        return [f"{BASELINE_NAME}: could not read the baseline file ({error.reason})"]
    if baseline is None:
        return [f"{BASELINE_NAME}: baseline file is missing"]

    seen = set()
    unreadable = []
    for relative in source_files(root, unreadable):
        try:
            # Open only a regular file. A pipe or a device could block the scan.
            if not stat.S_ISREG(os.stat(root / relative).st_mode):
                continue
            seen.add(relative)
            headers = header_licenses(root / relative)
        except OSError as error:
            # One unreadable file must not hide the problems of the others.
            seen.add(relative)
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

    unlisted = set()
    for error in unreadable:
        # One unreadable folder must not hide the problems of the others.
        folder = Path(error.filename).relative_to(root).as_posix()
        unlisted.add(PurePosixPath(folder))
        problems.append(f"{folder}: could not read the folder ({error.strerror})")

    for relative in sorted(baseline - seen):
        if unlisted.intersection(PurePosixPath(relative).parents):
            # The folder error above covers it. The file may still be there.
            continue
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
