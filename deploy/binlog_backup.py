# SPDX-License-Identifier: MIT
"""Continuous encrypted MariaDB binary log shipping, stall alert evaluation and PITR drill.

Provides constructor-injected OOP services for:
- rotating, encrypting and shipping sealed MariaDB binary logs to immutable offsite storage,
- writing and evaluating the `platform_binlog_backup_last_success_timestamp_seconds` metric
  against the `BinlogBackupStalled` rule in `deploy/monitoring/prometheus/alerts.rules.json`,
- running an isolated local point-in-time recovery drill (`cc-p178`) that restores to a target
  timestamp from shipped encrypted binary logs without connecting to any live server.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

DEPLOY = Path(__file__).resolve().parent
REPO_ROOT = DEPLOY.parent
DEFAULT_STACK_PATH = DEPLOY / "compose" / "stack.yaml"
DEFAULT_ALERTS_RULES = DEPLOY / "monitoring" / "prometheus" / "alerts.rules.json"

ALERT_NAME = "BinlogBackupStalled"
METRIC_NAME = "platform_binlog_backup_last_success_timestamp_seconds"
BINLOG_NAME = re.compile(r"mysql-bin\.[0-9]{6}")
ENV_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
SAFE_OBJECT_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
TRIAL_CONTAINER_NAME = re.compile(r"fs-cc-p178-[a-z0-9]+")

SETUP_TRIAL_SQL = (
    "SET time_zone = '+00:00'; "
    "CREATE DATABASE cc_p178_trial; "
    "CREATE TABLE cc_p178_trial.note ("
    "id INT AUTO_INCREMENT PRIMARY KEY, "
    "body VARCHAR(128) NOT NULL, "
    "recorded_at DATETIME NOT NULL"
    ");"
)
ROTATE_AND_LIST_SQL = "FLUSH BINARY LOGS; SHOW BINARY LOGS;"
LIST_RECORDS_SQL = "SELECT body FROM cc_p178_trial.note ORDER BY id;"
DROP_TRIAL_SQL = "DROP DATABASE cc_p178_trial;"
CURRENT_EPOCH_SQL = "SELECT UNIX_TIMESTAMP();"

STORE_KEY_SCRIPT = 'umask 077; cat > /root/.trial-key'
DUMP_BASE_SCRIPT = (
    'mariadb-dump --single-transaction --master-data=2 --databases cc_p178_trial > /root/base.sql && '
    'head -c 65536 /root/base.sql | grep -m1 MASTER_LOG_FILE'
)
WRITE_RECORD_SCRIPT = (
    'epoch="$1"; hex_body="$2"; '
    "printf \"SET time_zone = '+00:00'; SET TIMESTAMP = %s; "
    "INSERT INTO cc_p178_trial.note (body, recorded_at) "
    "VALUES (CONVERT(UNHEX('%s') USING utf8mb4), FROM_UNIXTIME(UNIX_TIMESTAMP()));\\n\" "
    '"$epoch" "$hex_body" | mariadb'
)
READ_BINLOG_SCRIPT = 'base64 -- "/var/lib/mysql/$1"'
PREPARE_REPLAY_DIR_SCRIPT = 'rm -rf /root/replayed-binlogs && mkdir -m 0700 /root/replayed-binlogs'
WRITE_REPLAY_BINLOG_SCRIPT = 'umask 077; base64 -d > "/root/replayed-binlogs/$1"'
RESTORE_AND_REPLAY_SCRIPT = (
    'start="$1"; stop="$2"; shift 2; '
    'mariadb < /root/base.sql && '
    'cd /root/replayed-binlogs && '
    'TZ=UTC mariadb-binlog --start-position="$start" --stop-datetime="$stop" "$@" > /root/replay.sql && '
    'mariadb < /root/replay.sql'
)
GPG_ENCRYPT_SCRIPT = (
    "set -eu; "
    'home="$(mktemp -d /root/gpg.XXXXXX)"; '
    "trap 'rm -rf \"$home\"' EXIT; "
    'chmod 700 "$home"; '
    "base64 -d | gpg --no-options --no-autostart --no-symkey-cache --s2k-count 65536 "
    '--homedir "$home" --batch --no-tty --pinentry-mode loopback '
    "--passphrase-file /root/.trial-key --symmetric | base64"
)
GPG_DECRYPT_SCRIPT = (
    "set -eu; "
    'home="$(mktemp -d /root/gpg.XXXXXX)"; '
    "trap 'rm -rf \"$home\"' EXIT; "
    'chmod 700 "$home"; '
    "base64 -d | gpg --no-options --no-autostart --no-symkey-cache "
    '--homedir "$home" --batch --no-tty --pinentry-mode loopback '
    "--passphrase-file /root/.trial-key --decrypt | base64"
)


class BinlogBackupError(Exception):
    """Raised when binary log shipping, verification, alert parsing or recovery fails."""


class BinlogDatabase(Protocol):
    def rotate_and_list_logs(self) -> list[str]: ...
    def read_binary_log(self, log_name: str) -> bytes: ...


class TrialDatabase(BinlogDatabase, Protocol):
    def current_time(self) -> datetime: ...
    def setup_trial_schema(self) -> None: ...
    def capture_logical_dump(self) -> tuple[str, int]: ...
    def write_record(self, body: str, recorded_at: datetime) -> None: ...
    def drop_database(self) -> None: ...
    def restore_and_replay_until(
        self,
        *,
        start_pos: int,
        stop_datetime: datetime,
        binary_logs: list[tuple[str, bytes]],
    ) -> None: ...
    def list_records(self) -> list[str]: ...


class BinlogEncryptor(Protocol):
    def encrypt(self, plaintext: bytes) -> bytes: ...
    def decrypt(self, ciphertext: bytes) -> bytes: ...


class OffsiteStorage(Protocol):
    def upload_immutable(self, remote_path: str, payload: bytes) -> None: ...
    def verify(self, remote_path: str, expected_payload: bytes) -> None: ...
    def download(self, remote_path: str) -> bytes: ...
    def list_objects(self, prefix: str) -> list[str]: ...


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def require_aware_utc(moment: datetime) -> datetime:
    if not isinstance(moment, datetime) or moment.utcoffset() is None:
        raise BinlogBackupError("Timestamps must carry an explicit timezone")
    return moment.astimezone(timezone.utc)


def parse_iso_utc(text: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise BinlogBackupError("Invalid ISO-8601 timestamp") from error
    return require_aware_utc(parsed)


def validate_env_name(env: str) -> str:
    if not isinstance(env, str) or not ENV_NAME.fullmatch(env):
        raise BinlogBackupError("Invalid environment identifier")
    return env


def validate_binlog_name(name: str) -> str:
    if not isinstance(name, str) or not BINLOG_NAME.fullmatch(name):
        raise BinlogBackupError(f"Unexpected binary log file name: {name!r}")
    return name


def require_encrypted_openpgp_header(payload: bytes) -> None:
    """Require a binary RFC 4880 public-key or symmetric session-key packet header."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) < 2:
        raise BinlogBackupError("Encrypted binary log payload is empty")
    first = payload[0]
    if not first & 0x80:
        raise BinlogBackupError("Binary log artifact is not a binary OpenPGP packet")
    tag = first & 0x3F if first & 0x40 else (first >> 2) & 0x0F
    if tag not in (1, 3):
        raise BinlogBackupError("Binary log artifact does not start with an OpenPGP key packet")


