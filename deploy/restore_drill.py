"""G-37 restore drill on the local development stack.

The drill writes a marker note to a local site, backs the site up with its files,
restores the backup into a new temporary site and compares the two sites. It then
drops the temporary site, removes the backup and deletes the marker.

Run it while nobody else writes to the source site. The record counts are read before
and after the backup. If they differ, the backup is taken again, at most three times.

CC-15: the drill also checks that a restored private file keeps its permission. It adds two
members and a private file to the source site and shares the file with one member only. Each
member then requests the file by its direct address (/private/files/...), on the source site
and on the restored site. The permitted member must get the same bytes as the source file.
The other member must be refused. The request runs platform_core.access.restored_file, which
takes the same permission gate as that address. The backup format is not changed.

Frappe keeps one "Deleted Document" row for each record the drill deletes on the source site
(frappe/model/delete_doc.py, add_to_deleted_document, Frappe 16.56.0). The drill does
not remove those rows. Frappe may also create a Contact for each member from its job queue
(frappe/core/doctype/user/user.py, User.on_update); deleting the member only unlinks it.

It runs each step in a one-off tenant-web container of this checkout's stack
(dev/bin/compose, so PANE_PORT must be set). Database passwords are read inside
the container from its environment; they never appear in this process's arguments.
Only local development sites are accepted. It never touches a server.

Usage: python3 deploy/restore_drill.py --site tenant1.localhost --result result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

# G-37 service level, written in docs/contracts/backup-sla.md.
REPORT_INTERVAL_MONTHS = 1
FULL_RESTORE_INTERVAL_MONTHS = 3
PARTS = ("database", "public", "private")
# Frappe 16 writes this mark before the extension of an encrypted backup file
# (frappe/utils/backups.py, set_backup_file_name).
ENCRYPTED_MARK = "-enc"
# The private name also ends with the public ending, so the private part is checked first.
PART_NAME_ENDINGS = (
    ("database", "-database", ".sql.gz"),
    ("private", "-private-files", ".tar"),
    ("public", "-files", ".tar"),
)
COUNTED_DOCTYPES = ("DocType", "User", "Note")
BACKUP_ATTEMPTS = 3
LOCAL_SITE = re.compile(r"(tenant1|test-[a-z0-9-]+)\.localhost")
DRILL_ROOT = "/home/frappe/frappe-bench/sites/restore-drill"
DEV_COMPOSE = Path(__file__).resolve().parents[1] / "dev" / "bin" / "compose"
# CC-15: the member the file is shared with, and the member without read permission.
MEMBER_ROLES = ("reader", "outsider")
PRIVATE_FILE_PREFIX = "/private/files/"
REQUEST_FILE = "platform_core.access.restored_file.request_private_file"

# Frappe 16 restores only into an existing site, so an empty site comes first.
# The site's database user may log in from any container of the stack, as in dev/bootstrap.py.
RESTORE = (
    'set -e; bench new-site "$1" --db-type mariadb --db-host tenant-db '
    "--mariadb-user-host-login-scope % "
    '--db-root-password "$MARIADB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD"; '
    'exec bench --site "$1" --force restore "$2" --with-public-files "$3" '
    '--with-private-files "$4" --db-root-password "$MARIADB_ROOT_PASSWORD" '
    '--admin-password "$ADMIN_PASSWORD"'
)
# A restore that failed before creating the site leaves nothing to drop.
DROP = (
    'if [ ! -d "sites/$1" ]; then exit 0; fi; '
    'exec bench drop-site "$1" --force --no-backup --db-root-password "$MARIADB_ROOT_PASSWORD"'
)
# The image entrypoint prints a line before it starts the command ("Linking fresh assets
# to volume..."). The command's own output begins after this start line.
OUTPUT_START = "restore-drill-output-starts"
START_THEN_RUN = 'printf "%s\\n" "$0"; exec "$@"'

Runner = Callable[[list[str]], str]
CLEANUP_KEYS = ("drill_site_dropped", "backup_removed", "marker_removed", "file_removed", "members_removed")


class DrillError(Exception):
    """A step failed. The message holds no password."""


def compose_runner(argv: list[str]) -> str:
    """Run one command in a one-off tenant-web container and return its output."""
    command = [
        str(DEV_COMPOSE), "run", "--rm", "--no-deps", "-T", "tenant-web",
        "sh", "-c", START_THEN_RUN, OUTPUT_START, *argv,
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise DrillError(f"{' '.join(argv[:4])} could not start: {error}") from None
    if completed.returncode != 0:
        tail = "\n".join(completed.stderr.strip().splitlines()[-5:])
        raise DrillError(f"{' '.join(argv[:4])} exited with {completed.returncode}: {tail}")
    _, started, output = completed.stdout.partition(OUTPUT_START + "\n")
    if not started:
        raise DrillError(f"{' '.join(argv[:4])} printed no start line")
    return output


def last_value(output: str) -> str | None:
    """bench execute prints a truthy result on its last line and nothing otherwise."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else None


