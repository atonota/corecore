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

CC-14: the target must be an empty trial site. Before any write the drill checks it.
A target that holds notes, files or users beyond Administrator and Guest is refused.
--target names an existing trial site. --preflight-only runs only this check and
writes to no site. The marker note carries a private attachment. After the restore
the drill opens the note and the attachment on the new site and compares the bytes.

CC-202: the drill measures trial-site recovery duration from creating and restoring
the trial site until every integrity check on the restored site passes. It records
start and ready timestamps, compares elapsed seconds with the recovery target and
never reports readiness or target attainment when an integrity check is incomplete.

Usage: python3 deploy/restore_drill.py --site tenant1.localhost --result result.json
       python3 deploy/restore_drill.py --site tenant1.localhost \
           --target restore-drill-x.localhost --recovery-target-seconds 300 \
           --result result.json
       python3 deploy/restore_drill.py --target restore-drill-x.localhost --preflight-only \
           --result preflight.json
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
from datetime import datetime, timedelta, timezone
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
COUNTED_DOCTYPES = ("DocType", "User", "Note", "File")
# Reports written after CC-14 hold the target and attachment checks (format >= 2).
CC14_REPORT_FORMAT = 2
# Reports written after CC-202 also hold the trial-site recovery time measurement.
REPORT_FORMAT = 3
DEFAULT_RECOVERY_TARGET_SECONDS = 300
BACKUP_ATTEMPTS = 3
LOCAL_SITE = re.compile(r"(tenant1|test-[a-z0-9-]+)\.localhost")
TRIAL_SITE = re.compile(r"restore-drill-[a-z0-9-]+\.localhost")
# A new Frappe site holds only these users (frappe/utils/install.py, install_basic_docs).
BUILT_IN_USERS = ["Administrator", "Guest"]
# Records that an empty trial site does not hold. Folders such as Home are not counted.
TARGET_RECORDS = (
    ("Note", None),
    ("File", {"is_folder": 0}),
    ("User", {"name": ["not in", BUILT_IN_USERS]}),
)
SITE_EXISTS = 'if [ -d "sites/$1" ]; then echo present; else echo absent; fi'
FILE_SHA256 = 'exec sha256sum -- "sites/$1$2"'
PRIVATE_FILE_URL = re.compile(r"/private/files/[A-Za-z0-9._-]+")
DRILL_ROOT = "/home/frappe/frappe-bench/sites/restore-drill"
DEV_COMPOSE = Path(__file__).resolve().parents[1] / "dev" / "bin" / "compose"
# CC-15: the member the file is shared with, and the member without read permission.
MEMBER_ROLES = ("reader", "outsider")
PRIVATE_FILE_PREFIX = "/private/files/"
REQUEST_FILE = "platform_core.access.restored_file.request_private_file"

