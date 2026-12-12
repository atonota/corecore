#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Audit direct dependency names offline. Run with python3 -I dev/licenses/check_dependencies.py."""

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("license_files", ROOT / "dev/tests/test_license_files.py")
license_files = importlib.util.module_from_spec(spec)
# Loading a test module must not leave a bytecode cache in the repository.
previous_bytecode_setting = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    spec.loader.exec_module(license_files)
finally:
    sys.dont_write_bytecode = previous_bytecode_setting
PARTS = license_files.PARTS

PERMISSIVE = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC",
              "Apache-2.0 OR BSD-2-Clause", "Apache-2.0 OR BSD-3-Clause"}
GPL = {"GPL-3.0", "GPL-3.0-only", "GPL-3.0-or-later"}
ALLOWED = {
    "MIT": PERMISSIVE,
    "Apache-2.0": PERMISSIVE,
    "GPL-3.0": PERMISSIVE | GPL,
    "AGPL-3.0": PERMISSIVE | GPL | {"AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later"},
}


def read_json(path):
    def reject_constant(name):
        # NaN and Infinity are not valid JSON, so the file is invalid.
        raise ValueError(f"constant {name}")

    def unique_object(pairs):
        # A repeated key would silently hide one of its entries.
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate key")
        return dict(pairs)

    return json.loads(path.read_text(encoding="utf-8"),
                      parse_constant=reject_constant, object_pairs_hook=unique_object)


def python_names(path):
    with path.open("rb") as stream:
        manifest = tomllib.load(stream)
    requirements = manifest.get("project", {}).get("dependencies", [])
    # A requirement that is not text is a file error.
    if not isinstance(requirements, list) or not all(isinstance(line, str) for line in requirements):
        raise ValueError("dependencies")
    frappe_specs = manifest.get("tool", {}).get("bench", {}).get("frappe-dependencies", {})
    # The version text is not interpreted. A version that is not text is a file error.
    if not all(isinstance(spec, str) for spec in frappe_specs.values()):
        raise ValueError("frappe-dependencies")
    names = set()
    for requirement in requirements:
        # The whole line must be a name, optional extras, then the end or a separator.
        # Text after the separator is not interpreted. Any other line is a file error.
        match = re.fullmatch(r"\s*([^\s\[;@<>=!~(]+)\s*(?:\[[^\]]*\])?\s*(?:[@;<>=!~(].*)?", requirement, re.DOTALL)
        if not match:
            raise ValueError("requirement")
        names.add(match[1])
    # A blank dependency name is a file error.
    if not all(name.strip() for name in frappe_specs):
        raise ValueError("frappe-dependencies name")
    names.update(frappe_specs.keys())
    # A variable name keeps its written form so the problem line shows it unchanged.
    return {name if "${" in name else re.sub(r"[-_.]+", "-", name).lower() for name in names}


def npm_names(path):
    manifest = read_json(path)
    names = set()
    for section in ("dependencies", "devDependencies"):
        specs = manifest.get(section, {})
        # The version text is not interpreted. A version that is not text is a file error.
        if not all(isinstance(spec, str) for spec in specs.values()):
            raise ValueError(section)
        # A blank dependency name is a file error.
        if not all(name.strip() for name in specs):
            raise ValueError(f"{section} name")
        names.update(specs.keys())
    return names


def npm_licenses(path, names):
    """Read the lock license of each direct npm dependency."""
    packages = read_json(path)["packages"]
    # A missing license field stays unverified. A field that is not text is a file error.
    licenses = {name: packages.get(f"node_modules/{name}", {}).get("license", "unverified")
                for name in names}
    if not all(isinstance(spdx, str) for spdx in licenses.values()):
        raise ValueError("license")
    return {name: spdx or "unverified" for name, spdx in licenses.items()}


def read_rows(path, fields):
    rows = read_json(path)
    if not isinstance(rows, list):
        raise ValueError("expected rows")
    for row in rows:
        if not all(isinstance(row[field], str) and row[field].strip() for field in fields):
            raise ValueError("empty field")
    return rows


def read_registry(path):
    rows = read_rows(path, ("package", "license", "source"))
    registry = {row["package"]: row["license"] for row in rows}
    if len(registry) != len(rows):
        raise ValueError("duplicate package")
    return registry


def read_decisions(path):
    return {(row["part"], row["package"], row["license"])
            for row in read_rows(path, ("part", "package", "license", "status"))
            if row["status"] == "karar bekliyor"}


READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
               LookupError)


def load(root, path, parse, problems, absent=None):
    """Read every manifest, lock and registry file through this single path.

    Any read or parse error adds one problem line for the file and returns None.
    When absent is given, a missing file returns it instead of a problem line.
    """
    try:
        return parse(path)
    except READ_ERRORS as error:
        if absent is not None and isinstance(error, FileNotFoundError):
            return absent
        problems.append(f"{path.relative_to(root)}: unreadable or invalid")
        return None


def check(root):
    records = root / "dev/licenses"
    problems = []
    # An unreadable record file skips only the comparisons that need it.
    registry = load(root, records / "dependency-licenses.json", read_registry, problems)
    decisions = load(root, records / "dependency-decisions.json", read_decisions, problems)

    pending = set()
    used = set()
    registry_scan_complete = True
    for part, (_, part_license, _, _) in PARTS.items():
        for filename, reader in (("pyproject.toml", python_names), ("package.json", npm_names)):
            path = root / part / filename
            # Every manifest is optional. A missing lock file stays a problem.
            names = load(root, path, reader, problems, absent=set())
            if names is None:
                if reader is not npm_names:
                    registry_scan_complete = False
                continue
            # Variables are not resolved, so they are reported before any lock file is read.
            # A registry row written the same way still counts as used.
            variables = {name for name in names if "${" in name}
            used.update(variables)
            problems.extend(f"{part}: {name}: unresolved variable" for name in sorted(variables))
            names = names - variables
            if reader is npm_names and names:
                licenses = load(root, path.with_name("package-lock.json"),
                                lambda lock: npm_licenses(lock, names), problems)
                if licenses is None:
                    continue

            for name in sorted(names):
                if reader is npm_names:
                    spdx = licenses[name]
                else:
                    used.add(name)
                    if registry is None:
                        continue
                    if name not in registry:
                        problems.append(f"{part}: {name}: missing registry entry")
                        continue
                    spdx = registry[name]
                if spdx not in ALLOWED[part_license] and decisions is not None:
                    key = (part, name, spdx)
                    if key in decisions:
                        pending.add(key)
                    else:
                        problems.append(f"{part}: {name}: {spdx}: decision required")

    if registry is not None and registry_scan_complete:
        problems.extend(f"{name}: unused registry entry" for name in sorted(registry.keys() - used))
    return problems, len(pending)


if __name__ == "__main__":
    issues, count = check(ROOT)
    for issue in issues:
        # A non-printable character such as a line separator, a control character or an
        # invisible direction mark is escaped, so one problem stays on one visible line.
        line = "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii")
                       for ch in issue)
        # A character the output cannot encode is escaped instead of stopping the run.
        encoding = sys.stdout.encoding or "utf-8"
        print(line.encode(encoding, "backslashreplace").decode(encoding))
    print(f"Karar bekleyen: {count}")
    sys.exit(bool(issues))