def stack_binlog_settings(stack_path: Path = DEFAULT_STACK_PATH) -> dict[str, object]:
    """Read the `tenant-db` image and MariaDB command flags from `deploy/compose/stack.yaml`."""
    text = Path(stack_path).read_text(encoding="utf-8")
    services_match = re.search(r"(?ms)^services:\n(.*?)(?=^\S|\Z)", text)
    if not services_match:
        raise BinlogBackupError("Compose file has no services section")
    block_match = re.search(
        r"(?ms)^  tenant-db:(?: &[-a-z]+)?\n(.*?)(?=^  [a-z#]|\Z)",
        services_match.group(1),
    )
    if not block_match:
        raise BinlogBackupError("Compose file defines no tenant-db service")
    block = block_match.group(1)
    image_match = re.search(r"(?m)^    image:\s*(\S+)\s*$", block)
    if not image_match:
        raise BinlogBackupError("tenant-db service defines no image")

    flags: list[str] = []
    inline_cmd = re.search(r"(?m)^    command:\s*\[(.*?)\]\s*$", block)
    if inline_cmd:
        for raw_item in inline_cmd.group(1).split(","):
            cleaned = raw_item.strip().strip("\"'")
            if cleaned:
                flags.append(cleaned)
    else:
        list_cmd = re.search(r"(?ms)^    command:\s*\n((?:      -\s*[^\n]+\n?)+)", block)
        if list_cmd:
            for line in list_cmd.group(1).splitlines():
                item_match = re.match(r"^\s*-\s*(.+?)\s*$", line)
                if item_match:
                    flags.append(item_match.group(1).strip().strip("\"'"))

    if not any(flag == "--log-bin" or flag.startswith("--log-bin=") for flag in flags):
        raise BinlogBackupError("tenant-db has binary logging disabled in stack.yaml")
    return {"image": image_match.group(1), "command": flags}


