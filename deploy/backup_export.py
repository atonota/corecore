"""Manual G-37 policy checks and customer-owned encrypted backup downloads.

Uses existing Press APIs. Never creates backups, schedules jobs or restores data.
Python 3.11+ and GnuPG are required; there are no Python package dependencies.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import gzip
import hashlib
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zlib
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PARTS = ("database", "public", "private")
MAX_JSON_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_BYTES = 20 * 1024**3
NETWORK_TIMEOUT = 30
ARCHIVE_FORMAT = 1
ARCHIVE_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
ARCHIVE_MEMBERS = frozenset({"manifest.json", "records.jsonl"})
# G-37 service level, written in docs/contracts/backup-sla.md.
RPO_HOURS = 24
RETENTION_MONTHS = 6


class ExportError(Exception):
    """A safe error message containing no credentials or signed URLs."""


def check_plan(
    interval_hours: float, completion_hours: float, retry_hours: float
) -> None:
    """Reject plans whose worst-case recovery-point age exceeds 24 hours."""
    values = (interval_hours, completion_hours, retry_hours)
    if any(
        type(number) not in (int, float) or not math.isfinite(number) or number < 0
        for number in values
    ):
        raise ExportError("Backup plan durations must be finite nonnegative numbers")
    if interval_hours <= 0 or sum(values) > RPO_HOURS:
        raise ExportError("Backup plan exceeds the 24-hour recovery-point limit")


def require_aware(moment: datetime) -> None:
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise ExportError("An explicit timezone is required")


def check_recovery_point(
    data_time: datetime, now: datetime, backup_success: bool, offsite_complete: bool
) -> None:
    """Check the data timestamp, not the later upload-completion timestamp."""
    require_aware(data_time)
    require_aware(now)
    age = now.astimezone(timezone.utc) - data_time.astimezone(timezone.utc)
    if backup_success is not True or offsite_complete is not True:
        raise ExportError("A successful completed offsite backup is required")
    if age < timedelta(0) or age > timedelta(hours=RPO_HOURS):
        raise ExportError("Recovery point is outside the 24-hour limit")


def retention_until(archived_at: datetime) -> datetime:
    """Return the six-calendar-month retention floor; never delete anything."""
    require_aware(archived_at)
    months = archived_at.year * 12 + archived_at.month - 1 + RETENTION_MONTHS
    year, month_index = divmod(months, 12)
    month = month_index + 1
    day = min(archived_at.day, calendar.monthrange(year, month)[1])
    return archived_at.replace(year=year, month=month, day=day)


def read_secret(path: Path) -> bytes:
    """Read a bounded private regular file without following a symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or stat.S_IMODE(metadata.st_mode) & ~0o600
                or not metadata.st_mode & 0o400
            ):
                raise ExportError(
                    "Secret files must be owner-readable private regular files"
                )
            secret = stream.read(4097)
    except OSError:
        raise ExportError("Secret file cannot be read safely") from None
    if len(secret) > 4096:
        raise ExportError("Secret file is too large")
    secret = secret.rstrip(b"\r\n")
    if not secret or b"\n" in secret or b"\r" in secret or b"\x00" in secret:
        raise ExportError("Secret file must contain one nonempty line")
    return secret


def https_origin(url: str) -> tuple[str, int]:
    """Validate the complete URL before reducing it to a comparable origin."""
    if (
        not isinstance(url, str)
        or not url
        or any(ord(char) <= 32 or ord(char) >= 127 for char in url)
    ):
        raise ExportError("A valid HTTPS address is required")
    try:
        parsed = urlsplit(url)
        port = parsed.port or 443
    except ValueError:
        raise ExportError("A valid HTTPS address is required") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "#" in url
        or "\\" in url
    ):
        raise ExportError(
            "Only HTTPS addresses without user information or fragments are allowed"
        )
    return parsed.hostname.lower(), port


