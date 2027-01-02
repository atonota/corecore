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

CC-P177: the drill opens an encrypted backup with the backup key of the site. The keys come
from a keyring file in a trial folder outside this checkout (--keyring). The file lists each
key version and names the current one:

    {"current": "k2", "keys": {"k1": "<old key>", "k2": "<current key>"}}

The drill opens each encrypted part with the current version before it trusts the backup.
It then writes the version, never the key, into the backup record (backup-record.json) beside
the parts. A later restore reads the version from the record, so a backup taken before a key
change still opens with its old key. Each part is opened with GnuPG inside the container.
The key goes to GnuPG on its standard input. It never appears in an argument, the report or
an error. A wrong key stops the drill with a clear error before any trial site is created.
--keep-backup keeps the backup and its record. --from-backup restores such a kept backup later
into a new trial site and runs the same checks.

Usage: python3 deploy/restore_drill.py --site tenant1.localhost --result result.json
       python3 deploy/restore_drill.py --site tenant1.localhost \
           --target restore-drill-x.localhost --recovery-target-seconds 300 \
           --result result.json
       python3 deploy/restore_drill.py --target restore-drill-x.localhost --preflight-only \
           --result preflight.json
       python3 deploy/restore_drill.py --site test-cc-p177.localhost \
           --keyring /path/to/trial/keyring.json --keep-backup --result result.json
       python3 deploy/restore_drill.py --keyring /path/to/trial/keyring.json \
           --from-backup /home/frappe/frappe-bench/sites/restore-drill/<id> --result result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import os
import secrets
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

# The report checks and the backup parts live beside this file (CC-P521).
sys.path.insert(0, str(Path(__file__).resolve().parent))
from restore_drill_checks import (  # noqa: E402
    PARTS,
    COUNTED_DOCTYPES,
    CC14_REPORT_FORMAT,
    CC202_REPORT_FORMAT,
    REPORT_FORMAT,
    DEFAULT_RECOVERY_TARGET_SECONDS,
    KEY_VERSION,
    CLEANUP_KEYS,
    DrillError,
    encryption_problems,
    utc_text,
    validate_target_seconds,
    format_timestamp,
    duration_seconds,
    parse_utc_timestamp,
    is_number,
    file_access_problems,
    integrity_problems,
    recovery_problems,
    RecoveryTimer,
    evaluate,
)
from restore_drill_backup import (  # noqa: E402
    ENCRYPTED_MARK,
    PART_NAME_ENDINGS,
    PRIVATE_FILE_URL,
    OPEN_PART,
    OPENED_EVENTS,
    READ_FILE,
    BACKUP_RECORD,
    BACKUP_RECORD_FORMAT,
    REPOSITORY,
    Runner,
    Keyring,
    has_encryption_mark,
    classify,
    encrypted_parts,
    plain_name,
    open_parts,
    backup_record,
    read_backup_record,
)

# G-37 service level, written in docs/contracts/backup-sla.md.
REPORT_INTERVAL_MONTHS = 1
FULL_RESTORE_INTERVAL_MONTHS = 3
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
# CC-P177: the text for a command's standard input reaches the container in this variable, by
# name only (docker compose run -e NAME takes the value from its own environment). printf is a
# shell builtin, so the text never becomes an argument. The variable is unset before the command.
STDIN_VARIABLE = "RESTORE_DRILL_STDIN"
START_THEN_FEED = (
    'printf "%s\\n" "$0"; printf "%s" "$RESTORE_DRILL_STDIN" | '
    '{ unset RESTORE_DRILL_STDIN; exec "$@"; }'
)

WRITE_FILE = 'set -e; umask 077; cat > "$1"'
DRILL_FOLDER = re.compile(re.escape(DRILL_ROOT) + r"/([a-f0-9]{8,32})")