def _validate_relative_key(remote_path: str) -> tuple[str, ...]:
    if not isinstance(remote_path, str) or not remote_path or remote_path.startswith("/"):
        raise BinlogBackupError("Offsite object path must be relative")
    parts = tuple(remote_path.split("/"))
    if any(not SAFE_OBJECT_PART.fullmatch(part) or ".." in part for part in parts):
        raise BinlogBackupError(f"Unsafe offsite object path: {remote_path!r}")
    return parts


class LocalOffsiteStorage:
    """File-backed stand-in / local offsite object store enforcing immutable writes and verification."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def _prepare_parent(self, parts: tuple[str, ...]) -> Path:
        if self._root.is_symlink():
            raise BinlogBackupError("Offsite storage root must not be a symbolic link")
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        current = self._root
        for directory_name in parts[:-1]:
            current = current / directory_name
            if current.is_symlink():
                raise BinlogBackupError("Offsite storage subfolder must not be a symbolic link")
            current.mkdir(mode=0o700, exist_ok=True)
        target = current / parts[-1]
        if target.is_symlink():
            raise BinlogBackupError("Offsite storage object must not be a symbolic link")
        return target

    def upload_immutable(self, remote_path: str, payload: bytes) -> None:
        parts = _validate_relative_key(remote_path)
        target = self._prepare_parent(parts)
        if target.exists():
            raise BinlogBackupError(f"Immutable offsite object already exists: {remote_path}")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as error:
            raise BinlogBackupError("Offsite upload failed") from error

    def download(self, remote_path: str) -> bytes:
        parts = _validate_relative_key(remote_path)
        target = self._root.joinpath(*parts)
        try:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode):
                    raise BinlogBackupError("Offsite object is not a regular file")
                return stream.read()
        except OSError as error:
            raise BinlogBackupError(f"Offsite object cannot be read: {remote_path}") from error

    def verify(self, remote_path: str, expected_payload: bytes) -> None:
        downloaded = self.download(remote_path)
        expected_digest = hashlib.sha256(expected_payload).hexdigest()
        actual_digest = hashlib.sha256(downloaded).hexdigest()
        if len(downloaded) != len(expected_payload) or actual_digest != expected_digest:
            raise BinlogBackupError(f"Offsite verification mismatch for {remote_path}")

    def list_objects(self, prefix: str) -> list[str]:
        parts = _validate_relative_key(prefix)
        folder = self._root.joinpath(*parts)
        if not folder.exists():
            return []
        if folder.is_symlink() or not folder.is_dir():
            raise BinlogBackupError("Offsite prefix is not a directory")
        found: list[str] = []
        for entry in sorted(folder.iterdir()):
            if entry.is_file() and not entry.is_symlink():
                found.append("/".join((*parts, entry.name)))
        return found


class BinlogShipper:
    """Rotate, encrypt, upload and verify sealed MariaDB binary logs and update Prometheus metrics."""

    def __init__(
        self,
        database: BinlogDatabase,
        encryptor: BinlogEncryptor,
        storage: OffsiteStorage,
        state_dir: Path,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._encryptor = encryptor
        self._storage = storage
        self._state_dir = Path(state_dir)
        self._clock = clock

    def _prepare_state_dir(self) -> None:
        if self._state_dir.is_symlink():
            raise BinlogBackupError("Binlog state path must not be a symbolic link")
        self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _state_path(self, env: str) -> Path:
        return self._state_dir / f"{env}-state.json"

    def metric_path(self, env: str) -> Path:
        validate_env_name(env)
        return self._state_dir / f"{env}.prom"

    def _load_state(self, env: str) -> dict[str, object]:
        path = self._state_path(env)
        if not path.exists():
            return {"env": env, "shipped": {}}
        if path.is_symlink():
            raise BinlogBackupError("State file must not be a symbolic link")
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise BinlogBackupError("Binlog state file is unreadable") from error
        if not isinstance(loaded, dict) or not isinstance(loaded.get("shipped"), dict):
            raise BinlogBackupError("Binlog state file has an invalid structure")
        return loaded

    def _atomic_write(self, destination: Path, content: bytes, mode: int = 0o600) -> None:
        if destination.is_symlink():
            raise BinlogBackupError("Destination file must not be a symbolic link")
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=self._state_dir,
            prefix=".next-",
            delete=False,
        ) as handle:
            staging_path = Path(handle.name)
            try:
                os.chmod(staging_path, mode)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                staging_path.unlink(missing_ok=True)
                raise
        try:
            os.replace(staging_path, destination)
        except BaseException:
            staging_path.unlink(missing_ok=True)
            raise

    def ship(self, env: str) -> dict[str, object]:
        validate_env_name(env)
        self._prepare_state_dir()
        logs = [
            validate_binlog_name(log_entry)
            for log_entry in self._database.rotate_and_list_logs()
        ]
        if len(logs) < 2:
            raise BinlogBackupError("Database reported no sealed binary log after rotation")

        sealed_logs = logs[:-1]
        active_log = logs[-1]
        state = self._load_state(env)
        already_shipped: dict[str, object] = dict(state["shipped"])  # type: ignore[arg-type]

        newly_shipped: list[str] = []
        skipped_logs: list[str] = []
        for log_name in sealed_logs:
            if log_name in already_shipped:
                skipped_logs.append(log_name)
                continue
            raw_bytes = self._database.read_binary_log(log_name)
            if not raw_bytes:
                raise BinlogBackupError(f"Binary log {log_name} is empty")
            ciphertext = self._encryptor.encrypt(raw_bytes)
            require_encrypted_openpgp_header(ciphertext)
            if ciphertext == raw_bytes:
                raise BinlogBackupError("Encrypted binary log must not equal plaintext")
            remote_key = f"{env}/binlog/{log_name}.gpg"
            self._storage.upload_immutable(remote_key, ciphertext)
            self._storage.verify(remote_key, ciphertext)
            already_shipped[log_name] = {
                "remote_key": remote_key,
                "bytes": len(ciphertext),
                "sha256": hashlib.sha256(ciphertext).hexdigest(),
            }
            newly_shipped.append(log_name)

        completed_at = require_aware_utc(self._clock())
        epoch_seconds = int(completed_at.timestamp())
        next_state = {
            "env": env,
            "active_log": active_log,
            "last_success_timestamp_seconds": epoch_seconds,
            "shipped": already_shipped,
        }
        self._atomic_write(
            self._state_path(env),
            (json.dumps(next_state, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            mode=0o600,
        )
        metric_file = self.metric_path(env)
        metric_body = (
            f"# HELP {METRIC_NAME} Unix timestamp of the last verified offsite MariaDB binary log copy.\n"
            f"# TYPE {METRIC_NAME} gauge\n"
            f'{METRIC_NAME}{{env="{env}"}} {epoch_seconds}\n'
        ).encode("utf-8")
        self._atomic_write(metric_file, metric_body, mode=0o644)
        return {
            "env": env,
            "shipped_logs": newly_shipped,
            "skipped_logs": skipped_logs,
            "active_log": active_log,
            "last_success_timestamp_seconds": epoch_seconds,
            "metric_file": str(metric_file),
        }


class BinlogAlertEvaluator:
    """Evaluate the `BinlogBackupStalled` rule from `alerts.rules.json` using an injected clock."""

    EXPR_PATTERN = re.compile(
        r"^\s*time\(\)\s*-\s*([a-zA-Z_:][a-zA-Z0-9_:]*)\s*>\s*(\d+(?:\s*\*\s*\d+)?)\s*$"
    )

    def __init__(
        self,
        rules_path: Path = DEFAULT_ALERTS_RULES,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._rules_path = Path(rules_path)
        self._clock = clock
        self._rule = self._load_rule()

    def _load_rule(self) -> dict[str, object]:
        try:
            document = json.loads(self._rules_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise BinlogBackupError("Cannot load Prometheus alert rules") from error
        for group in document.get("groups", []):
            for rule in group.get("rules", []):
                if rule.get("alert") == ALERT_NAME:
                    expr = str(rule.get("expr", ""))
                    match = self.EXPR_PATTERN.fullmatch(expr)
                    if not match:
                        raise BinlogBackupError(f"Unsupported {ALERT_NAME} expression: {expr!r}")
                    metric = match.group(1)
                    factors = [int(part.strip()) for part in match.group(2).split("*")]
                    threshold = 1
                    for factor in factors:
                        threshold *= factor
                    annotations = dict(rule.get("annotations") or {})
                    labels = dict(rule.get("labels") or {})
                    return {
                        "alert": ALERT_NAME,
                        "metric": metric,
                        "threshold_seconds": threshold,
                        "severity": str(labels.get("severity", "critical")),
                        "summary": str(annotations.get("summary", "")),
                        "description": str(annotations.get("description", "")),
                        "runbook_url": str(annotations.get("runbook_url", "")),
                    }
        raise BinlogBackupError(f"Alert rule {ALERT_NAME} is missing from {self._rules_path}")

    def evaluate_timestamp(
        self, last_success_timestamp: int | float | None, *, env: str
    ) -> dict[str, object]:
        validate_env_name(env)
        now_epoch = int(require_aware_utc(self._clock()).timestamp())
        threshold = int(self._rule["threshold_seconds"])  # type: ignore[arg-type]
        if last_success_timestamp is None:
            age_seconds: int | None = None
            firing = True
        else:
            age_seconds = int(now_epoch - int(last_success_timestamp))
            firing = age_seconds > threshold
        summary = str(self._rule["summary"]).replace("{{ $labels.env }}", env)
        return {
            "alert": self._rule["alert"],
            "env": env,
            "firing": firing,
            "severity": self._rule["severity"],
            "metric": self._rule["metric"],
            "threshold_seconds": threshold,
            "last_success_timestamp_seconds": (
                None if last_success_timestamp is None else int(last_success_timestamp)
            ),
            "evaluated_at_seconds": now_epoch,
            "age_seconds": age_seconds,
            "summary": summary,
            "description": self._rule["description"],
            "runbook_url": self._rule["runbook_url"],
        }

    def evaluate_metric_file(self, metric_file: Path, *, env: str) -> dict[str, object]:
        validate_env_name(env)
        metric_name = str(self._rule["metric"])
        path = Path(metric_file)
        if not path.is_file() or path.is_symlink():
            return self.evaluate_timestamp(None, env=env)
        pattern = re.compile(
            rf'^{re.escape(metric_name)}\{{env="{re.escape(env)}"\}}\s+(-?\d+(?:\.\d+)?)\s*$'
        )
        found_timestamp: float | None = None
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            matched = pattern.fullmatch(stripped)
            if matched:
                found_timestamp = float(matched.group(1))
        return self.evaluate_timestamp(found_timestamp, env=env)


class ContainerGpgEncryptor:
    """Real GnuPG encryptor running inside an isolated `--network=none` local trial container."""

    def __init__(
        self,
        docker_runner: Callable[..., str],
        container_id_getter: Callable[[], str],
    ) -> None:
        self._docker = docker_runner
        self._container_id = container_id_getter

    def encrypt(self, plaintext: bytes) -> bytes:
        encoded = base64.b64encode(plaintext).decode("ascii")
        out = self._docker(
            ["exec", "-i", self._container_id(), "sh", "-c", GPG_ENCRYPT_SCRIPT],
            stdin=encoded,
        )
        ciphertext = base64.b64decode(out)
        require_encrypted_openpgp_header(ciphertext)
        return ciphertext

    def decrypt(self, ciphertext: bytes) -> bytes:
        require_encrypted_openpgp_header(ciphertext)
        encoded = base64.b64encode(ciphertext).decode("ascii")
        out = self._docker(
            ["exec", "-i", self._container_id(), "sh", "-c", GPG_DECRYPT_SCRIPT],
            stdin=encoded,
        )
        return base64.b64decode(out)


class DockerMariaDbTrialDatabase:
    """Throwaway local MariaDB 11.8 container (`--network=none`) configured from `stack.yaml`."""

    READY_ATTEMPTS = 90

    def __init__(
        self,
        docker_runner: Callable[..., str],
        *,
        stack_path: Path = DEFAULT_STACK_PATH,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._docker = docker_runner
        self._stack = stack_binlog_settings(stack_path)
        self._sleep = sleep
        self._container_id: str | None = None
        self._container_name = f"fs-cc-p178-{secrets.token_hex(4)}"

    @property
    def container_name(self) -> str:
        return self._container_name

    def container_id(self) -> str:
        if not self._container_id:
            raise BinlogBackupError("Trial database container has not started")
        return self._container_id

    def start(self) -> str:
        if not TRIAL_CONTAINER_NAME.fullmatch(self._container_name):
            raise BinlogBackupError("Invalid trial container name")
        image = str(self._stack["image"])
        flags = list(self._stack["command"])  # type: ignore[arg-type]
        started = self._docker(
            [
                "run",
                "-d",
                "--name",
                self._container_name,
                "--network=none",
                "-e",
                "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1",
                image,
                *flags,
            ]
        ).strip()
        if not CONTAINER_ID.fullmatch(started):
            raise BinlogBackupError("docker run returned no container id")
        self._container_id = started
        for attempt in range(self.READY_ATTEMPTS):
            try:
                self._docker(
                    ["exec", started, "healthcheck.sh", "--connect", "--innodb_initialized"]
                )
                break
            except Exception as error:
                if attempt == self.READY_ATTEMPTS - 1:
                    raise BinlogBackupError(f"Trial database failed healthcheck: {error}") from error
                self._sleep(1.0)
        ephemeral_material = secrets.token_urlsafe(32) + "\n"
        self._docker(
            ["exec", "-i", started, "sh", "-c", STORE_KEY_SCRIPT],
            stdin=ephemeral_material,
        )
        return started

    def close(self) -> None:
        if self._container_id:
            cid = self._container_id
            self._container_id = None
            self._docker(["rm", "-f", "-v", cid])

    def __enter__(self) -> DockerMariaDbTrialDatabase:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _sql(self, query: str) -> str:
        return self._docker(
            ["exec", "-i", self.container_id(), "mariadb", "-N", "-B"],
            stdin=query,
        )

    def _shell(self, script: str, *params: str, stdin: str | None = None) -> str:
        args = ["exec"]
        if stdin is not None:
            args.append("-i")
        args.extend([self.container_id(), "sh", "-c", script, "sh", *params])
        return self._docker(args, stdin=stdin)

    def current_time(self) -> datetime:
        epoch_text = self._sql(CURRENT_EPOCH_SQL).strip()
        if not epoch_text.isdigit():
            raise BinlogBackupError("Could not read current database timestamp")
        return datetime.fromtimestamp(int(epoch_text), tz=timezone.utc)

    def setup_trial_schema(self) -> None:
        self._sql(SETUP_TRIAL_SQL)

    def capture_logical_dump(self) -> tuple[str, int]:
        header = self._shell(DUMP_BASE_SCRIPT)
        matched = re.search(r"MASTER_LOG_FILE='([^']+)',\s*MASTER_LOG_POS=(\d+)", header)
        if not matched:
            raise BinlogBackupError("Base backup header contains no binary log coordinates")
        return validate_binlog_name(matched.group(1)), int(matched.group(2))

    def write_record(self, body: str, recorded_at: datetime) -> None:
        if not isinstance(body, str) or not body or len(body) > 96:
            raise BinlogBackupError("Record body must be a non-empty string up to 96 chars")
        stamp = require_aware_utc(recorded_at)
        epoch = str(int(stamp.timestamp()))
        hex_body = body.encode("utf-8").hex()
        self._shell(WRITE_RECORD_SCRIPT, epoch, hex_body)

    def rotate_and_list_logs(self) -> list[str]:
        output = self._sql(ROTATE_AND_LIST_SQL)
        return [
            validate_binlog_name(line.split()[0])
            for line in output.splitlines()
            if line.strip()
        ]

    def read_binary_log(self, log_name: str) -> bytes:
        validate_binlog_name(log_name)
        b64_output = self._shell(READ_BINLOG_SCRIPT, log_name)
        return base64.b64decode(b64_output)

    def drop_database(self) -> None:
        self._sql(DROP_TRIAL_SQL)

    def restore_and_replay_until(
        self,
        *,
        start_pos: int,
        stop_datetime: datetime,
        binary_logs: list[tuple[str, bytes]],
    ) -> None:
        if type(start_pos) is not int or start_pos < 4:
            raise BinlogBackupError("Invalid binary log start position")
        if not binary_logs:
            raise BinlogBackupError("At least one binary log is required for replay")
        cutoff = require_aware_utc(stop_datetime).strftime("%Y-%m-%d %H:%M:%S")
        self._shell(PREPARE_REPLAY_DIR_SCRIPT)
        names: list[str] = []
        for log_name, raw_bytes in binary_logs:
            validate_binlog_name(log_name)
            encoded = base64.b64encode(raw_bytes).decode("ascii")
            self._shell(WRITE_REPLAY_BINLOG_SCRIPT, log_name, stdin=encoded)
            names.append(log_name)
        self._shell(RESTORE_AND_REPLAY_SCRIPT, str(start_pos), cutoff, *names)

    def list_records(self) -> list[str]:
        output = self._sql(LIST_RECORDS_SQL)
        return [line.strip() for line in output.splitlines() if line.strip()]


class PointInTimeRecoveryDrill:
    """Test point-in-time recovery to a target hour from encrypted offsite MariaDB binary logs."""

    def __init__(
        self,
        database: TrialDatabase,
        shipper: BinlogShipper,
        encryptor: BinlogEncryptor,
        storage: OffsiteStorage,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._database = database
        self._shipper = shipper
        self._encryptor = encryptor
        self._storage = storage
        self._clock = clock

    def run(
        self,
        *,
        env: str = "cc-p178",
        before_time: datetime | None = None,
        target_time: datetime | None = None,
        after_time: datetime | None = None,
        before_record: str = "before-target-hour",
        after_record: str = "after-target-hour",
    ) -> dict[str, object]:
        validate_env_name(env)
        if before_record == after_record:
            raise BinlogBackupError("Before and after records must be distinct")

        db_now = require_aware_utc(self._database.current_time())
        if target_time is None:
            next_hour = (db_now + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
            resolved_target = next_hour
        else:
            resolved_target = require_aware_utc(target_time)
        resolved_before = (
            require_aware_utc(before_time)
            if before_time is not None
            else resolved_target - timedelta(minutes=45)
        )
        resolved_after = (
            require_aware_utc(after_time)
            if after_time is not None
            else resolved_target + timedelta(minutes=45)
        )
        if not (resolved_before < resolved_target < resolved_after):
            raise BinlogBackupError("Timestamps must satisfy before_time < target_time < after_time")

        self._database.setup_trial_schema()
        backup_file, backup_pos = self._database.capture_logical_dump()

        self._database.write_record(before_record, resolved_before)
        first_ship = self._shipper.ship(env)

        self._database.write_record(after_record, resolved_after)
        second_ship = self._shipper.ship(env)

        records_before_loss = self._database.list_records()
        self._database.drop_database()

        object_keys = self._storage.list_objects(f"{env}/binlog")
        available: dict[str, str] = {}
        for key in object_keys:
            filename = key.rsplit("/", 1)[-1]
            if filename.endswith(".gpg"):
                log_name = validate_binlog_name(filename[: -len(".gpg")])
                available[log_name] = key

        ordered_names = sorted(name for name in available if name >= backup_file)
        if not ordered_names or ordered_names[0] != backup_file:
            raise BinlogBackupError("Logical backup binary log is missing from offsite storage")

        decrypted_logs: list[tuple[str, bytes]] = []
        for log_name in ordered_names:
            ciphertext = self._storage.download(available[log_name])
            require_encrypted_openpgp_header(ciphertext)
            plaintext = self._encryptor.decrypt(ciphertext)
            decrypted_logs.append((log_name, plaintext))

        self._database.restore_and_replay_until(
            start_pos=backup_pos,
            stop_datetime=resolved_target,
            binary_logs=decrypted_logs,
        )
        restored_records = self._database.list_records()
        passed = (
            records_before_loss == [before_record, after_record]
            and restored_records == [before_record]
        )
        return {
            "requirement": "CC-P178",
            "env": env,
            "status": "pass" if passed else "fail",
            "started_at": require_aware_utc(self._clock()).isoformat(timespec="seconds"),
            "base_position": f"{backup_file}:{backup_pos}",
            "before_time": resolved_before.isoformat(timespec="seconds"),
            "target_time": resolved_target.isoformat(timespec="seconds"),
            "after_time": resolved_after.isoformat(timespec="seconds"),
            "shipped_batches": [first_ship["shipped_logs"], second_ship["shipped_logs"]],
            "offsite_objects": object_keys,
            "records_before_loss": records_before_loss,
            "restored_records": restored_records,
            "metric_file": second_ship["metric_file"],
        }


def _load_local_docker_cli(profile: str) -> Callable[..., str]:
    drill_module_path = REPO_ROOT / "dev" / "binlog_drill.py"
    spec = importlib.util.spec_from_file_location("dev_binlog_drill", drill_module_path)
    if spec is None or spec.loader is None:
        raise BinlogBackupError("Cannot load dev/binlog_drill.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def runner(args: list[str], stdin: str | None = None) -> str:
        try:
            return module.docker_cli(args, stdin=stdin, profile=profile)
        except Exception as error:
            raise BinlogBackupError(str(error)) from error

    return runner


def _write_json_result(path: Path | None, report: dict[str, object]) -> None:
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if path is not None:
        Path(path).write_text(encoded, encoding="utf-8")
    else:
        sys.stdout.write(encoded)


def main(
    argv: list[str] | None = None,
    *,
    clock: Callable[[], datetime] = _utc_now,
    drill_service: PointInTimeRecoveryDrill | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subcommands = parser.add_subparsers(dest="command", required=True)

    drill_cmd = subcommands.add_parser("drill", help="run local point-in-time recovery trial")
    drill_cmd.add_argument("--env", default="cc-p178")
    drill_cmd.add_argument(
        "--profile",
        choices=("factory", "default"),
        default=os.environ.get("FS_COLIMA_PROFILE", "factory"),
    )
    drill_cmd.add_argument("--before-time")
    drill_cmd.add_argument("--target-time")
    drill_cmd.add_argument("--after-time")
    drill_cmd.add_argument("--before-record", default="before-target-hour")
    drill_cmd.add_argument("--after-record", default="after-target-hour")
    drill_cmd.add_argument("--result", type=Path)

    alert_cmd = subcommands.add_parser(
        "check-alert", help="evaluate BinlogBackupStalled rule against a metric file"
    )
    alert_cmd.add_argument("--env", required=True)
    alert_cmd.add_argument("--metric-file", type=Path, required=True)
    alert_cmd.add_argument("--rules", type=Path, default=DEFAULT_ALERTS_RULES)
    alert_cmd.add_argument("--result", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "check-alert":
            evaluator = BinlogAlertEvaluator(rules_path=args.rules, clock=clock)
            evaluation = evaluator.evaluate_metric_file(args.metric_file, env=args.env)
            _write_json_result(args.result, evaluation)
            return 1 if evaluation["firing"] else 0

        before_dt = parse_iso_utc(args.before_time) if args.before_time else None
        target_dt = parse_iso_utc(args.target_time) if args.target_time else None
        after_dt = parse_iso_utc(args.after_time) if args.after_time else None

        if drill_service is not None:
            report = drill_service.run(
                env=args.env,
                before_time=before_dt,
                target_time=target_dt,
                after_time=after_dt,
                before_record=args.before_record,
                after_record=args.after_record,
            )
            _write_json_result(args.result, report)
            return 0 if report["status"] == "pass" else 1

        docker_runner = _load_local_docker_cli(args.profile)
        with (
            tempfile.TemporaryDirectory(prefix="cc-p178-trial-") as workspace,
            DockerMariaDbTrialDatabase(docker_runner) as trial_db,
        ):
            workspace_root = Path(workspace)
            storage = LocalOffsiteStorage(workspace_root / "offsite")
            encryptor = ContainerGpgEncryptor(docker_runner, trial_db.container_id)
            shipper = BinlogShipper(
                database=trial_db,
                encryptor=encryptor,
                storage=storage,
                state_dir=workspace_root / "state",
                clock=clock,
            )
            live_drill = PointInTimeRecoveryDrill(
                database=trial_db,
                shipper=shipper,
                encryptor=encryptor,
                storage=storage,
                clock=clock,
            )
            report = live_drill.run(
                env=args.env,
                before_time=before_dt,
                target_time=target_dt,
                after_time=after_dt,
                before_record=args.before_record,
                after_record=args.after_record,
            )
            report["container"] = trial_db.container_name
            _write_json_result(args.result, report)
            return 0 if report["status"] == "pass" else 1
    except BinlogBackupError as error:
        failure = {"requirement": "CC-P178", "status": "fail", "error": str(error)}
        with contextlib.suppress(OSError):
            _write_json_result(getattr(args, "result", None), failure)
        print(f"binlog_backup: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