def execute(run: Runner, site: str, method: str, flag: str, argument) -> str | None:
    return last_value(run(["bench", "--site", site, "execute", method, flag, json.dumps(argument)]))


def count(run: Runner, site: str, doctype: str) -> int:
    printed = execute(run, site, "frappe.db.count", "--args", [doctype])
    return int(printed) if printed else 0


def find_record(run: Runner, site: str, doctype: str, filters: dict) -> str | None:
    """Return the name of the record that matches. The filters hold the drill's random token."""
    return execute(run, site, "frappe.db.get_value", "--args", [doctype, filters, "name"])


def find_marker(run: Runner, site: str, title: str) -> str | None:
    """Return the name of the note with this title."""
    return find_record(run, site, "Note", {"title": title})


def remove_record(run: Runner, site: str, doctype: str, filters: dict) -> bool:
    """Delete the record. True only when a lookup shows that none is left."""
    for _ in range(2):
        name = find_record(run, site, doctype, filters)
        if not name:
            return True
        execute(run, site, "frappe.client.delete", "--args", [doctype, name])
    # The last delete may have removed the record, so it is looked up once more.
    return not find_record(run, site, doctype, filters)


def remove_marker(run: Runner, site: str, title: str) -> bool:
    return remove_record(run, site, "Note", {"title": title})


def member_email(token: str, role: str) -> str:
    return f"restore-drill-{token}-{role}@example.com"


def add_shared_file(run: Runner, site: str, token: str, file_name: str, content: str) -> str:
    """Add two members and a private file that only the reader may open. Return its address."""
    for role in MEMBER_ROLES:
        execute(
            run, site, "frappe.client.insert", "--kwargs",
            {"doc": {"doctype": "User", "email": member_email(token, role),
                     "first_name": f"Restore drill {role}", "send_welcome_email": 0}},
        )
    execute(
        run, site, "frappe.client.insert", "--kwargs",
        {"doc": {"doctype": "File", "file_name": file_name, "is_private": 1, "content": content}},
    )
    name = find_record(run, site, "File", {"file_name": file_name})
    file_url = name and execute(run, site, "frappe.db.get_value", "--args", ["File", name, "file_url"])
    if not file_url or not file_url.startswith(PRIVATE_FILE_PREFIX):
        raise DrillError("The private drill file was not created")
    execute(
        run, site, "frappe.share.add_docshare", "--kwargs",
        {"doctype": "File", "name": name, "user": member_email(token, "reader"), "read": 1},
    )
    return file_url


def request_file(run: Runner, site: str, file_url: str, token: str) -> dict[str, dict]:
    """Request the file by its direct address as each member and return the answers."""
    answers = {}
    for role in MEMBER_ROLES:
        printed = execute(run, site, REQUEST_FILE, "--kwargs",
                          {"file_url": file_url, "user": member_email(token, role)})
        try:
            answer = json.loads(printed) if printed else None
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise DrillError(f"The file request of the {role} on {site} gave no answer")
        answers[role] = answer
    return answers


def remove_members(run: Runner, site: str, token: str) -> bool:
    # Each member is removed even when the other one cannot be.
    removed = [remove_record(run, site, "User", {"name": member_email(token, role)})
               for role in MEMBER_ROLES]
    return all(removed)


