#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Decision 0021, P10 (AJA-4514): say whether a change touches a Keycloak or Keycloakify version line.

Usage: theme_version_change.py <base-commit> [--root <repository>]

The script reads the watched version lines at the base commit and in the working tree. It prints one
word on standard output:

- "full": a version line changed, or the base commit cannot be read. The CI theme job then runs every
  theme test.
- "standard": no version line changed. The CI theme job runs its usual subset.

The reason goes to standard error. The script needs only the standard library and Git.
Keycloak 27 is not supported by Keycloakify yet (Keycloakify issue 1059). This check is the guard for
that upgrade and for every smaller one.
"""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

KEYCLOAK_DOCKERFILE = "identity/keycloak/Dockerfile"
TEST_DOCKERFILE = "identity/keycloak/themes/identity/test/Dockerfile"
PACKAGE = "identity/keycloak/keycloakify/package.json"
LOCK = "identity/keycloak/keycloakify/package-lock.json"

MISSING = "<missing>"


def _search(pattern, text):
    match = re.search(pattern, text or "")
    return match.group(1) if match else MISSING


def _json_value(text, *keys):
    try:
        value = json.loads(text)
        for key in keys:
            value = value[key]
    except (TypeError, ValueError, KeyError):
        return MISSING
    return value if isinstance(value, str) else MISSING


def read_versions(read):
    """Return the watched versions. `read(path)` returns the file text, or None if the file is absent."""
    return {
        # The production image: the single Keycloak version of decision note 0023.
        "keycloak": _search(r"(?m)^ARG KEYCLOAK_VERSION=(\S+)$", read(KEYCLOAK_DOCKERFILE)),
        # The theme test image pins its own Keycloak tag and digest.
        "theme-test-image": _search(r"(?m)^FROM quay\.io/keycloak/keycloak:(\S+)", read(TEST_DOCKERFILE)),
        "keycloakify": _json_value(read(PACKAGE), "dependencies", "keycloakify"),
        "keycloakify-lock": _json_value(read(LOCK), "packages", "node_modules/keycloakify", "version"),
    }


def _git_reader(root, commit):
    def read(path):
        result = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"],
                                capture_output=True, text=True, check=False)
        return result.stdout if result.returncode == 0 else None
    return read


def _tree_reader(root):
    def read(path):
        try:
            return (root / path).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
    return read


def _commit_exists(root, commit):
    if not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit) or set(commit) == {"0"}:
        return False
    result = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"],
                            capture_output=True, check=False)
    return result.returncode == 0


def scope(root, base):
    """Return ("full" | "standard", reasons)."""
    if not _commit_exists(root, base):
        return "full", [f"base commit {base!r} cannot be read"]
    before = read_versions(_git_reader(root, base))
    after = read_versions(_tree_reader(root))
    reasons = [f"{name}: {before[name]} -> {after[name]}" for name in before if before[name] != after[name]]
    reasons += [f"{name}: version line not found" for name in after if after[name] == MISSING]
    return ("full" if reasons else "standard"), reasons


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base")
    parser.add_argument("--root", default=Path(__file__).resolve().parents[3], type=Path)
    args = parser.parse_args(argv)
    result, reasons = scope(args.root, args.base.strip())
    for reason in reasons or ["no Keycloak or Keycloakify version line changed"]:
        print(reason, file=sys.stderr)
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