def compose_runner(argv: list[str], stdin: str | None = None) -> str:
    """Run one command in a one-off tenant-web container and return its output.

    The text of stdin goes to the command on its standard input. It is never printed and never
    becomes an argument: it passes through the environment of docker compose for this call only.
    """
    if stdin is None:
        command = [
            str(DEV_COMPOSE), "run", "--rm", "--no-deps", "-T", "tenant-web",
            "sh", "-c", START_THEN_RUN, OUTPUT_START, *argv,
        ]
    else:
        os.environ[STDIN_VARIABLE] = stdin
        command = [
            str(DEV_COMPOSE), "run", "--rm", "--no-deps", "-T", "-e", STDIN_VARIABLE, "tenant-web",
            "sh", "-c", START_THEN_FEED, OUTPUT_START, *argv,
        ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise DrillError(f"{' '.join(argv[:4])} could not start: {error}") from None
    finally:
        os.environ.pop(STDIN_VARIABLE, None)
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
        # Frappe copies site_config.json, with the backup key, beside the backup. The null
        # device as its place keeps that copy from being written, as in remote/backup (G-49).
        run(["bench", "--site", site, "backup", "--with-files", "--backup-path-conf", "/dev/null",
             "--backup-path", folder])
        if before == {doctype: count(run, site, doctype) for doctype in COUNTED_DOCTYPES}:
            return before
        run(["rm", "-rf", "--", folder])
    raise DrillError(
        f"The source site changed during each of {BACKUP_ATTEMPTS} backups; "
        "run the drill while the site is idle"
    )


def check_trial_target(target: str) -> None:
    if not isinstance(target, str) or not TRIAL_SITE.fullmatch(target):
        raise DrillError("Only restore-drill-*.localhost trial sites are accepted as --target")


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
        keyring: Keyring | None = None,
        keep_backup_folder: bool = False,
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
        names = drill_names(token, target)
        folder = names["folder"]
        marker_title = names["marker_title"]
        attachment_name = names["attachment_name"]
        attachment_text = names["attachment_text"]
        file_name = names["file_name"]
        file_content = names["file_content"]
        timer = RecoveryTimer(now, target_seconds=self._target_seconds)
        report = new_report("restore-drill", utc_text(now), names, timer)
        report["source_site"] = site
        state = {"restore_started": False, "work_made": False}
        backup_taken = False
        owned = {"file": None, "members": []}
        marker_written = False
        marker = None
        lock = folder + ".lock"
        owns_lock = False

        def fail(error: Exception) -> None:
            report["error"] = report["error"] or str(error) or type(error).__name__

        try:
            # The target is read first. A full target stops the drill before any write.
            self._check_new_target(report, names["drill_site"])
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
            if encrypted and keyring is None:
                # Without a keyring the drill has no key, so it cannot read these files.
                raise DrillError(
                    f"These backup parts are marked as encrypted: {', '.join(encrypted)}. "
                    "This drill restores only parts without that mark. "
                    "Give --keyring to open them with the backup key of the site"
                )
            missing = [part for part in PARTS if part not in files]
            if missing:
                raise DrillError(f"The backup has no {', '.join(missing)} part")
            key_version = None
            if keyring is not None:
                if set(encrypted) != set(PARTS):
                    raise DrillError(
                        "A keyring was given, but these parts are not encrypted: "
                        + ", ".join(part for part in PARTS if part not in encrypted)
                        + ". Turn on encrypt_backup in System Settings of the site"
                    )
                # The backup was taken with the current key of the site.
                key_version = keyring.current
            self._restore_and_check(
                report, state, timer, names, files=files, keyring=keyring, key_version=key_version,
                marker=marker, file_url=file_url, source_counts=source_counts,
            )
            # The record is written only after every part opened with its key version.
            if keep_backup_folder:
                record = backup_record(
                    token, site, report["started_at"], files, key_version, marker, file_url,
                    source_counts, report["checks"]["file_access"]["source"],
                )
                run(["sh", "-c", WRITE_FILE, "sh", f"{folder}/{BACKUP_RECORD}"],
                    stdin=json.dumps(record, indent=2) + "\n")
                report["kept_backup"] = folder
        except Exception as error:
            # An unexpected error must not skip the cleanup or the result file.
            fail(error)
        report["recovery"] = timer.snapshot()

        def delete_backup_folder() -> bool:
            if report.get("kept_backup"):
                return False
            if backup_taken:
                run(["rm", "-rf", "--", folder])
            return True

        # Each cleanup step runs even when an earlier one fails in any way.
        # The marker, file and members are searched even when their insert failed:
        # they may still have been saved. The file goes first, so its sharing goes with it.
        for key, step in (
            ("drill_site_dropped", lambda: self._drop_drill_site(state, names)),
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

    def restore_kept_folder(
        self,
        folder: str,
        *,
        keyring: Keyring | None = None,
        target: str | None = None,
        keep_backup_folder: bool = False,
    ) -> dict:
        """Restore a backup kept by an earlier drill into a new trial site (CC-P177).

        The key version comes from the backup record, so an old backup opens with its old key
        after the key of the site changed. The source site is not touched.
        """
        run = self._runner
        now = self._clock
        matched = DRILL_FOLDER.fullmatch(folder) if isinstance(folder, str) else None
        if not matched:
            raise DrillError(f"Only a kept drill backup in {DRILL_ROOT}/<id> is accepted as --from-backup")
        if target is not None:
            check_trial_target(target)
        token = matched.group(1)
        names = drill_names(token, target)
        timer = RecoveryTimer(now, target_seconds=self._target_seconds)
        report = new_report("restore-drill-from-backup", utc_text(now), names, timer)
        report["backup"] = folder
        state = {"restore_started": False, "work_made": False}
        lock = folder + ".lock"
        owns_lock = False
        restored = False

        def fail(error: Exception) -> None:
            report["error"] = report["error"] or str(error) or type(error).__name__

        try:
            self._check_new_target(report, names["drill_site"])
            run(["sh", "-c", 'mkdir -- "$1"', "sh", lock])
            owns_lock = True
            record = read_backup_record(run, folder, token)
            report["source_site"] = record.get("source_site")
            report["checks"]["file_access"]["source"] = record.get("source_file_access") or {}
            files = classify(run(["sh", "-c", 'ls -1 "$1"', "sh", folder]).split())
            report["parts"] = [part for part in PARTS if part in files]
            if files != record["parts"]:
                raise DrillError("The parts in the backup folder differ from its record")
            encrypted = encrypted_parts(files)
            version = record["key_version"]
            if (version is not None) != (set(encrypted) == set(PARTS)) or (version is None and encrypted):
                raise DrillError("The encryption marks of the parts differ from the backup record")
            if version is not None and keyring is None:
                raise DrillError(f"The backup is encrypted with key version {version}. Give --keyring")
            self._restore_and_check(
                report, state, timer, names, files=files, keyring=keyring, key_version=version,
                marker=record["marker"], file_url=record["file_url"], source_counts=record["counts"],
            )
            # Only a backup whose every check passed is removed. Any other stays for the next try.
            restored = not integrity_problems(report["checks"])
        except Exception as error:
            fail(error)
        report["recovery"] = timer.snapshot()

        def delete_backup_folder() -> bool:
            if keep_backup_folder or not restored:
                # A backup that did not restore stays for the next try.
                report["kept_backup"] = folder
                return False
            run(["rm", "-rf", "--", folder])
            return True

        for key, step in (
            ("drill_site_dropped", lambda: self._drop_drill_site(state, names)),
            ("backup_removed", delete_backup_folder),
        ):
            try:
                report["cleanup"][key] = step()
            except Exception as error:
                fail(error)
        # The source site holds no marker, file or member of this run.
        for key in ("marker_removed", "file_removed", "members_removed"):
            report["cleanup"][key] = True
        if owns_lock:
            try:
                run(["rmdir", "--", lock])
            except Exception as error:
                fail(error)
        report["finished_at"] = utc_text(now)
        report["status"] = "fail" if evaluate(report) else "pass"
        return report

    def _check_new_target(self, report: dict, drill_site: str) -> None:
        report["checks"]["target"] = check_target(self._runner, drill_site)
        if not report["checks"]["target"]["empty"]:
            raise DrillError(f"The target {drill_site} is not empty: "
                             f"{report['checks']['target']['records']}")
        if report["checks"]["target"]["exists"]:
            raise DrillError("The restore target already exists. Use a new trial name")

    def _restore_and_check(
        self, report: dict, state: dict, timer: RecoveryTimer, names: dict, *, files: dict[str, str],
        keyring: Keyring | None, key_version: str | None, marker: str, file_url: str, source_counts: dict,
    ) -> None:
        """Open the parts, restore them into the new trial site and run every integrity check."""
        run = self._runner
        drill_site = names["drill_site"]
        folder = names["folder"]
        attachment_name = names["attachment_name"]
        encryption = report["checks"]["encryption"]
        encryption.update({"encrypted": key_version is not None, "key_version": key_version, "opened": []})
        timer.start()
        paths = {part: f"{folder}/{files[part]}" for part in PARTS}
        if key_version is not None:
            state["work_made"] = True
            # A wrong key stops here, before the trial site is created.
            paths = open_parts(run, files, folder, names["work"], keyring, key_version)
            encryption["opened"] = list(PARTS)
        run(["sh", "-c", CREATE, "sh", drill_site])
        state["restore_started"] = True
        run(["sh", "-c", RESTORE, "sh", drill_site, *(paths[part] for part in PARTS)])
        report["checks"]["counts"] = {
            doctype: [source_counts.get(doctype), count(run, drill_site, doctype)]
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
        report["checks"]["file_access"]["restored"] = request_file(run, drill_site, file_url, names["token"])
        timer.mark_ready(report["checks"])

    def _drop_drill_site(self, state: dict, names: dict) -> bool:
        """Drop the trial site and the opened parts. Each step runs even when the other fails."""
        errors = []
        if state["restore_started"]:
            try:
                self._runner(["sh", "-c", DROP, "sh", names["drill_site"]])
            except Exception as error:
                errors.append(error)
        if state["work_made"]:
            # The opened parts hold the plain data of the site, so they never outlive the drill.
            try:
                self._runner(["rm", "-rf", "--", names["work"]])
            except Exception as error:
                errors.append(error)
        if errors:
            raise errors[0]
        return True


def drill_names(token: str, target: str | None) -> dict:
    """The names one drill run owns. They all carry its random token."""
    return {
        "token": token,
        "drill_site": target or f"restore-drill-{token}.localhost",
        "folder": f"{DRILL_ROOT}/{token}",
        "work": f"{DRILL_ROOT}/{token}.open",
        "marker_title": f"restore-drill-{token}",
        "attachment_name": f"restore-attachment-{token}.txt",
        "attachment_text": f"G-37 restore drill attachment {token}\n",
        "file_name": f"restore-drill-{token}.txt",
        "file_content": f"G-37 restore drill file {token}\n",
    }


def new_report(kind: str, started_at: str, names: dict, timer: RecoveryTimer) -> dict:
    return {
        "requirement": "G-37",
        "kind": kind,
        "format": REPORT_FORMAT,
        "stack": "local",
        "started_at": started_at,
        "source_site": None,
        "drill_site": names["drill_site"],
        "parts": [],
        "checks": {
            "target": None,
            "marker_restored": False,
            "counts": {},
            "attachment": {
                "file_name": names["attachment_name"],
                "source_sha256": hashlib.sha256(names["attachment_text"].encode()).hexdigest(),
                "restored": False,
                "restored_sha256": None,
                "matches": False,
            },
            "file_access": {
                "expected_sha256": hashlib.sha256(names["file_content"].encode()).hexdigest(),
                "source": {},
                "restored": {},
            },
            "encryption": {"encrypted": False, "key_version": None, "opened": []},
        },
        "recovery": timer.snapshot(),
        "cleanup": {key: False for key in CLEANUP_KEYS},
        "error": None,
    }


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
    keyring: Keyring | None = None,
    keep_backup_folder: bool = False,
) -> dict:
    return RestoreDrill(runner=run, clock=now, target_seconds=target_seconds).run(
        site, token=token, target=target, keyring=keyring, keep_backup_folder=keep_backup_folder
    )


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
    parser.add_argument("--keyring", type=Path,
                        help="keyring file of the trial folder, outside this checkout (CC-P177)")
    parser.add_argument("--keep-backup", action="store_true",
                        help="keep the backup and its record for a later --from-backup restore")
    parser.add_argument("--from-backup", metavar="FOLDER",
                        help=f"restore a kept drill backup ({DRILL_ROOT}/<id>) into a new trial site")
    args = parser.parse_args(argv)
    if args.preflight_only and not args.target:
        print("restore drill refused: --preflight-only needs --target", file=sys.stderr)
        return 2
    if args.preflight_only and (args.from_backup or args.keyring or args.keep_backup):
        print("restore drill refused: --preflight-only reads only the target", file=sys.stderr)
        return 2
    # The result is written after the whole drill, so a missing folder is refused first.
    if not args.result.parent.is_dir():
        print(f"restore drill refused: the folder of --result does not exist: {args.result.parent}",
              file=sys.stderr)
        return 2
    try:
        keyring = Keyring.load(args.keyring) if args.keyring else None
        drill_service = RestoreDrill(
            runner=runner, clock=now, target_seconds=args.recovery_target_seconds
        )
        if args.preflight_only:
            report = drill_service.preflight(args.target)
        elif args.from_backup:
            report = drill_service.restore_kept_folder(
                args.from_backup, keyring=keyring, target=args.target, keep_backup_folder=args.keep_backup
            )
        else:
            report = drill_service.run(
                args.site, token=token, target=args.target, keyring=keyring, keep_backup_folder=args.keep_backup
            )
    except DrillError as error:
        print(f"restore drill refused: {error}", file=sys.stderr)
        return 2
    args.result.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.preflight_only:
        print(f"restore preflight {report['status']}: {report['target_site']} "
              f"{report['checks']['target'] or report['error']}")
        return 0 if report["status"] == "pass" else 1
    print(f"restore drill {report['status']}: {report['source_site']} -> {report['drill_site']}")
    encryption = report["checks"].get("encryption") or {}
    if encryption.get("encrypted"):
        print(f"  key version {encryption['key_version']}: opened {', '.join(encryption['opened']) or 'no part'}")
    if report.get("kept_backup"):
        print(f"  backup kept: {report['kept_backup']}")
    for problem in evaluate(report):
        print(f"  {problem}")
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
