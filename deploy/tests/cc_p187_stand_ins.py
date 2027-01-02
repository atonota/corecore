# SPDX-License-Identifier: MIT
"""CC-P187 test stand-ins: loopback identity targets and fake docker, rclone and gpg tools.

test_cc_p187 imports these names. The file name does not start with ``test_``, so
``unittest discover`` does not collect it as a test module.
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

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
