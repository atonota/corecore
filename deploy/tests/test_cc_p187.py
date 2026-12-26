# SPDX-License-Identifier: MIT
"""CC-P187: replay the account deletion ledger when an older backup is restored.

Acceptance criteria:
- CC-P187-A: take a backup, delete an account afterwards, then restore the older backup.
  The deleted account is deleted again before maintenance mode turns off. When the local
  ledger is missing (disaster recovery), restore fetches and decrypts the newest offsite copy.
- CC-P187-B: with an empty deletion ledger, restore completes normally as before.
- CC-P187-C: when replaying deletions fails, restore fails and maintenance mode stays on.

Scope exclusions:
- No personal data (email or person name) is added to the deletion ledger.
- No scheduled job or timer is configured.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

DEPLOY = Path(__file__).resolve().parents[1]
REPO_ROOT = DEPLOY.parent
REMOTE = DEPLOY / "remote"
RUNBOOKS = DEPLOY / "runbooks"
sys.dont_write_bytecode = True
for import_dir in (
    DEPLOY,
    REMOTE,
    DEPLOY / "tests",
    REPO_ROOT / "identity" / "identity_sync",
    REPO_ROOT / "libs" / "oidc_verify",
):
    if str(import_dir) not in sys.path:
        sys.path.insert(0, str(import_dir))

from identity_sync.app import build_app  # noqa: E402
from identity_sync.auth import TokenRejected  # noqa: E402
from identity_sync.config import Settings  # noqa: E402
from identity_sync.mapping import Tenant  # noqa: E402
from identity_sync.server import make_server  # noqa: E402

import release  # noqa: E402
import test_cc_p176  # noqa: E402
import test_remote  # noqa: E402
import test_settings  # noqa: E402

REALM_NAME = "platform"
REALM_ID = "11111111-1111-4111-8111-000000000001"
ORG_ALPHA_ID = "22222222-2222-4222-8222-222222222222"
TEAM_ALPHA = "company-a"
EARLY_ACCOUNT_ID = "11111111-1111-4111-8111-111111111111"
POST_BACKUP_ACCOUNT_ID = "44444444-4444-4444-8444-444444444444"
ACTIVE_ACCOUNT_ID = "77777777-7777-4777-8777-777777777777"
ADMIN_SCOPE = "admin-api kc-admin-api"
WEBHOOK_KEY = "-".join(("synthetic", "webhook", "signing", "material"))
DIGEST_SECRET = "-".join(("synthetic", "digest", "signing", "material"))


class StandInIdentityTargets:
    """Loopback HTTP server representing Keycloak, Press and the tenant site during backup/restore."""

    def __init__(self, state_file: Path, client_tokens: dict[str, str]) -> None:
        self._state_file = state_file
        self._client_tokens = dict(client_tokens)
        self._lock = threading.Lock()
        self.issued_bearers: dict[str, str] = {}
        self.deletion_writes_since_mark = 0
        self.replayed_subjects: list[str] = []
        self.maintenance_modes_during_tenant_anonymize: list[str] = []
        self.fail_tenant_anonymize = False
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._build_handler())
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}"

    @property
    def keycloak_url(self) -> str:
        return f"{self.base_url}/keycloak"

    @property
    def press_url(self) -> str:
        return f"{self.base_url}/press"

    @property
    def tenant_url(self) -> str:
        return f"{self.base_url}/tenant"

    @property
    def issuer(self) -> str:
        return f"{self.keycloak_url}/realms/{REALM_NAME}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    def read_state(self) -> dict[str, object]:
        with self._lock:
            return json.loads(self._state_file.read_text(encoding="utf-8"))

    def write_state(self, state: dict[str, object]) -> None:
        with self._lock:
            self._write_unlocked(state)

    def _write_unlocked(self, state: dict[str, object]) -> None:
        temporary_path = self._state_file.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        temporary_path.replace(self._state_file)

    def seed_account(self, subject: str, email: str, first_name: str, last_name: str) -> None:
        with self._lock:
            state = json.loads(self._state_file.read_text(encoding="utf-8"))
            state["keycloak_users"][subject] = {
                "id": subject,
                "username": email,
                "email": email,
                "emailVerified": True,
                "enabled": True,
                "firstName": first_name,
                "lastName": last_name,
                "organizations": [{"id": ORG_ALPHA_ID, "name": TEAM_ALPHA, "alias": TEAM_ALPHA}],
            }
            state["press_users"][subject] = {"email": email, "enabled": True, "anonymized": False, "member": True}
            state["tenant_users"][subject] = {
                "email": email,
                "enabled": True,
                "anonymized": False,
                "installations": 1,
            }
            self._write_unlocked(state)

    def mark_writes(self) -> None:
        with self._lock:
            self.deletion_writes_since_mark = 0
            self.replayed_subjects.clear()
            self.maintenance_modes_during_tenant_anonymize.clear()

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        targets = self

        class TargetHandler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *_args: object) -> None:
                return

            def _read_body(self) -> bytes:
                length = int(self.headers.get("Content-Length", "0"))
                return self.rfile.read(length) if length > 0 else b""

            def _reply(self, status_code: int, payload: object | None = None) -> None:
                encoded = b"" if payload is None else json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                if encoded:
                    self.wfile.write(encoded)

            def do_GET(self) -> None:
                parsed = urlsplit(self.path)
                user_prefix = f"/keycloak/admin/realms/{REALM_NAME}/users/"
                with targets._lock:
                    state = json.loads(targets._state_file.read_text(encoding="utf-8"))
                    if parsed.path == f"/keycloak/admin/realms/{REALM_NAME}/users/count":
                        self._reply(200, len(state["keycloak_users"]))
                        return
                    if parsed.path.startswith(user_prefix):
                        tail = parsed.path[len(user_prefix) :]
                        subject, _, subresource = tail.partition("/")
                        user_row = state["keycloak_users"].get(subject)
                        if user_row is None:
                            self._reply(404, {"error": "User not found"})
                            return
                        if subresource == "organizations":
                            self._reply(200, user_row.get("organizations", []))
                            return
                        if not subresource:
                            self._reply(200, user_row)
                            return
                self._reply(404, {"error": "not_found"})

            def do_PUT(self) -> None:
                parsed = urlsplit(self.path)
                raw_body = self._read_body()
                user_prefix = f"/keycloak/admin/realms/{REALM_NAME}/users/"
                with targets._lock:
                    state = json.loads(targets._state_file.read_text(encoding="utf-8"))
                    if parsed.path == f"/keycloak/admin/realms/{REALM_NAME}/users/count":
                        self._reply(200, len(state["keycloak_users"]))
                        return
                    if parsed.path.startswith(user_prefix):
                        subject = parsed.path[len(user_prefix) :]
                        targets.deletion_writes_since_mark += 1
                        user_row = state["keycloak_users"].get(subject)
                        if user_row is None:
                            self._reply(404, {"error": "User not found"})
                            return
                        updates = json.loads(raw_body.decode("utf-8") or "{}")
                        user_row["enabled"] = bool(updates.get("enabled", user_row["enabled"]))
                        targets._write_unlocked(state)
                        self._reply(204)
                        return
                self._reply(404, {"error": "not_found"})

            def do_DELETE(self) -> None:
                parsed = urlsplit(self.path)
                user_prefix = f"/keycloak/admin/realms/{REALM_NAME}/users/"
                with targets._lock:
                    state = json.loads(targets._state_file.read_text(encoding="utf-8"))
                    if parsed.path == f"/keycloak/admin/realms/{REALM_NAME}/users/count":
                        self._reply(200, len(state["keycloak_users"]))
                        return
                    if parsed.path.startswith(user_prefix):
                        subject = parsed.path[len(user_prefix) :]
                        targets.deletion_writes_since_mark += 1
                        state["keycloak_users"].pop(subject, None)
                        targets._write_unlocked(state)
                        self._reply(204)
                        return
                self._reply(404, {"error": "not_found"})

            def do_POST(self) -> None:
                parsed = urlsplit(self.path)
                raw_body = self._read_body()
                if parsed.path == f"/keycloak/realms/{REALM_NAME}/protocol/openid-connect/token":
                    self._handle_token(raw_body)
                    return
                user_prefix = f"/keycloak/admin/realms/{REALM_NAME}/users/"
                if parsed.path.startswith(user_prefix) and parsed.path.endswith("/logout"):
                    self._reply(204)
                    return
                body = json.loads(raw_body.decode("utf-8") or "{}")
                subject = str(body.get("subject", ""))
                with targets._lock:
                    state = json.loads(targets._state_file.read_text(encoding="utf-8"))
                    if parsed.path == "/press/api/method/press_tr.api.identity.remove_team_member":
                        targets.deletion_writes_since_mark += 1
                        press_user = state["press_users"].get(subject)
                        if press_user is not None:
                            press_user["member"] = False
                            press_user["enabled"] = False
                            targets._write_unlocked(state)
                        self._reply(200, {"message": {"member": False, "team": None}})
                        return
                    if parsed.path == "/press/api/method/press_tr.api.identity.anonymize_user":
                        targets.deletion_writes_since_mark += 1
                        press_user = state["press_users"].get(subject)
                        if press_user is None:
                            self._reply(200, {"message": {"anonymized": True, "found": False}})
                            return
                        press_user["enabled"] = False
                        press_user["anonymized"] = True
                        press_user["email"] = f"anon-{subject[:8]}@anonymized.invalid"
                        targets._write_unlocked(state)
                        self._reply(
                            200,
                            {
                                "message": {
                                    "user": press_user["email"],
                                    "enabled": False,
                                    "status": "Anonymized",
                                    "anonymized": True,
                                    "found": True,
                                }
                            },
                        )
                        return
                    if parsed.path == "/tenant/api/method/platform_core.api.identity.set_enabled":
                        targets.deletion_writes_since_mark += 1
                        tenant_user = state["tenant_users"].get(subject)
                        if tenant_user is None:
                            self._reply(404, {"error": {"code": "IdentityNotFound", "message": "not found"}})
                            return
                        tenant_user["enabled"] = bool(body.get("enabled", False))
                        targets._write_unlocked(state)
                        self._reply(
                            200,
                            {"message": {"user": tenant_user["email"], "enabled": tenant_user["enabled"]}},
                        )
                        return
                    if parsed.path == "/tenant/api/method/platform_core.api.mobile.revoke_user_installations":
                        targets.deletion_writes_since_mark += 1
                        tenant_user = state["tenant_users"].get(subject)
                        if tenant_user is None:
                            self._reply(404, {"error": {"code": "IdentityNotFound", "message": "not found"}})
                            return
                        revoked = int(tenant_user.get("installations", 0))
                        tenant_user["installations"] = 0
                        targets._write_unlocked(state)
                        self._reply(200, {"message": {"revoked": revoked}})
                        return
                    if parsed.path == "/tenant/api/method/platform_core.api.identity.anonymize_user":
                        targets.deletion_writes_since_mark += 1
                        targets.maintenance_modes_during_tenant_anonymize.append(str(state["maintenance_mode"]))
                        if targets.fail_tenant_anonymize:
                            self._reply(503, {"error": {"code": "UpstreamUnavailable", "message": "simulated failure"}})
                            return
                        tenant_user = state["tenant_users"].get(subject)
                        if tenant_user is None:
                            self._reply(200, {"message": {"anonymized": True, "found": False}})
                            return
                        tenant_user["enabled"] = False
                        tenant_user["anonymized"] = True
                        tenant_user["email"] = f"anon-{subject[:8]}@anonymized.invalid"
                        targets.replayed_subjects.append(subject)
                        targets._write_unlocked(state)
                        self._reply(
                            200,
                            {
                                "message": {
                                    "user": tenant_user["email"],
                                    "enabled": False,
                                    "status": "Anonymized",
                                    "anonymized": True,
                                    "found": True,
                                }
                            },
                        )
                        return
                self._reply(404, {"error": "not_found"})

            def _handle_token(self, raw_body: bytes) -> None:
                fields = parse_qs(raw_body.decode("utf-8"))
                scope = (fields.get("scope") or [""])[0]
                auth_header = self.headers.get("Authorization", "")
                if auth_header.startswith("Basic "):
                    decoded = base64.b64decode(auth_header.removeprefix("Basic ")).decode("utf-8")
                    caller_id, _, secret = decoded.partition(":")
                else:
                    caller_id = (fields.get("client_id") or [""])[0]
                    secret = (fields.get("client_secret") or [""])[0]
                if not caller_id or targets._client_tokens.get(caller_id) != secret:
                    self._reply(401, {"error": "invalid_client"})
                    return
                if scope in (ADMIN_SCOPE, "aud-press", f"aud-site-{TEAM_ALPHA}"):
                    self._reply(200, {"access_token": f"service-token:{scope}", "expires_in": 300})
                    return
                if scope == "aud-identity-sync":
                    bearer = uuid4().hex
                    with targets._lock:
                        targets.issued_bearers[bearer] = caller_id
                    self._reply(200, {"access_token": bearer, "expires_in": 300})
                    return
                self._reply(400, {"error": "invalid_scope"})

        return TargetHandler


STAND_IN_DOCKER = r'''#!/usr/bin/env python3
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

words = sys.argv[1:]
line = " ".join(words)
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log_handle:
    log_handle.write(line + "\n")

fail_token = os.environ.get("FAKE_FAIL", "")
if fail_token and fail_token in line:
    sys.exit(1)

state_path = Path(os.environ["STANDIN_STATE_FILE"])
identity_volume = Path(os.environ["STANDIN_IDENTITY_VOLUME"])
tenant_snapshot = Path(os.environ["STANDIN_TENANT_SNAPSHOT"])


def load_state():
    return json.loads(state_path.read_text(encoding="utf-8"))


def save_state(current):
    temp = state_path.with_suffix(".docker.tmp")
    temp.write_text(json.dumps(current, sort_keys=True), encoding="utf-8")
    temp.replace(state_path)


if "set-maintenance-mode on" in line:
    current = load_state()
    current["maintenance_mode"] = "on"
    save_state(current)
    sys.exit(0)

if "set-maintenance-mode off" in line:
    current = load_state()
    current["maintenance_mode"] = "off"
    save_state(current)
    sys.exit(0)

if "backup --with-files" in line:
    current = load_state()
    tenant_snapshot.write_text(
        json.dumps({"tenant_users": current["tenant_users"], "press_users": current["press_users"]}, sort_keys=True),
        encoding="utf-8",
    )
    sys.exit(0)

if "tar -C" in line and "-cf -" in line:
    payload = tenant_snapshot.read_bytes() if tenant_snapshot.is_file() else b"{}"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        db_info = tarfile.TarInfo("stamp-database.sql.gz")
        db_info.size = len(payload)
        archive.addfile(db_info, io.BytesIO(payload))
        for part_name in ("stamp-files.tar", "stamp-private-files.tar"):
            archive.addfile(tarfile.TarInfo(part_name), io.BytesIO(b""))
    sys.stdout.buffer.write(buffer.getvalue())
    sys.exit(0)

if "tar -xf -" in line and "deploy-restore" in line:
    buffer = io.BytesIO(sys.stdin.buffer.read())
    with tarfile.open(fileobj=buffer, mode="r") as archive:
        member = next(entry for entry in archive.getmembers() if entry.name.endswith("stamp-database.sql.gz"))
        extracted = archive.extractfile(member)
        tenant_snapshot.write_bytes(extracted.read() if extracted is not None else b"{}")
    sys.exit(0)

if "--force restore" in line:
    restored_parts = json.loads(tenant_snapshot.read_text(encoding="utf-8"))
    current = load_state()
    current["tenant_users"] = restored_parts["tenant_users"]
    current["press_users"] = restored_parts["press_users"]
    save_state(current)
    sys.exit(0)

if "pg_dump" in line:
    current = load_state()
    sys.stdout.write(json.dumps({"keycloak_users": current["keycloak_users"]}, sort_keys=True))
    sys.exit(0)

if "pg_restore" in line:
    dumped = json.loads(sys.stdin.read())
    current = load_state()
    current["keycloak_users"] = dumped["keycloak_users"]
    save_state(current)
    sys.exit(0)

if "identity-sync" in words:
    idx = words.index("identity-sync")
    entrypoint = "python"
    if "--entrypoint" in words[:idx]:
        ep_index = words.index("--entrypoint")
        entrypoint = words[ep_index + 1]
    container_args = words[idx + 1 :]
    child_env = dict(os.environ)
    env_file = Path(os.environ["STANDIN_IDENTITY_ENV_FILE"])
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key_name, _, raw_val = stripped.partition("=")
        child_env[key_name.strip()] = raw_val.strip()
    child_env["IDENTITY_SYNC_DB"] = str(identity_volume / "identity_sync.sqlite3")
    child_env["IDENTITY_SYNC_DELETION_LEDGER"] = str(identity_volume / "deletion_ledger.jsonl")
    child_env["PYTHONPATH"] = os.environ["STANDIN_PYTHONPATH"]
    if entrypoint == "sh":
        # Rewrite /data/... paths inside the shell command to the simulated volume directory.
        rewritten = [arg.replace("/data/", str(identity_volume) + "/") for arg in container_args]
        completed = subprocess.run(["/bin/sh", *rewritten], env=child_env)
        sys.exit(completed.returncode)
    if entrypoint == "python":
        rewritten = [arg.replace("/data/", str(identity_volume) + "/") for arg in container_args]
        completed = subprocess.run([os.environ["STANDIN_PYTHON"], *rewritten], env=child_env)
        sys.exit(completed.returncode)

# Drain stdin for any other one-off command so pipelines never get SIGPIPE.
if not sys.stdin.isatty():
    sys.stdin.buffer.read()
sys.exit(0)
'''

STAND_IN_RCLONE = r'''#!/usr/bin/env python3
import hashlib
import os
import shutil
import sys
from pathlib import Path

args = sys.argv[1:]
if not args:
    sys.exit(1)

root = Path(os.environ["STANDIN_OFFSITE_DIR"])
command = args[0]
rest = [arg for arg in args[1:] if not arg.startswith("--")]
flags = {arg for arg in args[1:] if arg.startswith("--")}


def resolve_endpoint(spec: str) -> Path:
    if spec.startswith("offsite:"):
        relative = spec[len("offsite:") :].lstrip("/")
        return root / relative
    return Path(spec)


if command == "lsf":
    target = resolve_endpoint(rest[0])
    if not target.exists():
        sys.exit(3)
    if target.is_file():
        print(target.name)
        sys.exit(0)
    for child in sorted(target.iterdir()):
        if "--files-only" in flags and not child.is_file():
            continue
        suffix = "/" if child.is_dir() else ""
        print(child.name + suffix)
    sys.exit(0)

if command == "copy":
    source = resolve_endpoint(rest[0])
    destination = resolve_endpoint(rest[1])
    if source.is_file():
        destination.mkdir(parents=True, exist_ok=True)
        dest_file = destination / source.name
        if "--immutable" in flags and dest_file.exists() and dest_file.read_bytes() != source.read_bytes():
            sys.stderr.write("immutable file differs\n")
            sys.exit(1)
        shutil.copy2(source, dest_file)
        sys.exit(0)
    if not source.is_dir():
        sys.stderr.write(f"source missing: {source}\n")
        sys.exit(3)
    for item_path in sorted(source.rglob("*")):
        rel = item_path.relative_to(source)
        dest_path = destination / rel
        if item_path.is_dir():
            dest_path.mkdir(parents=True, exist_ok=True)
        else:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if "--immutable" in flags and dest_path.exists() and dest_path.read_bytes() != item_path.read_bytes():
                sys.stderr.write(f"immutable file differs: {rel}\n")
                sys.exit(1)
            shutil.copy2(item_path, dest_path)
    sys.exit(0)

if command == "check":
    source = resolve_endpoint(rest[0])
    destination = resolve_endpoint(rest[1])
    if not source.is_dir() or not destination.is_dir():
        sys.exit(1)
    source_files = {
        path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in source.rglob("*")
        if path.is_file()
    }
    dest_files = {
        path.relative_to(destination).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in destination.rglob("*")
        if path.is_file()
    }
    if "--one-way" in flags:
        for rel_name, digest in source_files.items():
            if dest_files.get(rel_name) != digest:
                sys.exit(1)
        sys.exit(0)
    if source_files != dest_files:
        sys.exit(1)
    sys.exit(0)

sys.stderr.write(f"unsupported stand-in rclone command: {command}\n")
sys.exit(1)
'''


STAND_IN_GPG = r'''#!/usr/bin/env python3
import hashlib
import hmac
import json
import os
import re
import struct
import sys
from pathlib import Path

OPENPGP_HEADER = b"\x8c\x0d\x04\x09\x03\x02"
args = sys.argv[1:]
home = Path(os.environ.get("GNUPGHOME", ""))
keyring_file = home / "standin-keyring.json"


def load_ring() -> dict[str, str]:
    if not keyring_file.is_file():
        return {}
    return json.loads(keyring_file.read_text(encoding="utf-8"))


def stream_bytes(secret_bytes: bytes, nonce: bytes, size: int) -> bytes:
    buf = bytearray()
    block_no = 0
    while len(buf) < size:
        buf.extend(hashlib.sha256(secret_bytes + nonce + struct.pack(">I", block_no)).digest())
        block_no += 1
    return bytes(buf[:size])


if "--quick-gen-key" in args:
    home.mkdir(parents=True, exist_ok=True)
    idx = args.index("--quick-gen-key")
    uid = args[idx + 1]
    material = hashlib.sha256((uid + ":" + str(os.getpid())).encode("utf-8")).hexdigest()
    fpr = material[:40].upper()
    ring = load_ring()
    ring[fpr] = material
    keyring_file.write_text(json.dumps(ring), encoding="utf-8")
    sys.exit(0)

if "--list-keys" in args:
    for fpr in load_ring():
        print(f"fpr:::::::::{fpr}:")
    sys.exit(0)

output_path = None
recipient = None
index = 0
while index < len(args):
    token = args[index]
    if token == "--output":
        output_path = Path(args[index + 1])
        index += 2
        continue
    if token == "--recipient":
        recipient = args[index + 1].upper()
        index += 2
        continue
    index += 1

if "--encrypt" in args:
    if not recipient or not re.fullmatch(r"[0-9A-F]{40}", recipient) or output_path is None:
        sys.stderr.write("gpg: invalid recipient or output\n")
        sys.exit(2)
    ring = load_ring()
    if recipient not in ring:
        sys.stderr.write("gpg: unknown recipient\n")
        sys.exit(2)
    secret = ring[recipient].encode("utf-8")
    plaintext = sys.stdin.buffer.read()
    nonce = os.urandom(16)
    fpr_bytes = bytes.fromhex(recipient)
    masked = bytes(a ^ b for a, b in zip(plaintext, stream_bytes(secret, nonce, len(plaintext))))
    mac = hmac.new(secret, OPENPGP_HEADER + fpr_bytes + nonce + masked, hashlib.sha256).digest()
    output_path.write_bytes(OPENPGP_HEADER + fpr_bytes + nonce + mac + masked)
    sys.exit(0)

if "--decrypt" in args:
    cipher_file = Path(args[-1])
    blob = cipher_file.read_bytes()
    header_len = len(OPENPGP_HEADER) + 20 + 16 + 32
    if len(blob) < header_len or not blob.startswith(OPENPGP_HEADER):
        sys.stderr.write("gpg: invalid packet\n")
        sys.exit(2)
    offset = len(OPENPGP_HEADER)
    fpr = blob[offset : offset + 20].hex().upper()
    nonce = blob[offset + 20 : offset + 36]
    mac = blob[offset + 36 : offset + 68]
    masked = blob[offset + 68 :]
    ring = load_ring()
    if fpr not in ring:
        sys.stderr.write("gpg: decryption failed: No secret key\n")
        sys.exit(2)
    secret = ring[fpr].encode("utf-8")
    expected = hmac.new(secret, OPENPGP_HEADER + bytes.fromhex(fpr) + nonce + masked, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        sys.stderr.write("gpg: decryption failed: Bad MDC\n")
        sys.exit(2)
    plain = bytes(a ^ b for a, b in zip(masked, stream_bytes(secret, nonce, len(masked))))
    if output_path is not None:
        output_path.write_bytes(plain)
    else:
        sys.stdout.buffer.write(plain)
    sys.exit(0)

sys.stderr.write(f"unsupported stand-in gpg args: {args}\n")
sys.exit(2)
'''


class DisasterRecoveryRunbookAndScriptContractTests(unittest.TestCase):
    """Cross-platform checks on backup, restore and the disaster recovery runbook (CC-P187)."""

    def test_disaster_recovery_runbook_documents_ledger_and_replay_before_maintenance_ends(self) -> None:
        runbook_text = (RUNBOOKS / "disaster-recovery.md").read_text(encoding="utf-8")
        self.assertIn("deploy/remote/restore", runbook_text)
        self.assertIn("replay-deletions", runbook_text)
        self.assertIn("deletion-ledger", runbook_text)
        self.assertIn("bakım kipi", runbook_text.lower())

    def test_backup_script_copies_encrypted_ledger_outside_dated_backup_folder(self) -> None:
        backup_text = (REMOTE / "backup").read_text(encoding="utf-8")
        self.assertIn("deletion-ledger", backup_text)
        self.assertNotIn('"$out/deletion_ledger', backup_text)
        self.assertNotIn('"$out/deletion-ledger', backup_text)

    def test_restore_script_fetches_offsite_ledger_and_runs_replay_deletions(self) -> None:
        restore_text = (REMOTE / "restore").read_text(encoding="utf-8")
        self.assertIn("deletion-ledger", restore_text)
        self.assertIn("replay-deletions", restore_text)
        self.assertNotIn("set-maintenance-mode off", restore_text)

    def test_no_scheduled_job_added_for_deletion_ledger(self) -> None:
        ledger_timers = list((DEPLOY / "host").glob("*ledger*")) + list((DEPLOY / "host").glob("*deletion*"))
        self.assertEqual(ledger_timers, [])


@unittest.skipUnless(
    test_cc_p176.gnu_tools(),
    "needs GNU coreutils (Linux)",
)
class RestoreDeletionReplayTests(unittest.TestCase):
    """End-to-end execution of remote/backup, remote/restore and remote/rollback (CC-P187-A/B/C)."""

    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp(prefix="cc-p187-"))
        self.addCleanup(shutil.rmtree, self.workspace, True)
        self.root = self.workspace / "srv"
        self.etc = self.workspace / "etc"
        self.offsite_dir = self.workspace / "offsite"
        self.offsite_dir.mkdir(mode=0o700)
        self.identity_volume = self.workspace / "identity-data"
        self.identity_volume.mkdir(mode=0o700)
        self.state_file = self.workspace / "targets-state.json"
        self.tenant_snapshot = self.workspace / "tenant-snapshot.json"
        self.docker_log = self.workspace / "docker.log"
        self.gnupg_home = self.workspace / "gnupg"
        self.gnupg_home.mkdir(mode=0o700)

        self.state_file.write_text(
            json.dumps(
                {
                    "maintenance_mode": "off",
                    "keycloak_users": {},
                    "press_users": {},
                    "tenant_users": {},
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )

        self.client_credentials = {
            "identity-sync": uuid4().hex,
            "press-service": uuid4().hex,
            f"site-{TEAM_ALPHA}-service": uuid4().hex,
            "identity-sync-operator": uuid4().hex,
            "press-invite-preview": uuid4().hex,
        }
        self.targets = StandInIdentityTargets(self.state_file, self.client_credentials)
        self.addCleanup(self.targets.close)

        fake_bin = self.workspace / "bin"
        fake_bin.mkdir()
        docker_bin = fake_bin / "docker"
        docker_bin.write_text(STAND_IN_DOCKER, encoding="utf-8")
        docker_bin.chmod(0o755)
        rclone_bin = fake_bin / "rclone"
        rclone_bin.write_text(STAND_IN_RCLONE, encoding="utf-8")
        rclone_bin.chmod(0o755)
        if not (shutil.which("gpg") and shutil.which("gpg-agent")):
            gpg_bin = fake_bin / "gpg"
            gpg_bin.write_text(STAND_IN_GPG, encoding="utf-8")
            gpg_bin.chmod(0o755)

        self.env_name = "prod"
        self.tenant_site = f"demo.app.{release.load_brand()['BRAND_DOMAIN']}"
        self.identity_env_file = self.etc / self.env_name / "identity-sync.env"
        test_settings.fill_server(self.etc, self.env_name, press=False, offsite=True)
        self._write_identity_sync_env()

        pythonpath = os.pathsep.join(
            [
                str(REPO_ROOT / "identity" / "identity_sync"),
                str(REPO_ROOT / "libs" / "oidc_verify"),
            ]
        )
        self.environment = {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.docker_log),
            "ATONOTA_ROOT": str(self.root),
            "ATONOTA_ETC": str(self.etc),
            "GNUPGHOME": str(self.gnupg_home),
            "STANDIN_STATE_FILE": str(self.state_file),
            "STANDIN_IDENTITY_VOLUME": str(self.identity_volume),
            "STANDIN_TENANT_SNAPSHOT": str(self.tenant_snapshot),
            "STANDIN_IDENTITY_ENV_FILE": str(self.identity_env_file),
            "STANDIN_OFFSITE_DIR": str(self.offsite_dir),
            "STANDIN_PYTHON": sys.executable,
            "STANDIN_PYTHONPATH": pythonpath,
        }
        self.recipient = self._generate_gpg_key()
        self._write_offsite_env(self.recipient)
        self.release_one = self._prepare_release(1)
        self.release_two = self._prepare_release(2)

        # Ensure an empty SQLite database exists before any backup runs.
        self.clock_now = float(int(time.time()))
        self._open_and_close_store()

    def _generate_gpg_key(self) -> str:
        test_cc_p176.run_tool(
            [
                "gpg",
                "--batch",
                "--passphrase",
                "",
                "--quick-gen-key",
                "Identity Ledger Backup <ledger@example.invalid>",
                "future-default",
                "default",
                "never",
            ],
            env=self.environment,
            check=True,
        )
        listing = test_cc_p176.run_tool(
            ["gpg", "--batch", "--with-colons", "--list-keys"],
            env=self.environment,
            check=True,
            text=True,
        ).stdout
        return next(line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:"))

    def _write_offsite_env(self, recipient: str) -> None:
        offsite_values = test_settings.filled("offsite")
        offsite_values["ATONOTA_OFFSITE_REMOTE"] = "offsite:atonota-test-bucket"
        if recipient:
            offsite_values["ATONOTA_IDENTITY_BACKUP_RECIPIENT"] = recipient
        test_settings.write_env(self.etc / self.env_name / "offsite.env", offsite_values)

    def _write_identity_sync_env(self) -> None:
        tenants_json = json.dumps(
            [{"name": TEAM_ALPHA, "base_url": self.targets.tenant_url, "organization": TEAM_ALPHA}],
            separators=(",", ":"),
        )
        env_values = {
            "IDENTITY_SYNC_KEYCLOAK_PUBLIC_URL": self.targets.keycloak_url,
            "IDENTITY_SYNC_KEYCLOAK_INTERNAL_URL": self.targets.keycloak_url,
            "IDENTITY_SYNC_REALM": REALM_NAME,
            "IDENTITY_SYNC_REALM_ID": REALM_ID,
            "IDENTITY_SYNC_CLIENT_ID": "identity-sync",
            "IDENTITY_SYNC_CLIENT_SECRET": self.client_credentials["identity-sync"],
            "IDENTITY_SYNC_ADMIN_SCOPE": ADMIN_SCOPE,
            "IDENTITY_SYNC_DIGEST_KEY": DIGEST_SECRET,
            "IDENTITY_SYNC_PRESS_URL": self.targets.press_url,
            "IDENTITY_SYNC_TENANTS": tenants_json,
            "IDENTITY_SYNC_WEBHOOK_SECRET": WEBHOOK_KEY,
            "IDENTITY_SYNC_EXECUTE_AZP": f"site-{TEAM_ALPHA}-service",
            "IDENTITY_SYNC_SESSION_AZP": f"site-{TEAM_ALPHA}-service",
            "IDENTITY_SYNC_PREVIEW_AZP": "press-invite-preview",
            "IDENTITY_SYNC_OPERATOR_AZP": "identity-sync-operator",
            "IDENTITY_SYNC_DELETION_AZP": "press-service",
            "IDENTITY_SYNC_TRIAL_AZP": "press-service",
            "IDENTITY_SYNC_TRIAL_REDIRECT_URI": "https://press.example.test/trial/devam/",
        }
        test_settings.write_env(self.identity_env_file, env_values)

    def _prepare_release(self, build_number: int) -> Path:
        release_id = f"backend-{build_number:012x}-b{build_number}"
        folder = self.root / self.env_name / "releases" / release_id
        (folder / "bin").mkdir(parents=True, exist_ok=True)
        for script_path in REMOTE.iterdir():
            if script_path.is_file():
                copied = folder / "bin" / script_path.name
                shutil.copy2(script_path, copied)
        (folder / "host.env").write_text(
            f"ATONOTA_ENV={self.env_name}\n"
            f"ATONOTA_TENANT_SITES={self.tenant_site}\n"
            "ATONOTA_TENANTLESS=0\n"
            "ATONOTA_PRESS_ENABLED=0\n"
            "ATONOTA_PRESS_HOST=press.example.test\n"
            "ATONOTA_REQUIRE_OFFSITE_BACKUP=1\n",
            encoding="utf-8",
        )
        (folder / "release.env").write_text("COMPOSE_PROFILES=\n", encoding="utf-8")
        (folder / "stack.yaml").write_text("services: {}\n", encoding="utf-8")
        (folder / "release.json").write_text(
            json.dumps(
                {
                    "release_id": release_id,
                    "components": {"tenant": {}, "keycloak": {}, "identity-sync": {}, "press": {}},
                }
            ),
            encoding="utf-8",
        )
        env_bin = self.root / self.env_name / "bin"
        env_bin.mkdir(parents=True, exist_ok=True)
        for script_path in REMOTE.iterdir():
            if script_path.is_file():
                shutil.copy2(script_path, env_bin / script_path.name)
        return folder

    def _settings_for_live_service(self) -> Settings:
        site_clients = frozenset({f"site-{TEAM_ALPHA}-service"})
        return Settings(
            keycloak_public_url=self.targets.keycloak_url,
            keycloak_internal_url=self.targets.keycloak_url,
            realm=REALM_NAME,
            client_id="identity-sync",
            client_secret=self.client_credentials["identity-sync"],
            press_url=self.targets.press_url,
            tenants=(Tenant(name=TEAM_ALPHA, base_url=self.targets.tenant_url, organization=TEAM_ALPHA),),
            webhook_secret=WEBHOOK_KEY,
            db_path=str(self.identity_volume / "identity_sync.sqlite3"),
            deletion_ledger_path=str(self.identity_volume / "deletion_ledger.jsonl"),
            admin_scope=ADMIN_SCOPE,
            digest_key=DIGEST_SECRET,
            http_timeout=5.0,
            realm_id=REALM_ID,
            execute_azp=site_clients,
            session_azp=site_clients,
            operator_azp=frozenset({"identity-sync-operator"}),
            preview_azp=frozenset({"press-invite-preview"}),
            deletion_azp=frozenset({"press-service"}),
            trial_azp=frozenset({"press-service"}),
        )

    def _open_and_close_store(self) -> None:
        app = build_app(self._settings_for_live_service(), clock=lambda: self.clock_now)
        app.close()

    def _delete_account_via_http(self, subject: str, deleted_unix: float) -> dict[str, object]:
        """Delete `subject` through the real `POST /v1/account-deletions` HTTP endpoint."""
        self.clock_now = deleted_unix
        settings_obj = self._settings_for_live_service()
        app = build_app(settings_obj, sleep=lambda _pause=0.0: None, clock=lambda: self.clock_now)

        def verify_token(bearer: str) -> dict[str, object]:
            caller = self.targets.issued_bearers.get(bearer)
            if caller is None or caller not in settings_obj.known_azp:
                raise TokenRejected("unauthorized_client")
            return {"azp": caller, "aud": "identity-sync"}

        httpd = make_server(app, verify_token, host="127.0.0.1", port=0, request_timeout=5.0, clock=lambda: self.clock_now)
        server_thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        server_thread.start()
        try:
            basic_raw = f"press-service:{self.client_credentials['press-service']}".encode("utf-8")
            basic_token = base64.b64encode(basic_raw).decode("ascii")
            parsed_kc = urlsplit(self.targets.keycloak_url)
            kc_conn = http.client.HTTPConnection("127.0.0.1", parsed_kc.port, timeout=5.0)
            try:
                kc_conn.request(
                    "POST",
                    f"{parsed_kc.path}/realms/{REALM_NAME}/protocol/openid-connect/token",
                    body=b"grant_type=client_credentials&scope=aud-identity-sync",
                    headers={
                        "Authorization": f"Basic {basic_token}",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                )
                token_reply = json.loads(kc_conn.getresponse().read().decode("utf-8"))
                bearer = str(token_reply["access_token"])
            finally:
                kc_conn.close()

            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5.0)
            try:
                request_payload = json.dumps(
                    {
                        "issuer": settings_obj.issuer,
                        "subject": subject,
                        "reauthenticated_at": int(self.clock_now) - 5,
                    }
                ).encode("utf-8")
                conn.request(
                    "POST",
                    "/v1/account-deletions",
                    body=request_payload,
                    headers={"Authorization": f"Bearer {bearer}", "Content-Type": "application/json"},
                )
                response = conn.getresponse()
                body = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 200, body)
                return body
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            server_thread.join(5)
            app.close()

    def _run_remote_script(self, script_name: str, *arguments: str, **extra_env: str):
        return test_cc_p176.run_tool(
            [str(REMOTE / script_name), *arguments],
            env={**self.environment, **extra_env},
            text=True,
        )

    def _capture_snapshot(self, release_folder: Path | None = None) -> Path:
        chosen = self.release_one if release_folder is None else release_folder
        completed = self._run_remote_script("backup", self.env_name, str(chosen))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return Path(completed.stdout.strip().splitlines()[-1])

    def _stage_failed_migration_for_rollback(self, backup_folder: Path) -> str:
        env_base = self.root / self.env_name
        release_one_id = self.release_one.name
        release_two_id = self.release_two.name
        current_link = env_base / "backend-current"
        pending_link = env_base / "backend-pending"
        if current_link.is_symlink() or current_link.exists():
            current_link.unlink()
        if pending_link.is_symlink() or pending_link.exists():
            pending_link.unlink()
        current_link.symlink_to(f"releases/{release_one_id}")
        pending_link.symlink_to(f"releases/{release_two_id}")
        (self.release_two / "phase").write_text("migrating\n", encoding="utf-8")
        (self.release_two / "backup-before").write_text(f"{backup_folder}\n", encoding="utf-8")
        state = self.targets.read_state()
        state["maintenance_mode"] = "on"
        self.targets.write_state(state)
        return release_two_id

    def _docker_calls(self) -> list[str]:
        if not self.docker_log.is_file():
            return []
        return self.docker_log.read_text(encoding="utf-8").splitlines()

    def test_cc_p187_a_post_backup_deleted_account_is_redeleted_before_maintenance_ends(self) -> None:
        """CC-P187-A: account deleted after backup is deleted again before maintenance mode turns off."""
        self.targets.seed_account(EARLY_ACCOUNT_ID, "erken.uye@company-a.example.test", "Erken", "Uye")
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "sonra.silinen@company-a.example.test", "Sonra", "Silinen")
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "aktif.uye@company-a.example.test", "Aktif", "Uye")

        # Delete EARLY_ACCOUNT_ID two minutes BEFORE the backup timestamp.
        before_backup_unix = float(int(time.time()) - 120)
        early_reply = self._delete_account_via_http(EARLY_ACCOUNT_ID, before_backup_unix)
        self.assertEqual(early_reply["status"], "processed")

        # Take the older backup snapshot.
        backup_snapshot = self._capture_snapshot()

        # Verify the dated backup folder holds NO deletion ledger file.
        backup_files = [
            entry.relative_to(backup_snapshot).as_posix()
            for entry in backup_snapshot.rglob("*")
            if entry.is_file()
        ]
        self.assertFalse(any("ledger" in name for name in backup_files), backup_files)

        # Verify offsite storage has the encrypted deletion ledger in a separate folder, without plain text.
        offsite_env_dir = self.offsite_dir / "atonota-test-bucket" / self.env_name
        offsite_dated_files = [
            entry.name for entry in (offsite_env_dir / backup_snapshot.name).rglob("*") if entry.is_file()
        ]
        self.assertFalse(any("ledger" in name for name in offsite_dated_files), offsite_dated_files)
        offsite_ledger_dir = offsite_env_dir / "deletion-ledger"
        self.assertTrue(offsite_ledger_dir.is_dir())
        gpg_files = sorted(offsite_ledger_dir.glob("*-deletion-ledger.jsonl.gpg"))
        self.assertEqual(len(gpg_files), 1)
        ciphertext = gpg_files[0].read_bytes()
        for plain_marker in (EARLY_ACCOUNT_ID.encode("utf-8"), b'"deleted_at"', b'"subject"', b"company-a"):
            self.assertNotIn(plain_marker, ciphertext)
        decrypted_ledger = test_cc_p176.run_tool(
            ["gpg", "--batch", "--no-tty", "--quiet", "--decrypt", str(gpg_files[0])],
            env=self.environment,
            check=True,
            text=True,
        ).stdout
        self.assertIn(EARLY_ACCOUNT_ID, decrypted_ledger)
        self.assertNotIn("@", decrypted_ledger)

        # Delete POST_BACKUP_ACCOUNT_ID AFTER the backup was taken.
        after_backup_unix = float(int(time.time()) + 60)
        post_reply = self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, after_backup_unix)
        self.assertEqual(post_reply["status"], "processed")
        ledger_raw = (self.identity_volume / "deletion_ledger.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("@", ledger_raw)
        self.assertNotIn("sonra.silinen", ledger_raw)

        # Now roll back and restore backup_snapshot (where POST_BACKUP_ACCOUNT_ID was still alive!).
        failed_id = self._stage_failed_migration_for_rollback(backup_snapshot)
        self.docker_log.unlink(missing_ok=True)
        self.targets.mark_writes()

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)

        # POST_BACKUP_ACCOUNT_ID was re-deleted WHILE maintenance mode was still "on"!
        self.assertEqual(self.targets.replayed_subjects, [POST_BACKUP_ACCOUNT_ID])
        self.assertEqual(self.targets.maintenance_modes_during_tenant_anonymize, ["on"])

        calls = self._docker_calls()
        replay_index = next(idx for idx, line in enumerate(calls) if "replay-deletions" in line)
        maintenance_off_index = next(idx for idx, line in enumerate(calls) if "set-maintenance-mode off" in line)
        self.assertLess(replay_index, maintenance_off_index)

        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "off")
        self.assertNotIn(POST_BACKUP_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])
        self.assertFalse(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["enabled"])
        self.assertTrue(final_state["press_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])
        self.assertFalse(final_state["press_users"][POST_BACKUP_ACCOUNT_ID]["enabled"])

        # Active user was never deleted and remains active everywhere.
        self.assertIn(ACTIVE_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["enabled"])
        self.assertFalse(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["anonymized"])

    def test_cc_p187_a_missing_local_ledger_fetches_newest_encrypted_offsite_copy(self) -> None:
        """Disaster recovery: with no local ledger, restore fetches the newest offsite ledger copy."""
        self.targets.seed_account(EARLY_ACCOUNT_ID, "ilk.uye@company-a.example.test", "Ilk", "Uye")
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "ikinci.uye@company-a.example.test", "Ikinci", "Uye")

        self._delete_account_via_http(EARLY_ACCOUNT_ID, float(int(time.time()) - 120))
        first_snapshot = self._capture_snapshot()

        # Ensure the second backup gets a strictly newer UTC second stamp.
        time.sleep(1.1)
        self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, float(int(time.time()) + 30))
        second_snapshot = self._capture_snapshot()
        self.assertGreater(second_snapshot.name, first_snapshot.name)

        offsite_ledger_dir = self.offsite_dir / "atonota-test-bucket" / self.env_name / "deletion-ledger"
        self.assertEqual(len(list(offsite_ledger_dir.glob("*-deletion-ledger.jsonl.gpg"))), 2)

        # Simulate a fresh replacement server: wipe the local identity-sync volume completely.
        shutil.rmtree(self.identity_volume)
        self.identity_volume.mkdir(mode=0o700)
        self.assertFalse((self.identity_volume / "deletion_ledger.jsonl").exists())

        self.targets.mark_writes()
        restored = self._run_remote_script(
            "restore",
            self.env_name,
            str(self.release_one),
            str(first_snapshot),
        )
        self.assertEqual(restored.returncode, 0, restored.stderr)

        # Local ledger was restored from the newest encrypted offsite copy and replayed before maintenance closed.
        self.assertTrue((self.identity_volume / "deletion_ledger.jsonl").is_file())
        self.assertEqual(self.targets.replayed_subjects, [POST_BACKUP_ACCOUNT_ID])
        self.assertEqual(self.targets.maintenance_modes_during_tenant_anonymize, ["on"])
        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "on")
        self.assertNotIn(POST_BACKUP_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][POST_BACKUP_ACCOUNT_ID]["anonymized"])

    def test_cc_p187_b_empty_ledger_finishes_restore_normally(self) -> None:
        """CC-P187-B: when the deletion ledger is empty, restore and rollback finish normally."""
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "aktif.kisi@company-a.example.test", "Aktif", "Kisi")
        backup_folder = self._capture_snapshot()
        self.assertFalse((self.identity_volume / "deletion_ledger.jsonl").exists())

        failed_id = self._stage_failed_migration_for_rollback(backup_folder)
        self.targets.mark_writes()

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(self.targets.deletion_writes_since_mark, 0)
        final_state = self.targets.read_state()
        self.assertEqual(final_state["maintenance_mode"], "off")
        self.assertIn(ACTIVE_ACCOUNT_ID, final_state["keycloak_users"])
        self.assertTrue(final_state["tenant_users"][ACTIVE_ACCOUNT_ID]["enabled"])

    def test_cc_p187_c_failed_deletion_replay_keeps_maintenance_mode_on(self) -> None:
        """CC-P187-C: when replay-deletions fails, restore fails and maintenance mode remains on."""
        self.targets.seed_account(POST_BACKUP_ACCOUNT_ID, "hata.deneme@company-a.example.test", "Hata", "Deneme")
        backup_snapshot = self._capture_snapshot()

        self._delete_account_via_http(POST_BACKUP_ACCOUNT_ID, float(int(time.time()) + 60))
        failed_id = self._stage_failed_migration_for_rollback(backup_snapshot)
        self.docker_log.unlink(missing_ok=True)
        self.targets.fail_tenant_anonymize = True

        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertNotEqual(rolled.returncode, 0)
        calls = self._docker_calls()
        self.assertTrue(any("replay-deletions" in line for line in calls), calls)
        self.assertFalse(any("set-maintenance-mode off" in line for line in calls), calls)
        self.assertEqual(self.targets.read_state()["maintenance_mode"], "on")

    def test_cc_p187_c_corrupted_ledger_fails_restore_and_keeps_maintenance_mode_on(self) -> None:
        """CC-P187-C: a damaged deletion ledger stops restore before maintenance mode turns off."""
        self.targets.seed_account(ACTIVE_ACCOUNT_ID, "saglam.uye@company-a.example.test", "Saglam", "Uye")
        backup_folder = self._capture_snapshot()
        (self.identity_volume / "deletion_ledger.jsonl").write_text('{"unexpected":"field"}\n', encoding="utf-8")

        failed_id = self._stage_failed_migration_for_rollback(backup_folder)
        self.docker_log.unlink(missing_ok=True)
        rolled = self._run_remote_script(
            "rollback",
            self.env_name,
            "backend",
            "--failed",
            failed_id,
            "--restore-backup",
        )
        self.assertNotEqual(rolled.returncode, 0)
        self.assertFalse(any("set-maintenance-mode off" in line for line in self._docker_calls()))
        self.assertEqual(self.targets.read_state()["maintenance_mode"], "on")


if __name__ == "__main__":
    unittest.main()
