#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check that source files carry an SPDX license header (G-118).

A source file names its license in its first five lines, for example
"# SPDX-License-Identifier: MIT". The expected license comes from the part that holds the file.
The parts and their licenses live in the PARTS table of dev/tests/test_license_files.py.
A file outside every part follows the MIT license of the repository root.

Files that existed without a header are listed in dev/licenses/spdx-baseline.txt and pass.
A baseline line whose file is gone, or whose file now has a header, fails, so the list only
shrinks. Run from the repository root: python3 -I dev/licenses/check_spdx.py
"""

import functools
import importlib.util
import io
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tokenize
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[1]
PARTS_SOURCE = REPOSITORY / "dev" / "tests" / "test_license_files.py"

BASELINE_NAME = "dev/licenses/spdx-baseline.txt"
# The first reviewed inventory, used until the target branch contains a baseline.
INITIAL_INVENTORY = "c023c14bba2377a98bd190a0d914f934ac14c0a4"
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


# A here-document delimiter is a shell word. Quote removal gives its closing line.
SHELL_HEREDOC = re.compile(
    r"""<<(-?)[ \t]*((?:[^\s|&;<>()'"\\]+|'[^']*'|"(?:[^"\\]|\\.)*"|\\[^\n])+)"""
)
# In .tsx, "<T," "<T =" and "<T extends X" open type parameters, not a JSX tag.
TSX_TYPE_PARAMETERS = re.compile(
    r"<\s*(?:const\s+)?[A-Za-z_$][\w$]*\s*"
    r"(?:[,=]|extends\b(?!\s*[=>/])[^;]*?>\s*\()"
)
HASH_HEADER = re.compile(r"[ \t]*#[ \t]*SPDX-License-Identifier:[ \t]*(.*?)[ \t]*\n?")


def shell_header_licenses(lines):
    """Track shell words and here-documents before accepting a full-line comment."""
    quote = ""
    word_start = True
    heredocs = []
    reading_body = False
    # Closers still open in an arithmetic expansion or command. A "<<" there is a shift.
    arithmetic = []
    for line in lines:
        if reading_body:
            delimiter, strip_tabs = heredocs[0]
            content = line.rstrip("\n")
            if (content.lstrip("\t") if strip_tabs else content) == delimiter:
                heredocs.pop(0)
                reading_body = bool(heredocs)
            continue
        if not quote and not arithmetic and word_start:
            match = HASH_HEADER.fullmatch(line)
            if match:
                yield match.group(1)
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\" and quote != "'":
                if line[i + 1 : i + 2] != "\n":
                    word_start = False
                i += 2
                continue
            if quote:
                if ch == quote[-1]:
                    quote = ""
            elif arithmetic:
                if ch in "([":
                    arithmetic.append(")" if ch == "(" else "]")
                elif ch == arithmetic[-1]:
                    arithmetic.pop()
                elif ch in "'\"":
                    quote = ch
                word_start = False
            elif line.startswith("$((", i) or word_start and line.startswith("((", i):
                arithmetic = [")", ")"]
                word_start = False
                i += 3 if ch == "$" else 2
                continue
            elif line.startswith("$[", i):
                arithmetic = ["]"]
                word_start = False
                i += 2
                continue
            elif line.startswith("$'", i):
                quote = "$'"
                word_start = False
                i += 2
                continue
            elif ch in "'\"":
                quote = ch
                word_start = False
            elif ch == "#" and word_start:
                word_start = True
                reading_body = bool(heredocs)
                break
            elif line.startswith("<<<", i):
                i += 3
                word_start = True
                continue
            elif line.startswith("<<", i):
                match = SHELL_HEREDOC.match(line, i)
                if match:
                    delimiter = shlex.split(match.group(2))[0]
                    heredocs.append((delimiter, bool(match.group(1))))
                    i = match.end()
                    word_start = False
                    continue
            else:
                word_start = ch in " \t\n;&|()<>"
                if ch == "\n":
                    reading_body = bool(heredocs)
            i += 1


def web_header_licenses(lines, suffix):
    """Read standalone comment lines while tracking multiline web syntax."""
    stack = ["code"]
    operand_expected = True
    for line_number, raw in enumerate(lines):
        line = raw.rstrip("\r\n")
        first = len(line) - len(line.lstrip())
        index = 0
        while index < len(line):
            state = stack[-1]
            char = line[index]
            pair = line[index:index + 2]
            if state == "block":
                end = line.find("*/", index)
                body = line[index:end if end >= 0 else len(line)]
                if index <= first and (end < 0 or not line[end + 2:].strip()):
                    match = re.fullmatch(r"\s*\**\s*SPDX-License-Identifier:\s*(.*?)\s*", body)
                    if match:
                        yield match.group(1)
                if end < 0:
                    break
                stack.pop()
                index = end + 2
            elif state in ("'", '"', "`"):
                if char == "\\":
                    index += 2
                elif state == "`" and pair == "${":
                    stack.append("expression")
                    operand_expected = True
                    index += 2
                else:
                    if char == state:
                        stack.pop()
                        operand_expected = False
                    index += 1
            elif state in ("jsx", "tag", "closing"):
                if state == "jsx" and pair == "</":
                    stack[-1] = "closing"
                    index += 2
                elif state == "jsx" and char == "<":
                    stack.append("tag")
                    index += 1
                elif state == "closing" and char == ">" or state == "tag" and pair == "/>":
                    stack.pop()
                    operand_expected = False
                    index += 1 if char == ">" else 2
                elif state == "tag" and char == ">":
                    stack[-1] = "jsx"
                    index += 1
                else:
                    if char == "{":
                        stack.append("expression")
                        operand_expected = True
                    elif state == "tag" and char in ("'", '"'):
                        stack.append(char)
                    index += 1
            elif pair == "//":
                if index == first:
                    match = re.fullmatch(r"//\s*SPDX-License-Identifier:\s*(.*?)\s*", line[index:])
                    if match:
                        yield match.group(1)
                break
            elif pair == "/*":
                stack.append("block")
                index += 2
                # The opening delimiter can itself start a standalone header.
                if index - 2 == first:
                    first = index
            elif char in ("'", '"', "`"):
                stack.append(char)
                index += 1
            elif (
                suffix == ".tsx"
                and operand_expected
                and re.match(r"<(?:[A-Za-z]|>)", line[index:])
                and not TSX_TYPE_PARAMETERS.match("".join(lines[line_number:]), index)
            ):
                stack.append("tag")
                index += 1
            elif char == "/" and operand_expected:
                # A regex literal can contain quotes, backticks and comment-like text.
                regex = re.match(r"/(?:\\.|\[(?:\\.|[^\]\\])*\]|[^/\\\[])+/[a-z]*", line[index:])
                index += regex.end() if regex else 1
                operand_expected = False
            elif char.isalnum() or char in "_$":
                word = re.match(r"[\w$]+", line[index:]).group()
                operand_expected = word in {"return", "throw", "case", "yield", "await", "typeof", "void"}
                index += len(word)
            else:
                if state == "expression":
                    if char == "{":
                        stack.append("expression")
                    elif char == "}":
                        stack.pop()
                if not char.isspace():
                    operand_expected = char not in ")]}."
                index += 1


def header_licenses(path):
    """Yield each SPDX identifier in the first lines of `path`."""
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        lines = list(itertools.islice(handle, HEADER_LINES))
    if not any("SPDX-License-Identifier:" in line for line in lines):
        return
    if path.suffix == ".sh":
        yield from shell_header_licenses(lines)
    elif path.suffix != ".py":
        yield from web_header_licenses(lines, path.suffix)
    else:
        yield from python_header_licenses(lines)


def python_header_licenses(lines):
    reader = io.StringIO("".join(lines)).readline
    try:
        for token in tokenize.generate_tokens(reader):
            if token.type == tokenize.COMMENT and not token.line[:token.start[1]].strip():
                match = HASH_HEADER.fullmatch(token.string)
                if match:
                    yield match.group(1)
    except (tokenize.TokenError, IndentationError):
        # A multiline construct may continue past the header window.
        return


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


def git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def ensure_commit(root, sha):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid review commit")
    try:
        git(root, "cat-file", "-e", sha + "^{commit}")
    except subprocess.CalledProcessError:
        git(root, "fetch", "--no-tags", "--depth=1", "origin", sha)


def review_base(root):
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    if event_path:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        if "pull_request" in event:
            sha = event["pull_request"]["base"]["sha"]
            ensure_commit(root, sha)
            return sha
        # A manual run has no "before". A new branch has the all-zero commit there.
        sha = event.get("before")
        if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) and sha.strip("0"):
            ensure_commit(root, sha)
            return sha
    return local_base(root)