def backup_idle_source(run: Runner, site: str, folder: str) -> dict[str, int]:
    """Back the site up and return its record counts at the time of the backup.

    The counts are read before and after the backup. If they differ, a record changed
    in between, so that backup is removed and taken again.
    """
    for _ in range(BACKUP_ATTEMPTS):
        before = {doctype: count(run, site, doctype) for doctype in COUNTED_DOCTYPES}
        run(["bench", "--site", site, "backup", "--with-files", "--backup-path", folder])
        if before == {doctype: count(run, site, doctype) for doctype in COUNTED_DOCTYPES}:
            return before
        run(["rm", "-rf", "--", folder])
    raise DrillError(
        f"The source site changed during each of {BACKUP_ATTEMPTS} backups; "
        "run the drill while the site is idle"
    )


def has_encryption_mark(name: str, stem: str, extension: str) -> bool:
    return name.endswith(stem + ENCRYPTED_MARK + extension)


def classify(names: list[str]) -> dict[str, str]:
    """Map each backup part to its file name. The name may carry the encryption mark.

    A marked name is kept. A plain name of the same part cannot take its place,
    whatever the order of the names is.
    """
    found: dict[str, str] = {}
    for name in names:
        for part, stem, extension in PART_NAME_ENDINGS:
            if has_encryption_mark(name, stem, extension):
                found[part] = name
                break
            if name.endswith(stem + extension):
                if not has_encryption_mark(found.get(part, ""), stem, extension):
                    found[part] = name
                break
    return found


def encrypted_parts(files: dict[str, str]) -> list[str]:
    """Return the backup parts whose file name carries the encryption mark."""
    return [
        part
        for part, stem, extension in PART_NAME_ENDINGS
        if has_encryption_mark(files.get(part, ""), stem, extension)
    ]


def utc_text(now: Callable[[], datetime]) -> str:
    return now().astimezone(timezone.utc).isoformat(timespec="seconds")


def run_drill(
    site: str,
    run: Runner,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    token: str | None = None,
) -> dict:
    if not isinstance(site, str) or not LOCAL_SITE.fullmatch(site):
        raise DrillError("Only tenant1.localhost and test-*.localhost sites are accepted")
    token = token or secrets.token_hex(4)
    drill_site = f"restore-drill-{token}.localhost"
    folder = f"{DRILL_ROOT}/{token}"
    marker_title = f"restore-drill-{token}"
    file_name = f"restore-drill-{token}.txt"
    file_content = f"G-37 restore drill file {token}\n"
    report = {
        "requirement": "G-37",
        "kind": "restore-drill",
        "stack": "local",
        "started_at": utc_text(now),
        "source_site": site,
        "drill_site": drill_site,
        "parts": [],
        "checks": {
            "marker_restored": False,
            "counts": {},
            "file_access": {
                "expected_sha256": hashlib.sha256(file_content.encode()).hexdigest(),
                "source": {},
                "restored": {},
            },
        },
        "cleanup": {key: False for key in CLEANUP_KEYS},
        "error": None,
    }
    backup_taken = False
    restore_started = False

    def fail(error: Exception) -> None:
        report["error"] = report["error"] or str(error) or type(error).__name__

    try:
        # bench may print more lines after the answer, so the name is looked up by the title.
        execute(
            run, site, "frappe.client.insert", "--kwargs",
            {"doc": {"doctype": "Note", "title": marker_title, "content": "G-37 restore drill marker"}},
        )
        marker = find_marker(run, site, marker_title)
        if not marker:
            raise DrillError("The marker note was not created")
        file_url = add_shared_file(run, site, token, file_name, file_content)
        report["checks"]["file_access"]["source"] = request_file(run, site, file_url, token)
        backup_taken = True
        source_counts = backup_idle_source(run, site, folder)
        files = classify(run(["sh", "-c", 'ls -1 "$1"', "sh", folder]).split())
        report["parts"] = [part for part in PARTS if part in files]
        # The mark is checked first. A missing part must not hide it.
        # Only the file name is read here, so the text says "marked", not "encrypted".
        encrypted = encrypted_parts(files)
        if encrypted:
            # The restore command of this drill passes no key, so it cannot read these files.
            raise DrillError(
                f"These backup parts are marked as encrypted: {', '.join(encrypted)}. "
                "This drill restores only parts without that mark"
            )
        missing = [part for part in PARTS if part not in files]
        if missing:
            raise DrillError(f"The backup has no {', '.join(missing)} part")
        restore_started = True
        run(["sh", "-c", RESTORE, "sh", drill_site, *(f"{folder}/{files[part]}" for part in PARTS)])
        report["checks"]["counts"] = {
            doctype: [source_counts[doctype], count(run, drill_site, doctype)]
            for doctype in COUNTED_DOCTYPES
        }
        report["checks"]["marker_restored"] = (
            execute(run, drill_site, "frappe.db.exists", "--args", ["Note", marker]) == marker
        )
        report["checks"]["file_access"]["restored"] = request_file(run, drill_site, file_url, token)
    except Exception as error:
        # An unexpected error must not skip the cleanup or the result file.
        fail(error)

    def drop_drill_site() -> bool:
        if restore_started:
            run(["sh", "-c", DROP, "sh", drill_site])
        return True

    def delete_backup_folder() -> bool:
        if backup_taken:
            run(["rm", "-rf", "--", folder])
        return True

    # Each cleanup step runs even when an earlier one fails in any way.
    # The marker, file and members are searched even when their insert failed:
    # they may still have been saved. The file goes first, so its sharing goes with it.
    for key, step in (
        ("drill_site_dropped", drop_drill_site),
        ("backup_removed", delete_backup_folder),
        ("marker_removed", lambda: remove_marker(run, site, marker_title)),
        ("file_removed", lambda: remove_record(run, site, "File", {"file_name": file_name})),
        ("members_removed", lambda: remove_members(run, site, token)),
    ):
        try:
            report["cleanup"][key] = step()
        except Exception as error:
            fail(error)
    report["finished_at"] = utc_text(now)
    report["status"] = "fail" if evaluate(report) else "pass"
    return report


