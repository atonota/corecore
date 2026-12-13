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


def load_parts(root):
    """Load PARTS. As in load, only a file under the repository root is read."""
    path = (root / "dev/tests/test_license_files.py").resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"{path}: outside repository")
    spec = importlib.util.spec_from_file_location("license_files", path)
    license_files = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(license_files)
    return license_files.PARTS


PARTS = load_parts(ROOT)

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
    # An npm: or maven: prefix is reserved for other manifests and is a file error here.
    if any(name.lstrip().lower().startswith(("npm:", "maven:")) for name in names):
        raise ValueError("reserved prefix")
    # A variable name keeps its written form so the problem line shows it unchanged.
    return {name if "${" in name else re.sub(r"[-_.]+", "-", name).lower() for name in names}


def npm_names(path):
    manifest = read_json(path)
    if not isinstance(manifest, dict):
        raise ValueError("package.json")
    names = set()
    for field in ("dependencies", "devDependencies"):
        specs = manifest.get(field, {})
        # A dependency table that is not an object is a file error.
        if not isinstance(specs, dict):
            raise ValueError(field)
        for name, version in specs.items():
            # A blank or maven: name, a non-text version or an npm: alias is a file error.
            if (not name.strip() or name.lstrip().lower().startswith("maven:")
                    or not isinstance(version, str) or version.lstrip().lower().startswith("npm:")):
                raise ValueError(field)
            names.add(f"npm:{name}")
    return names


def maven_names(path):
    parser, elements, coordinates, names = expat.ParserCreate(), [], {}, set()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    dependency = ["project", "dependencies", "dependency"]

    def reject(*unused):
        raise ValueError("doctype")

    def start(tag, attributes):
        if (":" in tag and elements == dependency[:len(elements)]
                or not elements and tag != "project"
                or elements == ["project"] and tag in ("parent", "dependencyManagement", "profiles")
                or elements in ([*dependency, "groupId"], [*dependency, "artifactId"])):
            raise ValueError(tag)
        elements.append(tag)
        if elements == dependency:
            coordinates.clear()
        elif elements in ([*dependency, "groupId"], [*dependency, "artifactId"]):
            if tag in coordinates:
                raise ValueError(tag)
            coordinates[tag] = []

    def characters(chunk):
        if elements in ([*dependency, "groupId"], [*dependency, "artifactId"]):
            coordinates[elements[-1]].append(chunk)

    def end(tag):
        if elements == dependency:
            pair = ["".join(coordinates.get(key, ())).strip() for key in ("groupId", "artifactId")]
            if not all(pair) or any("${" in text for text in pair):
                raise ValueError("dependency")
            names.add(f"maven:{pair[0]}:{pair[1]}")
        elements.pop()

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler, parser.CharacterDataHandler, parser.EndElementHandler = start, characters, end
    try:
        parser.Parse(path.read_bytes(), True)
    except expat.ExpatError as error:
        raise ValueError("pom.xml") from error
    return names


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
    """Read every manifest and registry file through this single path.

    Any read or parse error adds one problem line for the file and returns None.
    When absent is given, a missing file returns it instead of a problem line.
    """
    try:
        # Only files under the repository root are read, also through a link.
        if not path.resolve().is_relative_to(root.resolve()):
            raise ValueError("outside repository")
        return parse(path)
    except READ_ERRORS as error:
        # A link without a target is a problem, not a missing file.
        if absent is not None and isinstance(error, FileNotFoundError) and not path.is_symlink():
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
        # Every manifest is optional.
        py_names = load(root, root / part / "pyproject.toml", python_names, problems, absent=set())
        js_names = load(root, root / part / "package.json", npm_names, problems, absent=set())
        pom_names = load(root, root / part / "pom.xml", maven_names, problems, absent=set())
        if py_names is None or js_names is None or pom_names is None:
            registry_scan_complete = False
        names = set() if py_names is None else py_names
        # Variables are not resolved, so they are reported as problems.
        # A registry row written the same way still counts as used.
        variables = {name for name in names if "${" in name}
        used.update(variables)
        problems.extend(f"{part}: {name}: unresolved variable" for name in sorted(variables))
        names = (names - variables) | (set() if js_names is None else js_names) | (pom_names or set())

        for name in sorted(names):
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
