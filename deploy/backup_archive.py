# SPDX-License-Identifier: MIT
"""Local backup archive format: safe identifiers, bounded reads, writing and verification.

Split out of deploy/backup_export.py (CC-P520). deploy/backup_export.py re-exports every name.
Python 3.11+ standard library only.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import stat
import tarfile
import zlib
from pathlib import Path

DEFAULT_MAX_BYTES = 20 * 1024**3
ARCHIVE_FORMAT = 1
ARCHIVE_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
ARCHIVE_MEMBERS = frozenset({"manifest.json", "records.jsonl"})


class ExportError(Exception):
    """A safe error message containing no credentials or signed URLs."""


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
