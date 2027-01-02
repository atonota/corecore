# SPDX-License-Identifier: MIT
"""Check that suite apps fit the target Frappe and Python before they are installed (SU-02).

dev/bootstrap.py runs this check before it creates a site or calls install-app. Run it alone with:

    env/bin/python /workspace/dev/suite_compat.py --app platform_core --app suite

The check reads only files in the bench:
- the Frappe version in apps/frappe/frappe/__init__.py, which must have the target major version,
- requires-python of each app's pyproject.toml, against the running Python,
- [tool.bench.frappe-dependencies] of each app, against the Frappe version found.
An app without pyproject.toml declares no range and is not checked. Any problem exits with 1.
"""

import argparse
import json
import operator
import platform
import re
import sys
import tomllib
from pathlib import Path

BENCH = Path("/home/frappe/frappe-bench")
# Corecore runs on Frappe 16. A bench on the develop branch reports 17.0.0-dev, which Suite's
# own range (<18.0.0) still admits, so the target is checked apart from the app ranges.
TARGET_FRAPPE_MAJOR = 16
VERSION = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?([-.]?(?:dev|a|b|rc)\d*)?")
CLAUSE = re.compile(r"(>=|<=|==|!=|~=|>|<)\s*(\S+)")
OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne,
             ">": operator.gt, "<": operator.lt}


def parse_version(text: str) -> tuple[int, int, int, int]:
    """Return a comparable version; a pre-release such as 17.0.0-dev sorts before 17.0.0."""
    found = VERSION.fullmatch(text.strip())
    if not found:
        raise ValueError(text)
    major, minor, patch = (int(part or 0) for part in found.groups()[:3])
    return major, minor, patch, 0 if found.group(4) else 1


def satisfies(version: str, spec: str) -> bool:
    """Return True when the version meets every comma-separated clause of the range."""
    found_version = parse_version(version)
    for clause in filter(None, (part.strip() for part in spec.split(","))):
        found = CLAUSE.fullmatch(clause)
        if not found:
            raise ValueError(spec)
        bound = parse_version(found[2])
        if found[1] == "~=":
            parts = found[2].split(".")
            upper = parse_version(".".join([*parts[:-2], str(int(parts[-2]) + 1)]))[:3] + (0,)
            if not bound <= found_version < upper:
                return False
        elif not OPERATORS[found[1]](found_version, bound):
            return False
        elif found[1] == "<" and bound[3] and found_version[:3] == bound[:3]:
            # As in PEP 440, <17.0.0 also excludes 17.0.0-dev: the develop branch is not 16.
            return False
    return True


def frappe_version(bench: Path) -> str | None:
    """Return the Frappe version written in the bench, or None when it cannot be read."""
    init = bench / "apps/frappe/frappe/__init__.py"
    text = init.read_text(encoding="utf-8") if init.is_file() else ""
    found = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    return found.group(1) if found else None


def app_ranges(bench: Path, app: str) -> dict | None:
    """Return the Python and Frappe ranges that the app declares, or None without pyproject.toml."""
    path = bench / "apps" / app / "pyproject.toml"
    if not path.is_file():
        return None
    pyproject = tomllib.loads(path.read_text(encoding="utf-8"))
    frappe_range = pyproject.get("tool", {}).get("bench", {}).get("frappe-dependencies", {}).get("frappe")
    return {"frappe": frappe_range, "python": pyproject.get("project", {}).get("requires-python")}


def check(bench: Path, apps: list[str], python: str, target: int = TARGET_FRAPPE_MAJOR) -> dict:
    """Compare the bench's Frappe and the running Python with the target and each app's ranges."""
    problems = []
    frappe = frappe_version(bench)
    if frappe is None:
        problems.append("frappe has no __version__ in the bench")
    else:
        try:
            if parse_version(frappe)[0] != target:
                problems.append(f"frappe {frappe} is not the target Frappe {target}")
        except ValueError:
            problems.append(f"frappe has an unreadable version {frappe!r}")
            frappe = None
    ranges = {}
    for app in dict.fromkeys(["frappe", *apps]):
        ranges[app] = declared = app_ranges(bench, app)
        if declared is None:
            continue
        for kind, found in (("Python", python), ("Frappe", frappe)):
            spec = declared[kind.lower()]
            if not spec or found is None or (kind == "Frappe" and app == "frappe"):
                continue
            try:
                if not satisfies(found, spec):
                    problems.append(f"{app} requires {kind} {spec}; found {found}")
            except ValueError:
                problems.append(f"{app} has an unreadable {kind} range {spec!r}")
    return {"frappe": frappe, "target_frappe": target, "python": python, "apps": ranges, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    """Print the JSON report and exit with 1 when any version does not fit."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app", action="append", dest="apps", default=[], help="App to be installed.")
    parser.add_argument("--bench", type=Path, default=BENCH, help="Bench folder.")
    parser.add_argument("--python", default=platform.python_version(), help="Python version of the bench.")
    args = parser.parse_args(argv)
    report = check(args.bench, args.apps, args.python)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