def local_base(root):
    try:
        git(root, "rev-parse", "--verify", "--quiet", "origin/main^{commit}")
    except subprocess.CalledProcessError:
        # Without the target branch, the last commit holds the reviewed baseline.
        return "HEAD"
    return git(root, "merge-base", "HEAD", "origin/main")


def reviewed_paths(root, base_ref):
    if not git(root, "ls-tree", base_ref, "--", BASELINE_NAME):
        base_ref = INITIAL_INVENTORY
        if os.environ.get("GITHUB_EVENT_PATH"):
            ensure_commit(root, base_ref)
    return baseline_paths(git(root, "show", f"{base_ref}:{BASELINE_NAME}"))


def check(root, base_ref=None):
    """Return a sorted list of problems for the repository at `root`."""
    root = Path(root)
    problems = []
    baseline = read_baseline(root)
    if baseline is None:
        return [f"{BASELINE_NAME}: baseline file is missing"]

    try:
        allowed = reviewed_paths(root, base_ref or review_base(root))
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        return [f"{BASELINE_NAME}: could not read review baseline ({error})"]
    for relative in baseline - allowed:
        problems.append(f"{relative}: added to {BASELINE_NAME} since the review base")

    seen = set()
    for relative in source_files(root):
        seen.add(relative)
        headers = list(header_licenses(root / relative))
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
