#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check the source and distribution inventory of the separate AGPL apps (SU-13).

source_inventory.json keeps one row per app in REQUIRED_APPS. A row names the license, the
source address, the commit, whether our copy changes the source, and the license review that
must pass before customers see the app. The commit must be the commit that release.env pins and
that each image builds. "parity.py build" refuses to build while this check finds a problem.

Usage: python3 -I deploy/parity/source_inventory.py [--root <repository>]
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = "deploy/parity/source_inventory.json"
RELEASE_PINS = "deploy/parity/release.env"
REQUIRED_APPS = ("suite",)
LICENSES = {"suite": "AGPL-3.0"}
REVIEW_STATES = ("pending", "approved")
COMMIT = re.compile(r"[0-9a-f]{40}")


def rows(root):
    inventory = json.loads((root / INVENTORY).read_text(encoding="utf-8"))
    return {row.get("app"): row for row in inventory.get("apps", []) if isinstance(row, dict)}


def release_pins(root):
    pins = {}
    for line in (root / RELEASE_PINS).read_text(encoding="utf-8").splitlines():
        key, separator, pinned = line.partition("=")
        if separator and not line.startswith("#"):
            pins[key.strip()] = pinned.strip()
    return pins


def row_problems(root, app, row, pins):
    found = []
    if row.get("license") != LICENSES[app]:
        found.append(f"license must be {LICENSES[app]}")
    source = row.get("source")
    if not isinstance(source, str) or not source.startswith(f"https://github.com/frappe/{app}"):
        found.append("source must be the upstream https address")
    commit = row.get("commit")
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        found.append("commit must be a full Git commit")
    elif pins.get(row.get("release_pin")) != commit:
        found.append(f"commit is not the {row.get('release_pin')} pin of release.env")
    else:
        for image in row.get("images") or [None]:
            text = (root / image).read_text(encoding="utf-8") if image and (root / image).is_file() else ""
            if f"ARG {row.get('image_arg')}={commit}\n" not in text or f"{source}.git" not in text:
                found.append(f"image {image} does not build this commit from this source")
    if not isinstance(row.get("modified"), bool):
        found.append("modified must be true or false")
    elif row["modified"] and not row.get("changes_source"):
        found.append("a modified app must name changes_source, the public source of the changes")
    review = row.get("license_review")
    if not isinstance(review, dict) or review.get("status") not in REVIEW_STATES:
        found.append("license_review.status must be pending or approved")
    elif not (root / str(review.get("record", ""))).is_file():
        found.append("license_review.record must be a file of the repository")
    elif review["status"] == "approved" and not (review.get("reviewer_role") and review.get("date")):
        found.append("an approved license_review names reviewer_role and date")
    if not isinstance(row.get("customer_exposure"), bool):
        found.append("customer_exposure must be true or false")
    elif row["customer_exposure"] and (not isinstance(review, dict) or review.get("status") != "approved"):
        found.append("customer_exposure needs an approved license_review")
    return [f"{INVENTORY}: {app}: {problem}" for problem in found]


def problems(root=ROOT):
    root = Path(root)
    try:
        inventory, pins = rows(root), release_pins(root)
    except (OSError, ValueError, AttributeError) as error:
        return [f"{INVENTORY}: cannot read ({error})"]
    found = []
    for app in REQUIRED_APPS:
        if app not in inventory:
            found.append(f"{INVENTORY}: {app}: row is missing")
        else:
            found.extend(row_problems(root, app, inventory[app], pins))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    found = problems(parser.parse_args(argv).root)
    for problem in found:
        print(problem, file=sys.stderr)
    if not found:
        print(f"{INVENTORY}: {', '.join(REQUIRED_APPS)} recorded")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
