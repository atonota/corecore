#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Audit direct dependency names offline. Run with python3 -I dev/licenses/check_dependencies.py."""

import importlib.util
import json
import re
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("license_files", ROOT / "dev/tests/test_license_files.py")
license_files = importlib.util.module_from_spec(spec)
spec.loader.exec_module(license_files)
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
    return json.loads(path.read_text(encoding="utf-8"))


def python_names(path):
    with path.open("rb") as stream:
        manifest = tomllib.load(stream)
    requirements = manifest.get("project", {}).get("dependencies", [])
    if not isinstance(requirements, list):
        raise ValueError("dependencies")
    names = set()
    for requirement in requirements:
        match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
        if not match:
            raise ValueError("dependency name")
        names.add(match[1])
    names.update(manifest.get("tool", {}).get("bench", {}).get("frappe-dependencies", {}).keys())
    return {re.sub(r"[-_.]+", "-", name).lower() for name in names}


def maven_names(path):
    project = ET.parse(path).getroot()
    if project.tag.split("}")[-1] != "project":
        raise ValueError("expected Maven project")
    names = set()
    for prefix in ("", "{*}profiles/{*}profile/"):
        for dependency in project.findall(prefix + "{*}dependencies/{*}dependency"):
            group = dependency.findtext("{*}groupId", "").strip()
            artifact = dependency.findtext("{*}artifactId", "").strip()
            if not group or not artifact:
                raise ValueError("dependency coordinates")
            names.add(f"{group}:{artifact}")
    return names


def npm_names(path):
    manifest = read_json(path)
    return manifest.get("dependencies", {}).keys() | manifest.get("devDependencies", {}).keys()


def read_rows(path, fields):
    rows = read_json(path)
    if not isinstance(rows, list):
        raise ValueError("expected rows")
    for row in rows:
        if not all(isinstance(row[field], str) and row[field].strip() for field in fields):
            raise ValueError("empty field")
    return rows


READ_ERRORS = (OSError, ValueError, TypeError, AttributeError, ET.ParseError, LookupError)


def check(root):
    records = root / "dev/licenses"
    path = records / "dependency-licenses.json"
    try:
        rows = read_rows(path, ("package", "license", "source"))
        registry = {row["package"]: row["license"] for row in rows}
        if len(registry) != len(rows):
            raise ValueError("duplicate package")
        path = records / "dependency-decisions.json"
        decisions = {(row["part"], row["package"], row["license"])
                     for row in read_rows(path, ("part", "package", "license", "status"))
                     if row["status"] == "karar bekliyor"}
    except READ_ERRORS:
        return [f"{path.relative_to(root)}: unreadable or invalid"], 0

    problems = []
    pending = set()
    used = set()
    registry_scan_complete = True
    for part, (_, part_license, _, _) in PARTS.items():
        for filename, reader in (("pyproject.toml", python_names), ("pom.xml", maven_names),
                                 ("package.json", npm_names)):
            path = root / part / filename
            if not path.exists():
                continue
            try:
                names = reader(path)
                if reader is npm_names and names:
                    path = path.with_name("package-lock.json")
                    packages = read_json(path)["packages"]
                    licenses = {name: packages.get(f"node_modules/{name}", {}).get("license") or "unverified"
                                for name in names}
                    if not all(isinstance(spdx, str) for spdx in licenses.values()):
                        raise ValueError("license")
                else:
                    licenses = {}
            except READ_ERRORS:
                problems.append(f"{path.relative_to(root)}: unreadable or invalid")
                if reader is not npm_names:
                    registry_scan_complete = False
                continue

            for name in sorted(names):
                if reader is npm_names:
                    spdx = licenses[name]
                else:
                    used.add(name)
                    if name not in registry:
                        problems.append(f"{part}: {name}: missing registry entry")
                        continue
                    spdx = registry[name]
                if spdx not in ALLOWED[part_license]:
                    key = (part, name, spdx)
                    if key in decisions:
                        pending.add(key)
                    else:
                        problems.append(f"{part}: {name}: {spdx}: decision required")

    if registry_scan_complete:
        problems.extend(f"{name}: unused registry entry" for name in sorted(registry.keys() - used))
    return problems, len(pending)


if __name__ == "__main__":
    issues, count = check(ROOT)
    for issue in issues:
        print(issue)
    print(f"Karar bekleyen: {count}")
    sys.exit(bool(issues))
