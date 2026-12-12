#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Audit direct dependency names offline. Run with python3 -I dev/licenses/check_dependencies.py."""

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from xml.parsers import expat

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
        # Only the full name part counts. A variable in the version or address part is ignored.
        names.add(re.match(r"\s*([^\s\[;@<>=!~(]*)", requirement)[1])
    names.update(frappe_specs.keys())
    # A variable name keeps its written form so the problem line shows it unchanged.
    return {name if "${" in name else re.sub(r"[-_.]+", "-", name).lower() for name in names}


MAVEN_DEPENDENCY_PATHS = {
    ("project", "dependencies", "dependency"),
    ("project", "profiles", "profile", "dependencies", "dependency"),
}


def refuse_declaration(*_args):
    raise ValueError("Maven file declares a DOCTYPE or an entity")


def maven_names(path):
    """Read direct Maven coordinates with expat. A DOCTYPE or an entity is refused."""
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = refuse_declaration
    parser.EntityDeclHandler = refuse_declaration
    parser.UnparsedEntityDeclHandler = refuse_declaration
    parser.ExternalEntityRefHandler = refuse_declaration
    stack = []
    project_namespace = []
    coordinates = {}
    names = set()

    def in_coordinate():
        return tuple(stack[:-1]) in MAVEN_DEPENDENCY_PATHS and stack[-1] in ("groupId", "artifactId")

    def refuse_in_coordinate(*_args):
        # Markup inside a coordinate would silently split or hide its text.
        if in_coordinate():
            raise ValueError("unexpected structure in dependency coordinate")

    def start(name, attributes):
        refuse_in_coordinate()
        namespace, _, local = name.rpartition("}")
        if not stack:
            if local != "project":
                raise ValueError("expected Maven project")
            project_namespace.append(namespace)
        # An element from another namespace never matches a Maven path.
        stack.append(local if namespace == project_namespace[0] else None)
        if tuple(stack[:-1]) in MAVEN_DEPENDENCY_PATHS and stack[-1] is None:
            raise ValueError("foreign element inside dependency")
        if tuple(stack) in MAVEN_DEPENDENCY_PATHS:
            coordinates.clear()
        elif in_coordinate():
            # A repeated coordinate would silently join two names. Text chunks still join.
            if stack[-1] in coordinates or attributes:
                raise ValueError("repeated dependency coordinate or coordinate attribute")
            coordinates[stack[-1]] = ""

    def end(_name):
        if tuple(stack) in MAVEN_DEPENDENCY_PATHS:
            group = coordinates.get("groupId", "").strip()
            artifact = coordinates.get("artifactId", "").strip()
            if not group or not artifact:
                raise ValueError("dependency coordinates")
            names.add(f"{group}:{artifact}")
        stack.pop()

    def characters(chunk):
        if in_coordinate():
            coordinates[stack[-1]] += chunk

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    parser.CommentHandler = refuse_in_coordinate
    parser.ProcessingInstructionHandler = refuse_in_coordinate
    parser.Parse(path.read_bytes(), True)
    return names


def npm_names(path):
    manifest = read_json(path)
    names = set()
    for section in ("dependencies", "devDependencies"):
        specs = manifest.get(section, {})
        # The version text is not interpreted. A version that is not text is a file error.
        if not all(isinstance(spec, str) for spec in specs.values()):
            raise ValueError(section)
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
               LookupError, expat.ExpatError)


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
    registry = load(root, records / "dependency-licenses.json", read_registry, problems)
    if registry is None:
        return problems, 0
    decisions = load(root, records / "dependency-decisions.json", read_decisions, problems)
    if decisions is None:
        return problems, 0

    pending = set()
    used = set()
    registry_scan_complete = True
    for part, (_, part_license, _, _) in PARTS.items():
        for filename, reader in (("pyproject.toml", python_names), ("pom.xml", maven_names),
                                 ("package.json", npm_names)):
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
        # A line break in a name must not split one problem into several output lines.
        line = issue.replace("\r", "\\r").replace("\n", "\\n")
        # A character the output cannot encode is escaped instead of stopping the run.
        encoding = sys.stdout.encoding or "utf-8"
        print(line.encode(encoding, "backslashreplace").decode(encoding))
    print(f"Karar bekleyen: {count}")
    sys.exit(bool(issues))
