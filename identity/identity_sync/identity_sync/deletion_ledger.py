# SPDX-License-Identifier: MIT
"""Append-only account deletion ledger stored outside the SQLite database (CC-P186).

Completed account deletions are appended one JSON line per account to a separate file so that
accounts deleted after a backup was taken can be deleted again after restoring an older backup.

Invariants:
- Lines are only appended (`O_APPEND` + `fsync`). Existing lines are never deleted or modified.
- Each line holds only `issuer`, `subject`, `team` and `deleted_at`.
- No email address or person name is ever accepted or written.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from identity_sync.deadline import bounded
from identity_sync.events import RESOURCE_ID
from identity_sync.store import Busy

UTC_TIMESTAMP_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
MAX_ISSUER_LENGTH = 512
MAX_LEDGER_TEAM_LENGTH = 512
LEDGER_FIELDS = frozenset({"issuer", "subject", "team", "deleted_at"})
_LOCK_POLL_SECONDS = 0.02


class LedgerError(Exception):
    """Reading or appending to the deletion ledger failed."""


def utc_timestamp(unix_seconds: float) -> str:
    """Format Unix seconds as an ISO 8601 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`)."""
    return datetime.fromtimestamp(int(unix_seconds), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_timestamp(raw_timestamp: str) -> datetime:
    """Parse a strict `YYYY-MM-DDTHH:MM:SSZ` UTC timestamp."""
    if not isinstance(raw_timestamp, str) or not UTC_TIMESTAMP_PATTERN.fullmatch(raw_timestamp):
        raise ValueError("timestamp must match YYYY-MM-DDTHH:MM:SSZ in UTC")
    return datetime.strptime(raw_timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def default_ledger_path(db_path: str) -> str:
    """Default ledger path next to `db_path`, or `:memory:` for in-memory stores."""
    if db_path == ":memory:":
        return ":memory:"
    directory = os.path.dirname(db_path) or "."
    return os.path.join(directory, "deletion_ledger.jsonl")


def _has_control_characters(text: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in text)


def sanitize_ledger_teams(team_names: Iterable[str]) -> str:
    """Join non-email team names deterministically. Email-shaped strings are never kept."""
    cleaned: set[str] = set()
    for raw_name in team_names:
        candidate = raw_name.strip()
        if not candidate or "@" in candidate or "," in candidate or _has_control_characters(candidate):
            continue
        cleaned.add(candidate)
    joined = ",".join(sorted(cleaned))
    return joined[:MAX_LEDGER_TEAM_LENGTH]


@dataclass(frozen=True)
class DeletionLedgerEntry:
    """One immutable line in the deletion ledger."""

    issuer: str
    subject: str
    team: str
    deleted_at: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.issuer, str)
            or not self.issuer
            or len(self.issuer) > MAX_ISSUER_LENGTH
            or "@" in self.issuer
            or any(character.isspace() for character in self.issuer)
            or _has_control_characters(self.issuer)
        ):
            raise ValueError("invalid ledger issuer")
        if not isinstance(self.subject, str) or not RESOURCE_ID.fullmatch(self.subject):
            raise ValueError("invalid ledger subject")
        if (
            not isinstance(self.team, str)
            or len(self.team) > MAX_LEDGER_TEAM_LENGTH
            or "@" in self.team
            or _has_control_characters(self.team)
        ):
            raise ValueError("invalid ledger team")
        parse_utc_timestamp(self.deleted_at)

    def teams(self) -> tuple[str, ...]:
        if not self.team:
            return ()
        return tuple(part for part in self.team.split(",") if part)

    def to_dict(self) -> dict[str, str]:
        return {
            "issuer": self.issuer,
            "subject": self.subject,
            "team": self.team,
            "deleted_at": self.deleted_at,
        }

    @classmethod
    def from_json_line(cls, raw_line: str) -> DeletionLedgerEntry:
        try:
            parsed = json.loads(raw_line)
        except json.JSONDecodeError as error:
            raise LedgerError("malformed deletion ledger line") from error
        if not isinstance(parsed, dict) or set(parsed.keys()) != LEDGER_FIELDS:
            raise LedgerError("deletion ledger line has unexpected fields")
        if not all(isinstance(parsed[field_name], str) for field_name in LEDGER_FIELDS):
            raise LedgerError("deletion ledger field is not text")
        try:
            return cls(
                issuer=parsed["issuer"],
                subject=parsed["subject"],
                team=parsed["team"],
                deleted_at=parsed["deleted_at"],
            )
        except ValueError as error:
            raise LedgerError("invalid deletion ledger entry") from error


class DeletionLedger:
    """Append-only file-backed (or `:memory:`) ledger of completed account deletions."""

    def __init__(self, path: str, *, lock_timeout: float = 10.0) -> None:
        self._path = path
        self._lock_timeout = lock_timeout
        self._thread_lock = threading.Lock()
        self._memory_lines: list[str] = []
        self._lock_fd: int | None = None
        if path != ":memory:":
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._lock_fd = os.open(f"{path}.lock", os.O_CREAT | os.O_RDWR, 0o600)

    @property
    def path(self) -> str:
        return self._path

    def close(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    @contextmanager
    def _locked(self) -> Iterator[None]:
        wait = bounded(self._lock_timeout)
        lock_deadline = time.monotonic() + wait
        if not self._thread_lock.acquire(timeout=wait):
            raise Busy
        try:
            if self._lock_fd is not None:
                while True:
                    try:
                        fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= lock_deadline:
                            raise Busy from None
                        time.sleep(_LOCK_POLL_SECONDS)
            try:
                yield
            finally:
                if self._lock_fd is not None:
                    fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
        finally:
            self._thread_lock.release()

    def _read_unlocked(self) -> tuple[DeletionLedgerEntry, ...]:
        if self._path == ":memory:":
            return tuple(DeletionLedgerEntry.from_json_line(line) for line in self._memory_lines if line.strip())
        try:
            with open(self._path, encoding="utf-8") as ledger_handle:
                raw_lines = ledger_handle.read().splitlines()
        except FileNotFoundError:
            return ()
        except (OSError, UnicodeDecodeError) as error:
            raise LedgerError("cannot read deletion ledger") from error
        return tuple(DeletionLedgerEntry.from_json_line(line) for line in raw_lines if line.strip())

    def entries(
        self,
        *,
        since: str | None = None,
        issuer: str | None = None,
    ) -> tuple[DeletionLedgerEntry, ...]:
        """Return unique ledger entries in append order, optionally filtered by `issuer` and `since`."""
        since_dt = parse_utc_timestamp(since) if since is not None else None
        with self._locked():
            recorded_entries = self._read_unlocked()
        selected: list[DeletionLedgerEntry] = []
        seen_identities: set[tuple[str, str]] = set()
        for entry in recorded_entries:
            identity_key = (entry.issuer, entry.subject)
            if identity_key in seen_identities:
                continue
            seen_identities.add(identity_key)
            if issuer is not None and entry.issuer != issuer:
                continue
            if since_dt is not None and parse_utc_timestamp(entry.deleted_at) < since_dt:
                continue
            selected.append(entry)
        return tuple(selected)

    def record(self, entry: DeletionLedgerEntry) -> bool:
        """Append one completed deletion line if `(issuer, subject)` is not yet recorded."""
        serialized = (
            json.dumps(entry.to_dict(), separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode("utf-8")
        with self._locked():
            existing = self._read_unlocked()
            if any((row.issuer, row.subject) == (entry.issuer, entry.subject) for row in existing):
                return False
            if self._path == ":memory:":
                self._memory_lines.append(serialized.decode("utf-8"))
                return True
            open_flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(self._path, open_flags, 0o600)
                try:
                    os.chmod(self._path, 0o600)
                    written = 0
                    while written < len(serialized):
                        written += os.write(descriptor, serialized[written:])
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            except OSError as error:
                raise LedgerError("cannot append to deletion ledger") from error
        return True