# Frappe 16 restores only into an existing site, so an empty site comes first.
# Existing sites are never replaced. Only a successful creation gives us cleanup ownership.
# The site's database user may log in from any container of the stack, as in dev/bootstrap.py.
CREATE = (
    'set -e; test ! -e "sites/$1"; test ! -L "sites/$1"; exec bench new-site "$1" --db-type mariadb --db-host tenant-db '
    "--mariadb-user-host-login-scope % "
    '--db-root-password "$MARIADB_ROOT_PASSWORD" --admin-password "$ADMIN_PASSWORD"'
)
RESTORE = (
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


def inserted_name(response: str | None, doctype: str) -> str:
    """Never infer ownership from a lookup after a failed insert."""
    doc = json.loads(response or "{}")
    if doc.get("doctype") != doctype or not isinstance(doc.get("name"), str) or not doc["name"]:
        raise DrillError("Missing inserted record identifier")
    return doc["name"]


def remove_record(run: Runner, site: str, doctype: str, name: str | None, filters: dict) -> bool:
    if name is None:
        return True
    for _ in range(2):
        found = find_record(run, site, doctype, filters)
        if found != name:
            return not found
        execute(run, site, "frappe.client.delete", "--args", [doctype, name])
    return not find_record(run, site, doctype, filters)


def find_attachment(run: Runner, site: str, file_name: str, field: str = "name") -> str | None:
    return execute(
        run, site, "frappe.db.get_value", "--args", ["File", {"file_name": file_name}, field],
    )


def file_sha256(run: Runner, site: str, file_url: str | None) -> str | None:
    """Read the stored bytes of a private file and return their SHA-256."""
    if not file_url or not PRIVATE_FILE_URL.fullmatch(file_url):
        return None
    printed = run(["sh", "-c", FILE_SHA256, "sh", site, file_url]).split()
    return printed[0] if printed else None


def remove_attachment(run: Runner, site: str, file_name: str, marker: str) -> bool:
    """Delete the marker's attachment. True only when a lookup shows that none is left."""
    original = find_attachment(run, site, file_name)
    for _ in range(2):
        name = find_attachment(run, site, file_name)
        if not name:
            return True
        if name != original or find_attachment(run, site, file_name, "attached_to_name") != marker:
            return False
        execute(run, site, "frappe.client.delete", "--args", ["File", name])
    return not find_attachment(run, site, file_name)


def check_target(run: Runner, target: str) -> dict:
    """Read the target without writing. A missing site counts as empty: the drill creates it."""
    exists = run(["sh", "-c", SITE_EXISTS, "sh", target]).strip() == "present"
    records = {}
    if exists:
        for doctype, filters in TARGET_RECORDS:
            args = [doctype] if filters is None else [doctype, filters]
            printed = execute(run, target, "frappe.db.count", "--args", args)
            records[doctype] = int(printed) if printed else 0
    return {"site": target, "exists": exists, "records": records,
            "empty": not any(records.values())}


def remove_marker(run: Runner, site: str, title: str, file_name: str, marker: str | None) -> bool:
    """Delete the marker note and its attachment. True only when lookups find neither."""
    # The insert may have committed before the connection failed. The run owns this unique title.
    marker = marker or find_marker(run, site, title)
    if not marker:
        return not find_attachment(run, site, file_name)
    attachment_gone = remove_attachment(run, site, file_name, marker)
    for _ in range(2):
        name = find_marker(run, site, title)
        if not name:
            return attachment_gone
        if name != marker or not attachment_gone:
            return False
        execute(run, site, "frappe.client.delete", "--args", ["Note", name])
    # The last delete may have removed the note, so it is looked up once more.
    return not find_marker(run, site, title) and attachment_gone


def member_email(token: str, role: str) -> str:
    return f"restore-drill-{token}-{role}@example.com"


def add_shared_file(run: Runner, site: str, token: str, file_name: str, content: str, owned: dict) -> str:
    """Add two members and a private file that only the reader may open. Return its address."""
    for role in MEMBER_ROLES:
        response = execute(
            run, site, "frappe.client.insert", "--kwargs",
            {"doc": {"doctype": "User", "email": member_email(token, role),
                     "first_name": f"Restore drill {role}", "send_welcome_email": 0}},
        )
        name = inserted_name(response, "User")
        if name != member_email(token, role):
            raise DrillError("Unexpected member identifier")
        owned["members"].append(name)
    response = execute(
        run, site, "frappe.client.insert", "--kwargs",
        {"doc": {"doctype": "File", "file_name": file_name, "is_private": 1, "content": content}},
    )
    name = owned["file"] = inserted_name(response, "File")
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


def remove_members(run: Runner, site: str, members: list[str]) -> bool:
    failures = []
    for name in members:
        try:
            if not remove_record(run, site, "User", name, {"name": name}):
                failures.append(name)
        except Exception as error:
            failures.append(f"{name}: {error}")
    if failures:
        raise DrillError("Incomplete member cleanup: " + ", ".join(failures))
    return True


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


def validate_target_seconds(target_seconds: int) -> int:
    if isinstance(target_seconds, bool) or not isinstance(target_seconds, int) or target_seconds <= 0:
        raise DrillError("Recovery target must be a positive number of seconds")
    return target_seconds


def format_timestamp(instant: datetime) -> str:
    utc_instant = instant.astimezone(timezone.utc)
    if utc_instant.microsecond == 0:
        return utc_instant.isoformat(timespec="seconds")
    return utc_instant.isoformat()


def duration_seconds(delta: timedelta) -> int | float:
    if delta.microseconds == 0:
        return int(delta.total_seconds())
    return round(delta.total_seconds(), 6)


def parse_utc_timestamp(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def is_number(candidate: object) -> bool:
    return isinstance(candidate, (int, float)) and not isinstance(candidate, bool)


def check_trial_target(target: str) -> None:
    if not isinstance(target, str) or not TRIAL_SITE.fullmatch(target):
        raise DrillError("Only restore-drill-*.localhost trial sites are accepted as --target")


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


def integrity_problems(checks: dict, *, report_format: int = REPORT_FORMAT) -> list[str]:
    """Return integrity verification failures on the restored trial site."""
    problems = []
    if checks.get("marker_restored") is not True:
        problems.append("the marker note is missing in the restored site")
    counts = checks.get("counts", {})
    counted = COUNTED_DOCTYPES if report_format >= CC14_REPORT_FORMAT else COUNTED_DOCTYPES[:3]
    for doctype in counted:
        pair = counts.get(doctype)
        if not pair or len(pair) != 2 or pair[0] != pair[1] or pair[0] <= 0:
            problems.append(f"{doctype} count differs: {pair}")
    if report_format >= CC14_REPORT_FORMAT:
        target = checks.get("target") or {}
        if target.get("empty") is not True:
            problems.append("the target was not an empty trial site")
        attachment = checks.get("attachment") or {}
        source_digest = attachment.get("source_sha256")
        restored_digest = attachment.get("restored_sha256")
        if (
            attachment.get("restored") is not True
            or attachment.get("matches") is not True
            or not isinstance(source_digest, str)
            or not source_digest
            or restored_digest != source_digest
        ):
            problems.append("the attachment differs in the restored site")
    problems.extend(file_access_problems(checks.get("file_access") or {}))
    return problems


def recovery_problems(recovery: object, checks: dict, *, report_format: int = REPORT_FORMAT) -> list[str]:
    """CC-202: verify recovery timestamps, target difference and absence of premature readiness."""
    if not isinstance(recovery, dict):
        return ["recovery time measurement is missing"]
    problems = []
    target_seconds = recovery.get("target_seconds")
    if isinstance(target_seconds, bool) or not isinstance(target_seconds, int) or target_seconds <= 0:
        return [f"invalid recovery target: {target_seconds}"]
    started = parse_utc_timestamp(recovery.get("started_at"))
    if started is None:
        problems.append("recovery start timestamp is missing")
    has_integrity_failures = bool(integrity_problems(checks, report_format=report_format))
    ready = parse_utc_timestamp(recovery.get("ready_at"))
    if has_integrity_failures:
        if (
            ready is not None
            or recovery.get("integrity_verified") is True
            or recovery.get("target_met") is True
        ):
            problems.append("recovery reported premature readiness before integrity checks passed")
        return problems
    if recovery.get("integrity_verified") is not True or ready is None:
        problems.append("recovery ready timestamp is missing")
        return problems
    if started is None:
        return problems
    if ready < started:
        problems.append("recovery ready timestamp precedes recovery start")
        return problems
    elapsed_delta = ready - started
    target_delta = timedelta(seconds=target_seconds)
    expected_elapsed = duration_seconds(elapsed_delta)
    expected_difference = duration_seconds(elapsed_delta - target_delta)
    expected_remaining = duration_seconds(target_delta - elapsed_delta)
    if not is_number(recovery.get("elapsed_seconds")) or recovery.get("elapsed_seconds") != expected_elapsed:
        problems.append(f"recovery elapsed duration does not match timestamps: {recovery.get('elapsed_seconds')}")
    if (
        not is_number(recovery.get("difference_seconds"))
        or recovery.get("difference_seconds") != expected_difference
        or not is_number(recovery.get("remaining_seconds"))
        or recovery.get("remaining_seconds") != expected_remaining
    ):
        problems.append("recovery target difference is missing or inconsistent")
    within_target = elapsed_delta <= target_delta
    if recovery.get("target_met") is not within_target:
        problems.append("recovery target outcome does not match measured duration")
    if not within_target:
        problems.append(f"recovery time {expected_elapsed}s exceeded target {target_seconds}s")
    return problems


class RecoveryTimer:
    """Measure trial-site recovery duration using a constructor-injected clock service."""

    def __init__(
        self,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        *,
        target_seconds: int = DEFAULT_RECOVERY_TARGET_SECONDS,
    ) -> None:
        self._clock = clock
        self._target_seconds = validate_target_seconds(target_seconds)
        self._started: datetime | None = None
        self._ready: datetime | None = None
        self._integrity_verified = False

    def start(self) -> str:
        self._started = self._clock().astimezone(timezone.utc)
        self._ready = None
        self._integrity_verified = False
        return format_timestamp(self._started)

    def mark_ready(self, checks: dict) -> bool:
        """Record readiness only after every restored-site integrity check passes."""
        if self._started is None:
            raise DrillError("Recovery timer cannot finish before it starts")
        if not isinstance(checks, dict) or integrity_problems(checks):
            self._ready = None
            self._integrity_verified = False
            return False
        ready = self._clock().astimezone(timezone.utc)
        if ready < self._started:
            raise DrillError("Ready timestamp cannot precede recovery start")
        self._ready = ready
        self._integrity_verified = True
        return True

    def snapshot(self) -> dict:
        started_at = format_timestamp(self._started) if self._started is not None else None
        if not self._integrity_verified or self._started is None or self._ready is None:
            return {
                "started_at": started_at,
                "ready_at": None,
                "target_seconds": self._target_seconds,
                "elapsed_seconds": None,
                "difference_seconds": None,
                "remaining_seconds": None,
                "integrity_verified": False,
                "target_met": False,
            }
        elapsed_delta = self._ready - self._started
        target_delta = timedelta(seconds=self._target_seconds)
        return {
            "started_at": started_at,
            "ready_at": format_timestamp(self._ready),
            "target_seconds": self._target_seconds,
            "elapsed_seconds": duration_seconds(elapsed_delta),
            "difference_seconds": duration_seconds(elapsed_delta - target_delta),
            "remaining_seconds": duration_seconds(target_delta - elapsed_delta),
            "integrity_verified": True,
            "target_met": elapsed_delta <= target_delta,
        }


class RestoreDrill:
    """Execute the trial-site restore drill with constructor-injected runner and clock services."""

    def __init__(
        self,
        runner: Runner = compose_runner,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        *,
        target_seconds: int = DEFAULT_RECOVERY_TARGET_SECONDS,
    ) -> None:
        self._runner = runner
        self._clock = clock
        self._target_seconds = validate_target_seconds(target_seconds)

    def preflight(self, target: str) -> dict:
        """Check that the target is an empty trial site. No site is written."""
        check_trial_target(target)
        report = {
            "requirement": "G-37",
            "kind": "restore-preflight",
            "format": REPORT_FORMAT,
            "stack": "local",
            "started_at": utc_text(self._clock),
            "target_site": target,
            "checks": {"target": None},
            "written": False,
            "error": None,
        }
        try:
            report["checks"]["target"] = check_target(self._runner, target)
        except Exception as error:
            report["error"] = str(error) or type(error).__name__
        report["finished_at"] = utc_text(self._clock)
        target_check = report["checks"]["target"] or {}
        report["status"] = "pass" if not report["error"] and target_check.get("empty") else "fail"
        return report

    def run(
        self,
        site: str,
        *,
        token: str | None = None,
        target: str | None = None,
    ) -> dict:
        run = self._runner
        now = self._clock
        if not isinstance(site, str) or not LOCAL_SITE.fullmatch(site):
            raise DrillError("Only tenant1.localhost and test-*.localhost sites are accepted")
        if target is not None:
            check_trial_target(target)
        token = token or secrets.token_hex(16)
        if not re.fullmatch("[a-f0-9]{8,32}", token):
            raise DrillError("Invalid drill identifier")
        drill_site = target or f"restore-drill-{token}.localhost"
        folder = f"{DRILL_ROOT}/{token}"
        marker_title = f"restore-drill-{token}"
        attachment_name = f"restore-attachment-{token}.txt"
        attachment_text = f"G-37 restore drill attachment {token}\n"
        file_name = f"restore-drill-{token}.txt"
        file_content = f"G-37 restore drill file {token}\n"
        timer = RecoveryTimer(now, target_seconds=self._target_seconds)
        report = {
            "requirement": "G-37",
            "kind": "restore-drill",
            "format": REPORT_FORMAT,
            "stack": "local",
            "started_at": utc_text(now),
            "source_site": site,
            "drill_site": drill_site,
            "parts": [],
            "checks": {
                "target": None,
                "marker_restored": False,
                "counts": {},
                "attachment": {
                    "file_name": attachment_name,
                    "source_sha256": hashlib.sha256(attachment_text.encode()).hexdigest(),
                    "restored": False,
                    "restored_sha256": None,
                    "matches": False,
                },
                "file_access": {
                    "expected_sha256": hashlib.sha256(file_content.encode()).hexdigest(),
                    "source": {},
                    "restored": {},
                },
            },
            "recovery": timer.snapshot(),
            "cleanup": {key: False for key in CLEANUP_KEYS},
            "error": None,
        }
        backup_taken = False
        restore_started = False
        owned = {"file": None, "members": []}
        marker_written = False
        marker = None
        lock = folder + ".lock"
        owns_lock = False

        def fail(error: Exception) -> None:
            report["error"] = report["error"] or str(error) or type(error).__name__

        try:
            # The target is read first. A full target stops the drill before any write.
            report["checks"]["target"] = check_target(run, drill_site)
            if not report["checks"]["target"]["empty"]:
                raise DrillError(f"The target {drill_site} is not empty: "
                                 f"{report['checks']['target']['records']}")
            if report["checks"]["target"]["exists"]:
                raise DrillError("The restore target already exists. Use a new trial name")
            run(["sh", "-c", 'set -e; mkdir -p -- "$1"; mkdir -- "$2"', "sh", DRILL_ROOT, lock])
            owns_lock = True
            run(["sh", "-c", 'mkdir -- "$1"', "sh", folder])
            backup_taken = True
            if find_marker(run, site, marker_title) or find_attachment(run, site, attachment_name):
                raise DrillError("A drill marker already exists")
            if find_record(run, site, "File", {"file_name": file_name}) or any(
                find_record(run, site, "User", {"name": member_email(token, role)}) for role in MEMBER_ROLES
            ):
                raise DrillError("A drill member or shared file already exists")
            marker_written = True
            # bench may print more lines after the answer, so the name is looked up by the title.
            execute(
                run, site, "frappe.client.insert", "--kwargs",
                {"doc": {"doctype": "Note", "title": marker_title, "content": "G-37 restore drill marker"}},
            )
            marker = find_marker(run, site, marker_title)
            if not marker:
                raise DrillError("The marker note was not created")
            execute(
                run, site, "frappe.client.insert", "--kwargs",
                {"doc": {"doctype": "File", "file_name": attachment_name, "is_private": 1,
                         "attached_to_doctype": "Note", "attached_to_name": marker,
                         "content": attachment_text}},
            )
            source_url = find_attachment(run, site, attachment_name, "file_url")
            if file_sha256(run, site, source_url) != report["checks"]["attachment"]["source_sha256"]:
                raise DrillError("The marker attachment was not stored on the source site")
            file_url = add_shared_file(run, site, token, file_name, file_content, owned)
            report["checks"]["file_access"]["source"] = request_file(run, site, file_url, token)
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
            timer.start()
            run(["sh", "-c", CREATE, "sh", drill_site])
            restore_started = True
            run(["sh", "-c", RESTORE, "sh", drill_site, *(f"{folder}/{files[part]}" for part in PARTS)])
            report["checks"]["counts"] = {
                doctype: [source_counts[doctype], count(run, drill_site, doctype)]
                for doctype in COUNTED_DOCTYPES
            }
            report["checks"]["marker_restored"] = (
                execute(run, drill_site, "frappe.db.exists", "--args", ["Note", marker]) == marker
            )
            # The attachment is opened on the new site through its record, then its bytes are read.
            attachment = report["checks"]["attachment"]
            restored_to = execute(
                run, drill_site, "frappe.db.get_value", "--args",
                ["File", {"file_name": attachment_name, "attached_to_name": marker}, "attached_to_name"],
            )
            attachment["restored"] = restored_to == marker
            attachment["restored_sha256"] = file_sha256(
                run, drill_site, find_attachment(run, drill_site, attachment_name, "file_url"),
            )
            attachment["matches"] = attachment["restored_sha256"] == attachment["source_sha256"]
            report["checks"]["file_access"]["restored"] = request_file(run, drill_site, file_url, token)
            timer.mark_ready(report["checks"])
        except Exception as error:
            # An unexpected error must not skip the cleanup or the result file.
            fail(error)
        report["recovery"] = timer.snapshot()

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
            ("marker_removed", lambda: remove_marker(
                run, site, marker_title, attachment_name, marker) if marker_written else True),
            ("file_removed", lambda: remove_record(run, site, "File", owned["file"], {"file_name": file_name})),
            ("members_removed", lambda: remove_members(run, site, owned["members"])),
        ):
            try:
                report["cleanup"][key] = step()
            except Exception as error:
                fail(error)
        if owns_lock:
            try:
                run(["rmdir", "--", lock])
            except Exception as error:
                fail(error)
        report["finished_at"] = utc_text(now)
        report["status"] = "fail" if evaluate(report) else "pass"
        return report


def run_preflight(
    target: str,
    run: Runner,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> dict:
    """Check that the target is an empty trial site. No site is written."""
    return RestoreDrill(runner=run, clock=now).preflight(target)


def run_drill(
    site: str,
    run: Runner,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    token: str | None = None,
    target: str | None = None,
    target_seconds: int = DEFAULT_RECOVERY_TARGET_SECONDS,
) -> dict:
    return RestoreDrill(runner=run, clock=now, target_seconds=target_seconds).run(
        site, token=token, target=target
    )


def evaluate(report: dict) -> list[str]:
    """Return the reasons the drill failed. An empty list means it passed."""
    problems = []
    if report.get("error"):
        problems.append(f"error: {report['error']}")
    if report.get("parts") != list(PARTS):
        problems.append("backup parts are incomplete")
    checks = report.get("checks", {})
    report_format = report.get("format", 1)
    problems.extend(integrity_problems(checks, report_format=report_format))
    if report_format >= REPORT_FORMAT or "recovery" in report:
        problems.extend(recovery_problems(report.get("recovery"), checks, report_format=report_format))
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
    parser.add_argument("--target", help="a new restore-drill-*.localhost name, or an existing site for preflight only")
    parser.add_argument("--preflight-only", action="store_true",
                        help="only check that --target is empty; write to no site")
    parser.add_argument(
        "--recovery-target-seconds",
        type=int,
        default=DEFAULT_RECOVERY_TARGET_SECONDS,
        help="maximum allowed trial-site recovery duration in seconds",
    )
    args = parser.parse_args(argv)
    if args.preflight_only and not args.target:
        print("restore drill refused: --preflight-only needs --target", file=sys.stderr)
        return 2
    # The result is written after the whole drill, so a missing folder is refused first.
    if not args.result.parent.is_dir():
        print(f"restore drill refused: the folder of --result does not exist: {args.result.parent}",
              file=sys.stderr)
        return 2
    try:
        drill_service = RestoreDrill(
            runner=runner, clock=now, target_seconds=args.recovery_target_seconds
        )
        if args.preflight_only:
            report = drill_service.preflight(args.target)
        else:
            report = drill_service.run(args.site, token=token, target=args.target)
    except DrillError as error:
        print(f"restore drill refused: {error}", file=sys.stderr)
        return 2
    args.result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.preflight_only:
        print(f"restore preflight {report['status']}: {report['target_site']} "
              f"{report['checks']['target'] or report['error']}")
        return 0 if report["status"] == "pass" else 1
    print(f"restore drill {report['status']}: {report['source_site']} -> {report['drill_site']}")
    for problem in evaluate(report):
        print(f"  {problem}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
