# SPDX-License-Identifier: MIT
"""SU-12: rollback drill for a Suite upgrade on a separate trial copy.

`record` reads the fingerprint of the eight Suite products (platform_core.setup.suite_rollback)
on the su-12 trial site before the upgrade. Take the site backup at the same time.
`verify` returns to the previous image (FS_STACK_IMAGE_TAG) and restores that backup into a new,
separate su-12-* copy. It then reads the fingerprint of the copy and compares object counts,
links and permissions per product. The copy is dropped at the end; the trial site is never
written. Steps run in one-off tenant-web containers (deploy/restore_drill.py compose_runner).

Usage: python3 deploy/suite_rollback_drill.py record --site su-12.localhost --out before.json
       python3 deploy/suite_rollback_drill.py verify --before before.json --previous-image <tag> \
           --copy su-12-rollback.localhost --backup <database> <public> <private> --result result.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from restore_drill import CREATE, DROP, RESTORE, DrillError, Runner, compose_runner, execute  # noqa: E402

SNAPSHOT = "platform_core.setup.suite_rollback.product_snapshot"
PRODUCTS = ("Drive", "Writer", "Sheets", "Slides", "Draw", "Meet", "Mail", "Calendar")
PARTS = ("objects", "links", "permissions")
TRIAL_SITE = re.compile(r"su-12\.localhost")
COPY_SITE = re.compile(r"su-12-[a-z0-9-]+\.localhost")
IMAGE_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
IMAGE_VARIABLE = "FS_STACK_IMAGE_TAG"


def snapshot(run: Runner, site: str) -> dict:
    printed = execute(run, site, SNAPSHOT, "--kwargs", {})
    if not printed:
        raise DrillError(f"{site} printed no Suite fingerprint")
    return json.loads(printed)


def compare(before: dict, after: dict) -> list[str]:
    problems = []
    for product in PRODUCTS:
        old, new = before.get(product) or {}, after.get(product) or {}
        if not old.get("objects"):
            problems.append(f"{product}: no Suite DocType before the upgrade")
            continue
        problems += [f"{product}: {part} differ" for part in PARTS if old.get(part) != new.get(part)]
    return problems


def record(run: Runner, site: str) -> dict:
    if not TRIAL_SITE.fullmatch(site):
        raise DrillError("record reads only the isolated su-12.localhost trial site")
    return snapshot(run, site)


def verify(run: Runner, before: dict, backup: tuple[str, str, str], copy: str, previous_image: str) -> dict:
    if not COPY_SITE.fullmatch(copy):
        raise DrillError("the copy must be a new su-12-*.localhost trial site")
    if not IMAGE_TAG.fullmatch(previous_image):
        raise DrillError("the previous image tag is not valid")
    saved = os.environ.get(IMAGE_VARIABLE)
    os.environ[IMAGE_VARIABLE] = previous_image
    created = False
    try:
        run(["sh", "-c", CREATE, "sh", copy])
        created = True
        run(["sh", "-c", RESTORE, "sh", copy, *backup])
        after = snapshot(run, copy)
    finally:
        try:
            if created:
                run(["sh", "-c", DROP, "sh", copy])
        finally:
            if saved is None:
                os.environ.pop(IMAGE_VARIABLE, None)
            else:
                os.environ[IMAGE_VARIABLE] = saved
    problems = compare(before, after)
    return {"copy": copy, "previous_image": previous_image, "problems": problems, "ok": not problems,
            "after": after}


def main(argv: list[str] | None = None, run: Runner = compose_runner) -> int:
    parser = argparse.ArgumentParser(description="SU-12 Suite upgrade rollback drill")
    steps = parser.add_subparsers(dest="step", required=True)
    record_step = steps.add_parser("record")
    record_step.add_argument("--site", required=True)
    record_step.add_argument("--out", type=Path, required=True)
    verify_step = steps.add_parser("verify")
    verify_step.add_argument("--before", type=Path, required=True)
    verify_step.add_argument("--previous-image", required=True)
    verify_step.add_argument("--copy", required=True)
    verify_step.add_argument("--backup", nargs=3, required=True)
    verify_step.add_argument("--result", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.step == "record":
            args.out.write_text(json.dumps(record(run, args.site), indent=2) + "\n")
            return 0
        before = json.loads(args.before.read_text())
        drill_report = verify(run, before, tuple(args.backup), args.copy, args.previous_image)
    except DrillError as error:
        print(f"suite rollback drill: {error}", file=sys.stderr)
        return 2
    args.result.write_text(json.dumps(drill_report, indent=2) + "\n")
    return 0 if drill_report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
