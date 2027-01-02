# SPDX-License-Identifier: MIT
"""Fail a tracked code file that has more than 999 lines (LIMIT-CC).

Tests and generated source count. Data files and third-party sources do not count.
An app hooks file may have 1999 lines. The gate rule `hook-dynamic` forbids every import there,
so the file cannot be split and grows with each hook.
An old large file keeps an exception in file_length_baseline.json. Its ceiling may only go down,
and the exception must go once the file is back under the limit.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from forbidden_name import git_output

LIMIT = 999
HOOKS_LIMIT = 1999
BASELINE = Path("dev/ai_readiness/file_length_baseline.json")
CODE_SUFFIXES = {
    ".bash", ".cjs", ".css", ".ftl", ".go", ".groovy", ".htm", ".html", ".j2", ".java", ".jinja",
    ".js", ".jsx", ".kt", ".less", ".mjs", ".mts", ".cts", ".py", ".pyi", ".rs", ".scss", ".sh",
    ".sql", ".svelte", ".ts", ".tsx", ".vue",
}
CODE_PREFIXES = ("Dockerfile", "Jenkinsfile", "Makefile")
THIRD_PARTY_DIRS = {"node_modules", "third_party", "vendor"}


@dataclass(frozen=True, order=True)
class Finding:
    """One file that breaks the line limit or one stale baseline entry."""

    path: str
    line: int
    message: str

    def text(self):
        """Render the finding in the gate's `path:line [rule] message` form."""
        return f"{self.path}:{self.line} [file-length] {self.message}"


def limit_of(name):
    """Return the line limit of a file. The hooks module of an app has the higher limit.

    Frappe loads only apps/<app>/<package>/hooks.py; the apps/<app>/src/<package> layout names the same file.
    """
    parts = name.split("/")
    if len(parts) == 5 and parts[2] == "src":
        del parts[2]
    app_hooks = len(parts) == 4 and parts[0] == "apps" and parts[3] == "hooks.py"
    return HOOKS_LIMIT if app_hooks else LIMIT


def count_lines(content):
    """Count lines like an editor: a last line without a newline still counts."""
    return content.count(b"\n") + (1 if content and not content.endswith(b"\n") else 0)


def is_code(path, content):
    """Return True for source code. Data files, minified and vendored sources are skipped."""
    name = path.name
    if THIRD_PARTY_DIRS.intersection(path.parts) or ".min." in name:
        return False
    if path.suffix in CODE_SUFFIXES or name.startswith(CODE_PREFIXES):
        return True
    return not path.suffix and content.startswith(b"#!")


def tracked_files(root):
    """List the files Git tracks. Untracked and ignored files are not part of the repository."""
    listing = git_output(root, "ls-files", "-z")
    return sorted(name for name in listing.decode("utf-8", "surrogateescape").split("\0") if name)


def measure(root):
    """Return the line count of every tracked code file."""
    counts = {}
    for name in tracked_files(root):
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        content = path.read_bytes()
        if is_code(Path(name), content):
            counts[name] = count_lines(content)
    return counts


def load_baseline(root):
    """Read the exceptions of old large files. A missing file means no exceptions."""
    path = root / BASELINE
    if not path.exists():
        return {}
    files = json.loads(path.read_text(encoding="utf-8")).get("files", {})
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and type(count) is int for name, count in files.items()
    ):
        raise ValueError(f"{BASELINE} must map file paths to line counts.")
    return files


def check(root, counts=None, baseline=None):
    """Compare the measured files with the limit and the baseline. Return the findings."""
    counts = measure(root) if counts is None else counts
    baseline = load_baseline(root) if baseline is None else baseline
    findings = []
    for name, count in counts.items():
        ceiling = baseline.get(name)
        limit = limit_of(name)
        if count <= limit:
            continue
        if ceiling is None:
            kind = "An app hooks file" if limit == HOOKS_LIMIT else "A code file"
            message = f"File has {count} lines. {kind} may have at most {limit} lines. Split it."
        elif count > ceiling:
            message = f"Old large file grew from {ceiling} to {count} lines. It may only shrink."
        elif count < ceiling:
            message = f"File shrank to {count} lines. Lower its ceiling in {BASELINE} (run with --update)."
        else:
            continue
        findings.append(Finding(name, count, message))
    for name, ceiling in baseline.items():
        limit = limit_of(name)
        if counts.get(name, 0) <= limit:
            message = f"File is at or under {limit} lines or gone. Remove its exception from {BASELINE}."
            findings.append(Finding(name, 1, message))
    return sorted(findings)


def update(root, counts, baseline):
    """Lower ceilings and drop exceptions that are no longer needed. Never raise or add one."""
    lowered = {
        name: min(ceiling, counts[name])
        for name, ceiling in sorted(baseline.items())
        if counts.get(name, 0) > limit_of(name)
    }
    text = json.dumps({"limit": LIMIT, "files": lowered}, indent=2) + "\n"
    (root / BASELINE).write_text(text, encoding="utf-8")
    return lowered


def main(argv=None):
    """Run the check from the command line. Exit 1 on a finding and 2 on an input error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--update", action="store_true", help="Lower ceilings of files that shrank.")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        counts = measure(root)
        baseline = load_baseline(root)
        if args.update:
            baseline = update(root, counts, baseline)
        findings = check(root, counts, baseline)
    except Exception as error:  # Git, file and baseline errors all mean "not checked".
        print(f"file-length: {error}", file=sys.stderr)
        return 2
    for finding in findings:
        print(finding.text())
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