def configured_origin(url: str) -> tuple[str, int]:
    origin = https_origin(url)
    parsed = urlsplit(url)
    if parsed.path not in ("", "/") or parsed.query:
        raise ExportError(
            "Configured addresses must be origins without paths or queries"
        )
    return origin


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def require_encrypted_header(path: Path) -> None:
    """Require a binary OpenPGP key packet; GnuPG validates the whole message."""
    with path.open("rb") as stream:
        first = stream.read(1)
    if not first or not first[0] & 0x80:
        raise ExportError("Backup is not a binary encrypted OpenPGP message")
    tag = first[0] & 0x3F if first[0] & 0x40 else (first[0] >> 2) & 0x0F
    if tag not in (1, 3):
        raise ExportError("Backup does not begin with an encrypted session-key packet")


def verify_backup_encryption(
    path: Path, passphrase: bytes, *, timeout: int = 300
) -> None:
    """Decrypt to the null device and require successful integrity verification."""
    require_encrypted_header(path)
    if type(timeout) is not int or timeout <= 0:
        raise ExportError("Verification timeout must be a positive number of seconds")
    with (
        tempfile.TemporaryDirectory(prefix="backup-gpg-") as home,
        tempfile.TemporaryFile() as status,
    ):
        command = [
            "gpg",
            "--no-options",
            "--no-autostart",
            "--homedir",
            home,
            "--batch",
            "--no-tty",
            "--no-symkey-cache",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "--status-fd",
            "1",
            "--output",
            os.devnull,
            "--decrypt",
            str(path),
        ]
        try:
            completed = subprocess.run(
                command,
                input=passphrase + b"\n",
                stdout=status,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ExportError(
                "GnuPG verification exceeded the configured time limit"
            ) from None
        except OSError:
            raise ExportError("GnuPG verification could not complete") from None
        status.seek(0)
        output = status.read(65537)
        events = {
            line.split()[1]
            for line in output.splitlines()
            if line.startswith(b"[GNUPG:] ") and len(line.split()) > 1
        }
        failures = {
            b"BADMDC",
            b"DECRYPTION_FAILED",
            b"ERROR",
            b"FAILURE",
            b"NODATA",
            b"UNEXPECTED",
        }
        if (
            completed.returncode != 0
            or len(output) > 65536
            or events & failures
            or not {b"DECRYPTION_OKAY", b"GOODMDC"}.issubset(events)
        ):
            raise ExportError("Backup decryption or integrity verification failed")


class BackupClient:
    """Press authentication stays on Press requests; storage receives no identity."""

    def __init__(
        self,
        press_url: str,
        storage_origins: list[str],
        credential_file: Path,
        *,
        opener=None,
    ):
        configured_origin(press_url)
        self.press_url = press_url.rstrip("/")
        self.storage_origins = {configured_origin(url) for url in storage_origins}
        if not self.storage_origins:
            raise ExportError("At least one storage origin is required")
        credential = read_secret(credential_file)
        if not re.fullmatch(rb"[A-Za-z0-9._-]+:[A-Za-z0-9._-]+", credential):
            raise ExportError("Press credential must contain an API key and secret")
        self.authorization = "token " + credential.decode("ascii")
        self.opener = opener if opener is not None else build_opener(NoRedirect())

    def api(self, method: str, parameters: dict[str, str]):
        url = (
            self.press_url
            + "/api/method/press.api.site."
            + method
            + "?"
            + urlencode(parameters)
        )
        request = Request(
            url,
            headers={
                "Authorization": self.authorization,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        try:
            with self.opener.open(request, timeout=NETWORK_TIMEOUT) as response:
                raw = response.read(MAX_JSON_BYTES + 1)
            if len(raw) > MAX_JSON_BYTES:
                raise ExportError("Press response exceeds the size limit")
            answer = json.loads(raw)
        except HTTPError as error:
            error.close()
            raise ExportError("Press request failed") from None
        except (URLError, OSError, ValueError, HTTPException):
            raise ExportError("Press request failed") from None
        if not isinstance(answer, dict) or "message" not in answer:
            raise ExportError("Press response has no result")
        return answer["message"]

    def get_sizes(self, site: str, backup: str) -> dict[str, int]:
        records = self.api("backups", {"name": site})
        if not isinstance(records, list):
            raise ExportError("Press backup list is invalid")
        matches = [
            record
            for record in records
            if isinstance(record, dict) and record.get("name") == backup
        ]
        if len(matches) != 1:
            raise ExportError("Requested backup is not available")
        record = matches[0]
        if (
            record.get("status") != "Success"
            or record.get("offsite") != 1
            or record.get("with_files") != 1
        ):
            raise ExportError("A successful offsite backup with files is required")
        sizes = {}
        for part in PARTS:
            size = record.get(part + "_size")
            if (
                isinstance(size, bool)
                or not isinstance(size, (int, str))
                or not str(size).isascii()
                or not str(size).isdigit()
                or not 0 < int(size) <= DEFAULT_MAX_BYTES * 100
                or not record.get("remote_" + part + "_file")
            ):
                raise ExportError(
                    "Backup metadata is missing a file or a valid byte size"
                )
            sizes[part] = int(size)
        return sizes

    def get_link(self, site: str, backup: str, part: str) -> str:
        if part not in PARTS:
            raise ExportError(
                "Only database, public and private backup files may be downloaded"
            )
        return self.api(
            "get_backup_link", {"name": site, "backup": backup, "file": part}
        )

    def download(
        self, link: str, path: Path, expected_bytes: int, max_bytes: int
    ) -> dict[str, int | str]:
        if https_origin(link) not in self.storage_origins:
            raise ExportError("Storage origin is not allowed")
        if expected_bytes > max_bytes:
            raise ExportError("Backup exceeds the configured file size limit")
        digest = hashlib.sha256()
        size = 0
        request = Request(link, headers={"Accept-Encoding": "identity"})
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with (
                os.fdopen(fd, "wb") as output,
                self.opener.open(request, timeout=NETWORK_TIMEOUT) as response,
            ):
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > max_bytes or size > expected_bytes:
                        raise ExportError("Backup exceeds its allowed byte size")
                    digest.update(chunk)
                    output.write(chunk)
        except HTTPError as error:
            error.close()
            raise ExportError("Storage download failed") from None
        except (URLError, OSError, HTTPException):
            raise ExportError("Storage download failed") from None
        if size != expected_bytes:
            raise ExportError("Downloaded backup size differs from Press metadata")
        require_encrypted_header(path)
        return {"bytes": size, "sha256": digest.hexdigest()}

    def export(
        self,
        site: str,
        backup: str,
        output: Path,
        passphrase_file: Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        verification_timeout: int = 300,
    ) -> dict[str, dict[str, int | str]]:
        """Publish all three verified ciphertexts, cleaning owned files on failure."""
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ExportError("File size limit must be a positive integer")
        if type(verification_timeout) is not int or verification_timeout <= 0:
            raise ExportError(
                "Verification timeout must be a positive number of seconds"
            )
        if any(
            not isinstance(identifier, str)
            or not 0 < len(identifier) <= 255
            or any(ord(char) < 32 or ord(char) > 126 for char in identifier)
            for identifier in (site, backup)
        ):
            raise ExportError("A valid site and backup identifier are required")
        passphrase = read_secret(passphrase_file)
        sizes = self.get_sizes(site, backup)
        try:
            output.mkdir(mode=0o700)
        except OSError:
            raise ExportError(
                "Output must be a new directory in an existing parent"
            ) from None
        published = []
        completed = False
        try:
            with tempfile.TemporaryDirectory(prefix=".partial-", dir=output) as staging:
                results = {}
                for part in PARTS:
                    path = Path(staging) / (part + ".gpg")
                    results[path.name] = self.download(
                        self.get_link(site, backup, part), path, sizes[part], max_bytes
                    )
                    verify_backup_encryption(
                        path, passphrase, timeout=verification_timeout
                    )
                for name in results:
                    # link() never overwrites an existing path, even in a publication race.
                    # The path is recorded first, so an interrupted link is cleaned up too.
                    published.append(output / name)
                    os.link(Path(staging) / name, output / name)
            completed = True
            return results
        finally:
            if not completed:
                for path in published:
                    path.unlink(missing_ok=True)
                # A directory that holds a foreign file stays. The original error is kept.
                with contextlib.suppress(OSError):
                    output.rmdir()


def validate_archive_name(archive_id: str) -> str:
    """Require a safe single-component identifier without traversal markers."""
    if (
        not isinstance(archive_id, str)
        or ".." in archive_id
        or not ARCHIVE_NAME_PATTERN.fullmatch(archive_id)
    ):
        raise ExportError("A valid backup archive identifier is required")
    return archive_id


def read_regular_bytes(path: Path, max_bytes: int) -> bytes:
    """Read a bounded regular file in chunks without following a symbolic link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode):
                raise ExportError("Archive path must be a regular file")
            if metadata.st_size > max_bytes:
                raise ExportError("Backup file exceeds the configured size limit")
            collected = bytearray()
            while chunk := stream.read(64 * 1024):
                collected.extend(chunk)
                if len(collected) > max_bytes:
                    raise ExportError("Backup file exceeds the configured size limit")
    except OSError:
        raise ExportError("Local backup file cannot be read safely") from None
    return bytes(collected)


def build_archive_bytes(archive_id: str, records: list[dict[str, object]]) -> bytes:
    """Build a deterministic compressed tar archive holding a manifest and JSONL records."""
    validate_archive_name(archive_id)
    if not isinstance(records, list) or any(
        not isinstance(record, dict) for record in records
    ):
        raise ExportError("Backup records must be a list of JSON objects")
    serialized_lines: list[str] = []
    for record in records:
        try:
            serialized_lines.append(
                json.dumps(
                    record,
                    ensure_ascii=False,
                    sort_keys=True,
                    allow_nan=False,
                )
            )
        except (TypeError, ValueError):
            raise ExportError("Backup records must contain valid JSON fields") from None
    records_body = (
        "\n".join(serialized_lines) + ("\n" if serialized_lines else "")
    ).encode("utf-8")
    manifest = {
        "backup": archive_id,
        "format": ARCHIVE_FORMAT,
        "record_count": len(records),
        "records_bytes": len(records_body),
        "records_sha256": hashlib.sha256(records_body).hexdigest(),
    }
    manifest_body = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            for member_name, body in (
                ("manifest.json", manifest_body),
                ("records.jsonl", records_body),
            ):
                member_header = tarfile.TarInfo(name=member_name)
                member_header.size = len(body)
                member_header.mode = 0o600
                member_header.mtime = 0
                member_header.uid = 0
                member_header.gid = 0
                member_header.uname = ""
                member_header.gname = ""
                archive.addfile(member_header, io.BytesIO(body))
    return buffer.getvalue()


class ArchiveWriter:
    """Write archive bytes into a new private file without overwriting existing files."""

    def __init__(self, *, chunk_bytes: int = 64 * 1024):
        if type(chunk_bytes) is not int or chunk_bytes <= 0:
            raise ExportError("Archive chunk size must be a positive integer")
        self.chunk_bytes = chunk_bytes

    def write(self, payload: bytes, destination: Path) -> int:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        written = 0
        with os.fdopen(fd, "wb") as stream:
            for offset in range(0, len(payload), self.chunk_bytes):
                chunk = payload[offset : offset + self.chunk_bytes]
                stream.write(chunk)
                written += len(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        return written


class ArchiveVerifier:
    """Verify compressed tar integrity, manifest digest and exact record count."""

    def __init__(self, *, max_bytes: int = DEFAULT_MAX_BYTES):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ExportError("File size limit must be a positive integer")
        self.max_bytes = max_bytes

    def verify(
        self, archive_path: Path, *, expected_name: str | None = None
    ) -> dict[str, object]:
        if expected_name is not None:
            validate_archive_name(expected_name)
        archive_bytes = read_regular_bytes(archive_path, self.max_bytes)
        if not archive_bytes:
            raise ExportError("Backup archive is empty")
        outer_digest = hashlib.sha256(archive_bytes).hexdigest()
        decompressed = bytearray()
        try:
            with gzip.GzipFile(
                fileobj=io.BytesIO(archive_bytes), mode="rb"
            ) as compressed:
                while chunk := compressed.read(64 * 1024):
                    decompressed.extend(chunk)
                    if len(decompressed) > self.max_bytes:
                        raise ExportError("Decompressed archive exceeds the size limit")
        except (OSError, EOFError, zlib.error):
            raise ExportError(
                "Backup archive compression integrity check failed"
            ) from None
        members: dict[str, bytes] = {}
        try:
            with tarfile.open(
                fileobj=io.BytesIO(bytes(decompressed)), mode="r:"
            ) as archive:
                for member_header in archive.getmembers():
                    if (
                        member_header.name not in ARCHIVE_MEMBERS
                        or member_header.name in members
                        or not member_header.isfile()
                        or member_header.issym()
                        or member_header.islnk()
                        or member_header.size < 0
                        or member_header.size > self.max_bytes
                    ):
                        raise ExportError("Backup archive contains an unexpected entry")
                    extracted = archive.extractfile(member_header)
                    if extracted is None:
                        raise ExportError("Backup archive entry cannot be read")
                    entry_bytes = bytearray()
                    while chunk := extracted.read(64 * 1024):
                        entry_bytes.extend(chunk)
                        if len(entry_bytes) > self.max_bytes:
                            raise ExportError(
                                "Backup archive entry exceeds the size limit"
                            )
                    if len(entry_bytes) != member_header.size:
                        raise ExportError("Backup archive entry is truncated")
                    members[member_header.name] = bytes(entry_bytes)
        except tarfile.TarError:
            raise ExportError("Backup archive structure is corrupted") from None
        if set(members) != ARCHIVE_MEMBERS:
            raise ExportError("Backup archive is missing required metadata or records")
        try:
            manifest = json.loads(members["manifest.json"].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ExportError("Backup archive manifest is invalid") from None
        if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
            raise ExportError("Backup archive manifest format is unsupported")
        archive_id = validate_archive_name(manifest.get("backup"))
        if expected_name is not None and archive_id != expected_name:
            raise ExportError("Backup archive identifier mismatch")
        expected_count = manifest.get("record_count")
        expected_bytes = manifest.get("records_bytes")
        expected_digest = manifest.get("records_sha256")
        if (
            type(expected_count) is not int
            or expected_count < 0
            or type(expected_bytes) is not int
            or expected_bytes < 0
            or not isinstance(expected_digest, str)
        ):
            raise ExportError("Backup archive manifest metadata is invalid")
        records_body = members["records.jsonl"]
        if (
            len(records_body) != expected_bytes
            or hashlib.sha256(records_body).hexdigest() != expected_digest
        ):
            raise ExportError("Backup archive checksum verification failed")
        try:
            records_text = records_body.decode("utf-8")
            parsed_records = [
                json.loads(line) for line in records_text.splitlines() if line
            ]
        except (UnicodeDecodeError, ValueError):
            raise ExportError("Backup archive records cannot be parsed") from None
        if any(not isinstance(record, dict) for record in parsed_records):
            raise ExportError("Backup archive records must be JSON objects")
        if len(parsed_records) != expected_count:
            raise ExportError("Backup archive record count does not match manifest")
        return {
            "backup": archive_id,
            "bytes": len(archive_bytes),
            "record_count": len(parsed_records),
            "records": parsed_records,
            "sha256": outer_digest,
        }


class BackupRepository:
    """Keep verified backups in separate locations and atomically mark the latest copy."""

    def __init__(
        self,
        root: Path,
        *,
        writer: ArchiveWriter | None = None,
        verifier: ArchiveVerifier | None = None,
    ):
        self.root = Path(root)
        self.archives_dir = self.root / "archives"
        self.exports_dir = self.root / "exports"
        self.latest_marker = self.root / "latest.json"
        self.writer = writer if writer is not None else ArchiveWriter()
        self.verifier = verifier if verifier is not None else ArchiveVerifier()

    def _prepare_directories(self) -> None:
        if self.root.is_symlink():
            raise ExportError("Backup repository path must not be a symbolic link")
        try:
            if not self.root.exists():
                self.root.mkdir(mode=0o700)
            if not self.root.is_dir():
                raise ExportError("Backup repository path must be a directory")
            for folder in (self.archives_dir, self.exports_dir):
                if folder.is_symlink():
                    raise ExportError(
                        "Backup repository subfolder must not be a symbolic link"
                    )
                if not folder.exists():
                    folder.mkdir(mode=0o700)
                if not folder.is_dir():
                    raise ExportError(
                        "Backup repository subfolder must be a directory"
                    )
            if self.latest_marker.is_symlink():
                raise ExportError("Latest backup marker must not be a symbolic link")
        except OSError:
            raise ExportError("Backup repository cannot be initialized safely") from None

    def _require_unused_identifier(self, archive_id: str) -> tuple[Path, Path]:
        archive_target = self.archives_dir / f"{archive_id}.tar.gz"
        export_target = self.exports_dir / archive_id
        if (
            archive_target.exists()
            or archive_target.is_symlink()
            or export_target.exists()
            or export_target.is_symlink()
        ):
            raise ExportError("Backup identifier already exists in the repository")
        return archive_target, export_target

    def _promote_latest(self, staging_dir: Path, marker: dict[str, object]) -> None:
        if self.latest_marker.is_symlink():
            raise ExportError("Latest backup marker must not be a symbolic link")
        staging_marker = staging_dir / "latest.json"
        encoded = (json.dumps(marker, sort_keys=True, indent=2) + "\n").encode("utf-8")
        try:
            fd = os.open(staging_marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staging_marker, self.latest_marker)
        except OSError:
            raise ExportError("Latest backup marker could not be updated") from None

    def create_archive(
        self, archive_id: str, records: list[dict[str, object]]
    ) -> dict[str, int | str]:
        """Write an archive in staging, verify integrity and mark it as latest."""
        validate_archive_name(archive_id)
        payload = build_archive_bytes(archive_id, records)
        self._prepare_directories()
        destination, _ = self._require_unused_identifier(archive_id)
        published = False
        completed = False
        try:
            with tempfile.TemporaryDirectory(
                prefix=".staging-", dir=self.root
            ) as staging:
                staging_dir = Path(staging)
                staging_archive = staging_dir / f"{archive_id}.tar.gz"
                try:
                    self.writer.write(payload, staging_archive)
                except ExportError:
                    raise
                except (OSError, RuntimeError, ValueError):
                    raise ExportError(
                        "Backup archive write was interrupted before completion"
                    ) from None
                verified = self.verifier.verify(
                    staging_archive, expected_name=archive_id
                )
                try:
                    published = True
                    os.link(staging_archive, destination)
                except OSError:
                    raise ExportError(
                        "Verified archive could not be published safely"
                    ) from None
                summary: dict[str, int | str] = {
                    "backup": archive_id,
                    "bytes": int(verified["bytes"]),
                    "record_count": int(verified["record_count"]),
                    "sha256": str(verified["sha256"]),
                }
                self._promote_latest(
                    staging_dir,
                    {
                        "backup": archive_id,
                        "bytes": summary["bytes"],
                        "kind": "archive",
                        "record_count": summary["record_count"],
                        "sha256": summary["sha256"],
                    },
                )
            completed = True
            return summary
        finally:
            if not completed and published:
                destination.unlink(missing_ok=True)

    def store_export(
        self,
        client: BackupClient,
        site: str,
        archive_id: str,
        passphrase_file: Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        verification_timeout: int = 300,
    ) -> dict[str, object]:
        """Download and verify a Press export in staging before marking it as latest."""
        validate_archive_name(archive_id)
        self._prepare_directories()
        _, export_destination = self._require_unused_identifier(archive_id)
        published_files: list[Path] = []
        created_folder = False
        completed = False
        try:
            with tempfile.TemporaryDirectory(
                prefix=".staging-", dir=self.root
            ) as staging:
                staging_dir = Path(staging)
                staged_export = staging_dir / archive_id
                parts_summary = client.export(
                    site,
                    archive_id,
                    staged_export,
                    passphrase_file,
                    max_bytes=max_bytes,
                    verification_timeout=verification_timeout,
                )
                try:
                    export_destination.mkdir(mode=0o700)
                    created_folder = True
                    for filename in parts_summary:
                        target_file = export_destination / filename
                        published_files.append(target_file)
                        os.link(staged_export / filename, target_file)
                except OSError:
                    raise ExportError(
                        "Verified export could not be published safely"
                    ) from None
                self._promote_latest(
                    staging_dir,
                    {
                        "backup": archive_id,
                        "kind": "export",
                        "parts": parts_summary,
                        "site": site,
                    },
                )
            completed = True
            return {"backup": archive_id, "parts": parts_summary, "site": site}
        finally:
            if not completed:
                for path in published_files:
                    path.unlink(missing_ok=True)
                if created_folder:
                    with contextlib.suppress(OSError):
                        export_destination.rmdir()

    def open_archive(self, archive_id: str) -> dict[str, object]:
        """Open and verify a specific published archive by identifier."""
        validate_archive_name(archive_id)
        archive_path = self.archives_dir / f"{archive_id}.tar.gz"
        if archive_path.is_symlink() or not archive_path.is_file():
            raise ExportError("Requested backup archive is not available")
        return self.verifier.verify(archive_path, expected_name=archive_id)

    def open_latest(self) -> dict[str, object]:
        """Open and verify the backup currently marked as the latest intact copy."""
        if self.root.is_symlink() or self.latest_marker.is_symlink():
            raise ExportError("Backup repository path must not be a symbolic link")
        if not self.latest_marker.exists():
            raise ExportError("No verified backup is available in the repository")
        raw_marker = read_regular_bytes(self.latest_marker, MAX_JSON_BYTES)
        try:
            marker = json.loads(raw_marker.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ExportError("Latest backup marker is invalid") from None
        if not isinstance(marker, dict):
            raise ExportError("Latest backup marker is invalid")
        archive_id = validate_archive_name(marker.get("backup"))
        kind = marker.get("kind")
        if kind == "archive":
            verified = self.open_archive(archive_id)
            if (
                verified["sha256"] != marker.get("sha256")
                or verified["record_count"] != marker.get("record_count")
                or verified["bytes"] != marker.get("bytes")
            ):
                raise ExportError(
                    "Latest backup archive differs from its verified marker"
                )
            return verified
        if kind == "export":
            site = marker.get("site")
            expected_parts = marker.get("parts")
            export_folder = self.exports_dir / archive_id
            if (
                not isinstance(site, str)
                or not site
                or not isinstance(expected_parts, dict)
                or export_folder.is_symlink()
                or not export_folder.is_dir()
            ):
                raise ExportError("Latest exported backup metadata is invalid")
            verified_parts: dict[str, dict[str, int | str]] = {}
            for part in PARTS:
                filename = f"{part}.gpg"
                recorded = expected_parts.get(filename)
                part_path = export_folder / filename
                if not isinstance(recorded, dict):
                    raise ExportError("Latest exported backup is missing part metadata")
                part_bytes = read_regular_bytes(part_path, self.verifier.max_bytes)
                require_encrypted_header(part_path)
                digest = hashlib.sha256(part_bytes).hexdigest()
                if (
                    len(part_bytes) != recorded.get("bytes")
                    or digest != recorded.get("sha256")
                ):
                    raise ExportError(
                        "Latest exported backup part failed integrity check"
                    )
                verified_parts[filename] = {"bytes": len(part_bytes), "sha256": digest}
            return {"backup": archive_id, "parts": verified_parts, "site": site}
        raise ExportError("Latest backup marker kind is unsupported")

    def list_archives(self) -> list[str]:
        """List published archive identifiers without exposing staging paths."""
        available: set[str] = set()
        if self.archives_dir.is_dir() and not self.archives_dir.is_symlink():
            for entry in self.archives_dir.iterdir():
                if (
                    not entry.is_symlink()
                    and entry.is_file()
                    and entry.name.endswith(".tar.gz")
                ):
                    stem = entry.name[: -len(".tar.gz")]
                    if ARCHIVE_NAME_PATTERN.fullmatch(stem) and ".." not in stem:
                        available.add(stem)
        if self.exports_dir.is_dir() and not self.exports_dir.is_symlink():
            for entry in self.exports_dir.iterdir():
                if (
                    not entry.is_symlink()
                    and entry.is_dir()
                    and ARCHIVE_NAME_PATTERN.fullmatch(entry.name)
                    and ".." not in entry.name
                ):
                    available.add(entry.name)
        return sorted(available)


def main(
    argv: list[str] | None = None,
    *,
    writer: ArchiveWriter | None = None,
    verifier: ArchiveVerifier | None = None,
    opener=None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    policy = commands.add_parser(
        "policy", help="Check a plan and observed recovery-point evidence"
    )
    policy.add_argument("--evidence", type=Path, required=True)
    retention = commands.add_parser(
        "retention", help="Compute the six-calendar-month retention floor"
    )
    retention.add_argument("--archived-at", required=True)
    download = commands.add_parser(
        "download", help="Download and verify a customer's encrypted backup"
    )
    download.add_argument("--press-url", required=True)
    download.add_argument("--storage-origin", action="append", required=True)
    download.add_argument("--credential-file", type=Path, required=True)
    download.add_argument("--passphrase-file", type=Path, required=True)
    download.add_argument("--site", required=True)
    download.add_argument("--backup", required=True)
    destination_group = download.add_mutually_exclusive_group(required=True)
    destination_group.add_argument("--output", type=Path)
    destination_group.add_argument("--repository", type=Path)
    download.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    download.add_argument("--verification-timeout-seconds", type=int, default=300)
    archive_command = commands.add_parser(
        "archive",
        help="Write a verified backup archive in a separate staging path and mark latest",
    )
    archive_command.add_argument("--repository", type=Path, required=True)
    archive_command.add_argument("--backup", required=True)
    archive_command.add_argument("--records", type=Path, required=True)
    latest_command = commands.add_parser(
        "latest", help="Open and verify the latest intact backup from a repository"
    )
    latest_command.add_argument("--repository", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "policy":
            with args.evidence.open("rb") as stream:
                evidence = json.loads(stream.read(MAX_JSON_BYTES + 1))
            check_plan(
                evidence["interval_hours"],
                evidence["completion_hours"],
                evidence["retry_hours"],
            )
            check_recovery_point(
                datetime.fromisoformat(evidence["data_time"]),
                datetime.now(timezone.utc),
                evidence["backup_success"],
                evidence["offsite_complete"],
            )
            summary = {"policy": "pass", "maximum_recovery_point_age_hours": 24}
        elif args.command == "retention":
            summary = {
                "retain_until": retention_until(
                    datetime.fromisoformat(args.archived_at)
                ).isoformat()
            }
        elif args.command == "archive":
            records = json.loads(
                read_regular_bytes(args.records, MAX_JSON_BYTES).decode("utf-8")
            )
            repository = BackupRepository(
                args.repository, writer=writer, verifier=verifier
            )
            summary = repository.create_archive(args.backup, records)
        elif args.command == "latest":
            repository = BackupRepository(
                args.repository, writer=writer, verifier=verifier
            )
            summary = repository.open_latest()
        else:
            client = BackupClient(
                args.press_url,
                args.storage_origin,
                args.credential_file,
                opener=opener,
            )
            if args.repository is not None:
                repository = BackupRepository(
                    args.repository,
                    writer=writer,
                    verifier=verifier or ArchiveVerifier(max_bytes=args.max_bytes),
                )
                summary = repository.store_export(
                    client,
                    args.site,
                    args.backup,
                    args.passphrase_file,
                    max_bytes=args.max_bytes,
                    verification_timeout=args.verification_timeout_seconds,
                )
            else:
                summary = client.export(
                    args.site,
                    args.backup,
                    args.output,
                    args.passphrase_file,
                    max_bytes=args.max_bytes,
                    verification_timeout=args.verification_timeout_seconds,
                )
        print(json.dumps(summary, indent=2))
        return 0
    except ExportError as error:
        print(str(error), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, HTTPException):
        print(
            "Backup operation failed: invalid input or unavailable local file",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
