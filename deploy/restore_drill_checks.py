# SPDX-License-Identifier: MIT
"""Report checks and recovery timing of the G-37 restore drill (deploy/restore_drill.py).

This part reads a drill report and returns the reasons it failed. It also measures the
trial-site recovery duration (CC-202). It runs no command and touches no site.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

PARTS = ("database", "public", "private")

COUNTED_DOCTYPES = ("DocType", "User", "Note", "File")

# Reports written after CC-14 hold the target and attachment checks (format >= 2).
CC14_REPORT_FORMAT = 2

# Reports written after CC-202 also hold the trial-site recovery time measurement.
CC202_REPORT_FORMAT = 3

# Reports written after CC-P177 also hold the encryption check of the backup.
REPORT_FORMAT = 4

DEFAULT_RECOVERY_TARGET_SECONDS = 300

KEY_VERSION = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")

CLEANUP_KEYS = ("drill_site_dropped", "backup_removed", "marker_removed", "file_removed", "members_removed")



class DrillError(Exception):
    """A step failed. The message holds no password."""



def encryption_problems(encryption: object) -> list[str]:
    """CC-P177: every part of an encrypted backup must have opened with the recorded version."""
    if not isinstance(encryption, dict):
        return ["the encryption check is missing"]
    if encryption.get("encrypted") is not True:
        return []
    version = encryption.get("key_version")
    if not isinstance(version, str) or not KEY_VERSION.fullmatch(version):
        return ["the key version of the encrypted backup is missing"]
    if encryption.get("opened") != list(PARTS):
        return [f"the encrypted parts did not all open with key version {version}"]
    return []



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
    if report_format >= REPORT_FORMAT:
        problems.extend(encryption_problems(checks.get("encryption")))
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
    if report_format >= CC202_REPORT_FORMAT or "recovery" in report:
        problems.extend(recovery_problems(report.get("recovery"), checks, report_format=report_format))
    cleanup = report.get("cleanup", {})
    # A backup kept on purpose (--keep-backup) counts as handled.
    if cleanup.get("backup_removed") is False and report.get("kept_backup"):
        cleanup = {**cleanup, "backup_removed": True}
    if not cleanup or not all(cleanup.get(key) is True for key in CLEANUP_KEYS):
        problems.append("cleanup is incomplete")
    return problems
