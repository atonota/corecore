# SPDX-License-Identifier: MIT
"""Compare a Release Group document of the live server with release-group-v16.json (G-54).

The input is the document that the server returns for one Release Group. The audit reads
`version`, the `dependencies` rows, the `environment_variables` rows, `use_app_cache` and
`use_delta_builds`. Rows that the pins file does not name are not compared. The audit does not
read app branches, the default Frappe Version or the site policy.
"""

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PINS_FILE = REPO / "deploy" / "environments" / "release-group-v16.json"
# The server ends every dependency name with this text. The pins file writes PIP and NVM without it.
DEPENDENCY_SUFFIX = "_VERSION"
# In the pins file this key holds the Frappe Version of the pins. It is not a dependency row.
PINS_VERSION_KEY = "name"
FLAGS = ("use_app_cache", "use_delta_builds")


def dependency_name(pin_key):
    return pin_key if pin_key.endswith(DEPENDENCY_SUFFIX) else pin_key + DEPENDENCY_SUFFIX


def version_matches(pinned, found):
    """A pin that ends with `.x` accepts any number in the last place."""
    if not isinstance(found, str):
        return False
    if pinned.endswith(".x"):
        # `\d` also accepts digits of other scripts, so the ASCII digits are named.
        return re.fullmatch(re.escape(pinned[:-1]) + r"[0-9]+", found) is not None
    return found == pinned


def rows_by_name(rows, name_field, setting_field, label, problems):
    """Return the settings of the child rows by name, and the names that are listed twice."""
    if not isinstance(rows, list):
        problems.append(f"{label}: expected a list of rows")
        return {}, set()
    settings = {}
    repeated = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(name_field), str):
            problems.append(f"{label}: a row has no {name_field}")
            continue
        name = row[name_field]
        if name in settings:
            repeated.add(name)
        settings[name] = row.get(setting_field)
    return settings, repeated


def check_release_group(pins, document):
    """Return a message for every pinned setting that the document lacks or holds differently."""
    problems = []
    group = pins["release_group"]

    pinned_version = group["frappe_version"]["name"]
    if document.get("version") != pinned_version:
        problems.append(
            f"version: expected {pinned_version}, found {json.dumps(document.get('version'))}")

    dependencies, repeated = rows_by_name(
        document.get("dependencies"), "dependency", "version", "dependencies", problems)
    for pin_key, pinned in group["bench_dependency_version"].items():
        name = dependency_name(pin_key)
        if pin_key == PINS_VERSION_KEY:
            continue
        # Only a pinned name can fail the audit. Other rows may repeat.
        if name in repeated:
            problems.append(f"dependencies: {name} is listed more than once")
        elif name not in dependencies:
            problems.append(f"dependencies: {name} missing")
        elif not version_matches(pinned, dependencies[name]):
            problems.append(
                f"dependencies: {name} expected {pinned}, found {json.dumps(dependencies[name])}")

    variables, repeated = rows_by_name(
        document.get("environment_variables"), "key", "value", "environment_variables", problems)
    for name, pinned in group["environment_variables"].items():
        if name in repeated:
            problems.append(f"environment_variables: {name} is listed more than once")
        elif name not in variables:
            problems.append(f"environment_variables: {name} missing")
        elif variables[name] != pinned:
            problems.append(
                f"environment_variables: {name} expected {pinned}, found {json.dumps(variables[name])}")

    for flag in FLAGS:
        found = document.get(flag)
        # The server sends a check field as the number 1 or 0.
        if type(found) is not int or found != group[flag]:
            problems.append(f"{flag}: expected {group[flag]}, found {json.dumps(found)}")
    return problems


def load_object(path, label, problems):
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        problems.append(f"{label}: cannot read a JSON object")
        return None
    if not isinstance(loaded, dict):
        problems.append(f"{label}: expected a JSON object")
        return None
    return loaded


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release-group", type=Path, required=True,
                        help="Release Group document of the live server as a JSON object")
    args = parser.parse_args()

    problems = []
    pins = load_object(PINS_FILE, "pins", problems)
    document = load_object(args.release_group, "release_group", problems)
    if pins is not None and document is not None:
        # The server answers a document request with {"data": {...}}. It may add other keys.
        # A Release Group document has no field named "data".
        if isinstance(document.get("data"), dict):
            document = document["data"]
        problems += check_release_group(pins, document)

    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
