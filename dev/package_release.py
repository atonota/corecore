#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Release checks for the public corecore packages (G-172).

Every package in dev/public_packages.json must have:
- a SemVer version (MAJOR.MINOR.PATCH) in its pyproject.toml,
- a change note (CHANGELOG.md) with a "## <version>" entry for that version,
- a non-empty license file that the package build ships (pyproject "license-files").

The version rule: the major number grows only for an incompatible change. An incompatible change
is written under a "### Uyumsuz değişiklikler" (or "### Breaking changes") heading in the entry.
Below 1.0.0 an incompatible change grows the minor number, as SemVer allows.

The rule is checked between consecutive change note entries and, with --base-ref, against the
version of the target commit.

Publishing stays closed until the owner decides the distribution model (K-65). "--publish" runs
every check and then refuses while "publish_allowed" is false. It never uploads anything itself.
"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "dev/public_packages.json"

VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
ENTRY = re.compile(r"^## +(\S+)\s*$", re.MULTILINE)
BREAKING = re.compile(r"^### +(Uyumsuz değişiklikler|Breaking changes)\s*$", re.MULTILINE | re.IGNORECASE)


def load_manifest(root):
    return json.loads((Path(root) / MANIFEST).read_text(encoding="utf-8"))


def parse_version(text):
    match = VERSION.match(text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def changelog_entries(text):
    """Return [(version, entry text)] in file order, newest first."""
    matches = list(ENTRY.finditer(text))
    entries = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        entries.append((match.group(1), text[match.end():end]))
    return entries


def changelog_entry(text, version):
    return next((entry for found, entry in changelog_entries(text) if found == version), None)


def is_breaking(entry):
    return bool(BREAKING.search(entry or ""))


def check_version_change(name, old, new, entry):
    """Check one step from version old to version new. entry is the change note of new."""
    old_v, new_v = parse_version(old), parse_version(new)
    if old_v is None or new_v is None:
        return [f"{name}: version {old!r} -> {new!r} is not MAJOR.MINOR.PATCH"]
    if old_v == new_v:
        return []
    allowed = {
        (old_v[0] + 1, 0, 0): "major",
        (old_v[0], old_v[1] + 1, 0): "minor",
        (old_v[0], old_v[1], old_v[2] + 1): "patch",
    }
    bump = allowed.get(new_v)
    if bump is None:
        return [f"{name}: version {old} -> {new} is not the next major, minor or patch version"]
    breaking = is_breaking(entry)
    if bump == "major" and not breaking:
        return [f"{name}: major version {old} -> {new} needs an incompatible change in the change note"]
    if breaking:
        needed = "major" if old_v[0] >= 1 else "minor"
        if bump != "major" and bump != needed:
            return [f"{name}: incompatible change in {new} needs a {needed} version, not {bump}"]
    return []


def read_pyproject(package_dir):
    path = package_dir / "pyproject.toml"
    if not path.is_file():
        return None
    return tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})


def check_packages(root, manifest):
    """Check the current files of every public package. Return the problems."""
    root = Path(root)
    problems = []
    for package in manifest.get("packages", []):
        name = package.get("name", package.get("path", "?"))
        package_dir = root / package["path"]
        if not package_dir.is_dir():
            problems.append(f"{name}: package folder {package['path']} is missing")
            continue
        license_name = package.get("license_file", "LICENSE")
        license_path = package_dir / license_name
        if not license_path.is_file() or not license_path.read_text(encoding="utf-8").strip():
            problems.append(f"{name}: license file {package['path']}/{license_name} is missing or empty")
        project = read_pyproject(package_dir)
        if project is None:
            problems.append(f"{name}: pyproject.toml is missing")
            continue
        if license_name not in project.get("license-files", []):
            problems.append(f"{name}: pyproject license-files does not ship {license_name}")
        version = project.get("version")
        if parse_version(version) is None:
            problems.append(f"{name}: version {version!r} is not MAJOR.MINOR.PATCH")
            continue
        changelog_path = package_dir / package.get("changelog", "CHANGELOG.md")
        if not changelog_path.is_file():
            problems.append(f"{name}: change note {changelog_path.name} is missing")
            continue
        entries = changelog_entries(changelog_path.read_text(encoding="utf-8"))
        if not entries or entries[0][0] != version:
            problems.append(f"{name}: the first change note entry must be ## {version}")
        for (newer, entry), (older, _) in zip(entries, entries[1:]):
            problems.extend(check_version_change(name, older, newer, entry))
    return problems


def base_version(root, base_ref, path):
    """Return the pyproject version of path at base_ref, or None if the package is new there."""
    run = subprocess.run(
        ["git", "show", f"{base_ref}:{path}/pyproject.toml"],
        cwd=root, capture_output=True, text=True, check=False,
    )
    if run.returncode != 0:
        return None
    return tomllib.loads(run.stdout).get("project", {}).get("version")


def check_against_base(root, manifest, base_ref):
    root = Path(root)
    problems = []
    for package in manifest.get("packages", []):
        name = package.get("name", package["path"])
        old = base_version(root, base_ref, package["path"])
        project = read_pyproject(root / package["path"])
        if old is None or project is None:
            continue
        new = project.get("version")
        changelog_path = root / package["path"] / package.get("changelog", "CHANGELOG.md")
        text = changelog_path.read_text(encoding="utf-8") if changelog_path.is_file() else ""
        problems.extend(check_version_change(name, old, new, changelog_entry(text, new)))
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(ROOT), help="Repository root")
    parser.add_argument("--base-ref", help="Target commit to compare versions with")
    parser.add_argument("--publish", action="store_true", help="Release step: check, then publish if allowed")
    args = parser.parse_args(argv)

    manifest = load_manifest(args.root)
    problems = check_packages(args.root, manifest)
    if args.base_ref:
        problems.extend(check_against_base(args.root, manifest, args.base_ref))
    for problem in problems:
        print(f"package-release: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"package-release: {len(manifest.get('packages', []))} package(s) pass")
    if args.publish:
        if manifest.get("publish_allowed") is not True:
            blocker = manifest.get("blocked_by", "an open decision")
            print(f"package-release: publishing is closed until {blocker} is decided", file=sys.stderr)
            return 1
        print("package-release: publishing has no upload step yet; add it with the K-65 decision", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