def file_access_problems(access: dict) -> list[str]:
    """CC-15: the reader gets the source bytes and the outsider is refused, on both sites."""
    problems = []
    expected = access.get("expected_sha256")
    for side in ("source", "restored"):
        answers = access.get(side) or {}
        reader = answers.get("reader")
        if not expected or reader != {"allowed": True, "sha256": expected}:
            problems.append(f"the permitted member does not get the source file on the {side} site: {reader}")
        outsider = answers.get("outsider")
        if outsider != {"allowed": False}:
            problems.append(f"the member without read permission is not refused on the {side} site: {outsider}")
    return problems


def evaluate(report: dict) -> list[str]:
    """Return the reasons the drill failed. An empty list means it passed."""
    problems = []
    if report.get("error"):
        problems.append(f"error: {report['error']}")
    if report.get("parts") != list(PARTS):
        problems.append("backup parts are incomplete")
    checks = report.get("checks", {})
    if checks.get("marker_restored") is not True:
        problems.append("the marker note is missing in the restored site")
    counts = checks.get("counts", {})
    for doctype in COUNTED_DOCTYPES:
        pair = counts.get(doctype)
        if not pair or len(pair) != 2 or pair[0] != pair[1] or pair[0] <= 0:
            problems.append(f"{doctype} count differs: {pair}")
    problems.extend(file_access_problems(checks.get("file_access") or {}))
    cleanup = report.get("cleanup", {})
    if not cleanup or not all(cleanup.get(key) is True for key in CLEANUP_KEYS):
        problems.append("cleanup is incomplete")
    return problems


def main(
    argv: list[str] | None = None,
    *,
    runner: Runner = compose_runner,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    token: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="G-37 restore drill on the local stack")
    parser.add_argument("--site", default="tenant1.localhost")
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args(argv)
    # The result is written after the whole drill, so a missing folder is refused first.
    if not args.result.parent.is_dir():
        print(f"restore drill refused: the folder of --result does not exist: {args.result.parent}",
              file=sys.stderr)
        return 2
    try:
        report = run_drill(args.site, runner, now=now, token=token)
    except DrillError as error:
        print(f"restore drill refused: {error}", file=sys.stderr)
        return 2
    args.result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"restore drill {report['status']}: {report['source_site']} -> {report['drill_site']}")
    for problem in evaluate(report):
        print(f"  {problem}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
