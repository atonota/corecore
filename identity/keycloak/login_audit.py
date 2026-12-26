# SPDX-License-Identifier: MIT
"""Object-oriented sign-in event reader and daily integrity digest service (CC-P333, G-117).

Contract: `contracts/login_audit.openapi.json`.
Decision note: `docs/decisions/0033-login-event-retention-and-integrity.md`.

Design rules:

- Dependencies enter through constructors (`LoginAuditService`, `RoleAuthorizer`, `KeycloakAdminEventSource`,
  `JwksRsaTokenVerifier`, `JsonFileDigestLedger`).
- Sign-in events (`LOGIN`, `LOGOUT`, `LOGIN_ERROR`) preserve `ipAddress` and `time` for Law No. 5651.
- Passwords, verification or authorization codes, and session identifiers are never stored or returned.
- Only callers holding `login-audit-reader` or `realm-management` `view-events` may read records or digests.
- Every digest computation or verification is started manually; no scheduled job exists (D-6).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import http.client
import json
import math
import os
import re
import ssl
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Protocol

SIGN_IN_EVENT_TYPES = frozenset({"LOGIN", "LOGOUT", "LOGIN_ERROR"})
AUTHORIZED_REALM_ROLES = frozenset({"login-audit-reader"})
AUTHORIZED_MANAGEMENT_ROLES = frozenset({"view-events", "realm-admin"})

DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
HEX_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
LOCAL_HOST_PATTERN = re.compile(r"^(?:localhost|127\.0\.0\.1|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.localhost)$")
FORBIDDEN_DETAIL_PARTS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "session",
    "code",
    "otp",
    "magickey",
    "cookie",
)
# DER DigestInfo prefix for SHA-256 in EMSA-PKCS1-v1_5 (RFC 8017 section 9.2, Notes 1).
SHA256_DER_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

MAX_BODY_BYTES = 4096
MAX_UPSTREAM_BYTES = 4 * 1024 * 1024
PAGE_SIZE = 500
MAX_PAGES = 200
CLOCK_LEEWAY_SECONDS = 30
JWKS_CACHE_TTL_SECONDS = 600.0


class LoginAuditError(Exception):
    """Base failure of the sign-in event audit module."""


class AuditAccessError(LoginAuditError):
    """Authentication or authorization failure (`401` or `403`)."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class InvalidAuditRequestError(LoginAuditError):
    """Client supplied malformed input (`400`)."""


class DigestNotFoundError(LoginAuditError):
    """No reference digest exists in the ledger for the requested date (`404`)."""


class LedgerUnavailableError(LoginAuditError):
    """The server has no configured ledger or could not read/write it."""


class UpstreamEventError(LoginAuditError):
    """The identity server could not be reached or returned an invalid payload (`502`)."""


@dataclass(frozen=True)
class AuthorizedCaller:
    """Verified identity allowed to inspect sign-in events and daily digests."""

    issuer: str
    subject: str
    raw_credential: str


@dataclass(frozen=True)
class StoredDigestEntry:
    """Reference digest stored for one UTC calendar day."""

    date_text: str
    event_count: int
    algorithm: str
    digest: str

    def to_dict(self) -> dict[str, object]:
        return {
            "date": self.date_text,
            "event_count": self.event_count,
            "algorithm": self.algorithm,
            "digest": self.digest,
        }


@dataclass(frozen=True)
class DailyDigestReport:
    """Computed integrity summary of one UTC calendar day's sign-in records."""

    date_text: str
    event_count: int
    algorithm: str
    digest: str
    verified: bool = False
    matches: bool | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "date": self.date_text,
            "event_count": self.event_count,
            "algorithm": self.algorithm,
            "digest": self.digest,
            "verified": self.verified,
            "matches": self.matches,
        }


@dataclass(frozen=True)
class DailyVerificationReport:
    """Outcome of comparing a day's recomputed digest against a reference digest."""

    date_text: str
    event_count: int
    algorithm: str
    expected_digest: str
    actual_digest: str
    matches: bool

    def to_http_dict(self) -> dict[str, object]:
        if self.matches:
            return {
                "date": self.date_text,
                "event_count": self.event_count,
                "algorithm": self.algorithm,
                "digest": self.actual_digest,
                "verified": True,
                "matches": True,
            }
        return {
            "error": "integrity_mismatch",
            "date": self.date_text,
            "event_count": self.event_count,
            "algorithm": self.algorithm,
            "expected_digest": self.expected_digest,
            "actual_digest": self.actual_digest,
            "matches": False,
        }


class TokenVerifier(Protocol):
    """Verifies a bearer credential and returns its verified JWT claims."""

    def verify_token(self, raw_credential: str) -> Mapping[str, object]: ...


class LoginEventSource(Protocol):
    """Reads raw sign-in events for one UTC calendar day."""

    def fetch_events(
        self, day: dt.date, bearer_credential: str | None = None
    ) -> Sequence[Mapping[str, object]]: ...


class DigestHasher(Protocol):
    """Produces a deterministic hex digest over canonical day bytes."""

    @property
    def algorithm(self) -> str: ...

    def compute(self, canonical_payload: bytes) -> str: ...


class DigestLedger(Protocol):
    """Stores and retrieves per-day integrity digests."""

    def read_entry(self, day: dt.date) -> StoredDigestEntry | None: ...

    def write_entry(self, entry: StoredDigestEntry) -> None: ...


def parse_utc_date(date_text: object) -> dt.date:
    if not isinstance(date_text, str) or not DATE_PATTERN.fullmatch(date_text):
        raise InvalidAuditRequestError("Expected a UTC date in YYYY-MM-DD format")
    try:
        return dt.date.fromisoformat(date_text)
    except ValueError as err:
        raise InvalidAuditRequestError("Invalid calendar date") from err


def utc_day_bounds_ms(day: dt.date) -> tuple[int, int]:
    start_moment = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)
    next_moment = start_moment + dt.timedelta(days=1)
    return int(start_moment.timestamp() * 1000), int(next_moment.timestamp() * 1000)


def _checked_endpoint(raw_url: str, *, allow_local_http: bool) -> urllib.parse.SplitResult:
    if not isinstance(raw_url, str) or not raw_url or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        raise ValueError("Invalid endpoint URL")
    parsed = urllib.parse.urlsplit(raw_url)
    host = (parsed.hostname or "").lower()
    if not host or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise ValueError("Endpoint URL must not carry credentials or fragments")
    if parsed.scheme == "https":
        return parsed
    if parsed.scheme == "http" and allow_local_http and LOCAL_HOST_PATTERN.fullmatch(host):
        return parsed
    raise ValueError("HTTPS is required for non-local identity endpoints")


def _http_get_json(
    raw_url: str,
    *,
    allow_local_http: bool,
    bearer_credential: str | None = None,
    timeout_seconds: float = 15.0,
) -> tuple[int, object]:
    parsed = _checked_endpoint(raw_url, allow_local_http=allow_local_http)
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    connect_host = "127.0.0.1" if host.endswith(".localhost") else host
    headers = {"Accept": "application/json", "Host": parsed.netloc}
    if bearer_credential is not None:
        headers["Authorization"] = f"Bearer {bearer_credential}"
    target_path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    try:
        if parsed.scheme == "https":
            tls_context = ssl.create_default_context()
            connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                connect_host, port, timeout=timeout_seconds, context=tls_context
            )
        else:
            connection = http.client.HTTPConnection(connect_host, port, timeout=timeout_seconds)
        with closing(connection):
            connection.request("GET", target_path, headers=headers)
            with connection.getresponse() as reply:
                status = reply.status
                raw_body = reply.read(MAX_UPSTREAM_BYTES + 1)
    except (OSError, http.client.HTTPException) as err:
        raise UpstreamEventError("Identity server connection failed") from err
    if len(raw_body) > MAX_UPSTREAM_BYTES:
        raise UpstreamEventError("Identity server response exceeded size ceiling")
    if status in (401, 403):
        return status, None
    if status != 200:
        raise UpstreamEventError(f"Identity server answered with HTTP {status}")
    try:
        return 200, json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise UpstreamEventError("Identity server did not return valid JSON") from err


def _b64url_decode(segment: str) -> bytes:
    if not segment or not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise AuditAccessError(401, "unauthorized")
    padded = segment + "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as err:
        raise AuditAccessError(401, "unauthorized") from err


def _verify_rs256_pkcs1_v15(modulus_bytes: bytes, exponent_bytes: bytes, signing_input: bytes, signature: bytes) -> bool:
    key_length = len(modulus_bytes)
    # Require at least a 2048-bit RSA modulus and an exact-length signature block.
    if key_length < 256 or len(signature) != key_length or not exponent_bytes:
        return False
    modulus_int = int.from_bytes(modulus_bytes, "big")
    exponent_int = int.from_bytes(exponent_bytes, "big")
    signature_int = int.from_bytes(signature, "big")
    if modulus_int <= 0 or exponent_int < 3 or signature_int >= modulus_int:
        return False
    encoded_int = pow(signature_int, exponent_int, modulus_int)
    actual_block = encoded_int.to_bytes(key_length, "big")
    digest_info = SHA256_DER_PREFIX + hashlib.sha256(signing_input).digest()
    padding_length = key_length - len(digest_info) - 3
    if padding_length < 8:
        return False
    expected_block = b"\x00\x01" + (b"\xff" * padding_length) + b"\x00" + digest_info
    return hmac.compare_digest(actual_block, expected_block)


class JwksRsaTokenVerifier:
    """Verifies RS256 Keycloak access tokens against the realm JWKS endpoint using stdlib only."""

    def __init__(
        self,
        *,
        jwks_url: str,
        issuer: str,
        allow_local_http: bool = False,
        clock: Callable[[], float] = time.time,
        leeway_seconds: int = CLOCK_LEEWAY_SECONDS,
        cache_ttl_seconds: float = JWKS_CACHE_TTL_SECONDS,
    ) -> None:
        _checked_endpoint(jwks_url, allow_local_http=allow_local_http)
        self._jwks_url = jwks_url
        self._issuer = issuer
        self._allow_local_http = allow_local_http
        self._clock = clock
        self._leeway = leeway_seconds
        self._cache_ttl = cache_ttl_seconds
        self._lock = threading.Lock()
        self._keys_by_kid: dict[str, tuple[bytes, bytes]] = {}
        self._expires_at = 0.0

    def _refresh_keys(self) -> None:
        status, document = _http_get_json(self._jwks_url, allow_local_http=self._allow_local_http)
        if status != 200 or not isinstance(document, dict) or not isinstance(document.get("keys"), list):
            raise UpstreamEventError("Could not load JWKS keys")
        loaded: dict[str, tuple[bytes, bytes]] = {}
        for key_entry in document["keys"]:
            if not isinstance(key_entry, dict):
                continue
            if key_entry.get("kty") != "RSA" or key_entry.get("use", "sig") != "sig":
                continue
            alg = key_entry.get("alg")
            if alg is not None and alg != "RS256":
                continue
            kid = key_entry.get("kid")
            modulus_b64 = key_entry.get("n")
            exponent_b64 = key_entry.get("e")
            if all(isinstance(part, str) and part for part in (kid, modulus_b64, exponent_b64)):
                modulus_raw = _b64url_decode(str(modulus_b64)).lstrip(b"\x00")
                exponent_raw = _b64url_decode(str(exponent_b64)).lstrip(b"\x00")
                if len(modulus_raw) >= 256 and exponent_raw:
                    loaded[str(kid)] = (modulus_raw, exponent_raw)
        if not loaded:
            raise UpstreamEventError("JWKS contains no usable RSA signing key")
        with self._lock:
            self._keys_by_kid = loaded
            self._expires_at = self._clock() + self._cache_ttl

    def _key_for(self, kid: str) -> tuple[bytes, bytes]:
        now = self._clock()
        with self._lock:
            cached = self._keys_by_kid.get(kid) if now < self._expires_at else None
        if cached is not None:
            return cached
        self._refresh_keys()
        with self._lock:
            refreshed = self._keys_by_kid.get(kid)
        if refreshed is None:
            raise AuditAccessError(401, "unauthorized")
        return refreshed

    def verify_token(self, raw_credential: str) -> Mapping[str, object]:
        if not isinstance(raw_credential, str) or raw_credential.count(".") != 2:
            raise AuditAccessError(401, "unauthorized")
        header_part, payload_part, signature_part = raw_credential.split(".")
        try:
            header = json.loads(_b64url_decode(header_part).decode("utf-8"))
            claims = json.loads(_b64url_decode(payload_part).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as err:
            raise AuditAccessError(401, "unauthorized") from err
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise AuditAccessError(401, "unauthorized")
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not header["kid"]:
            raise AuditAccessError(401, "unauthorized")
        signature_bytes = _b64url_decode(signature_part)
        modulus_bytes, exponent_bytes = self._key_for(str(header["kid"]))
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        if not _verify_rs256_pkcs1_v15(modulus_bytes, exponent_bytes, signing_input, signature_bytes):
            raise AuditAccessError(401, "unauthorized")
        kind_claim = claims.get("typ")
        if kind_claim is not None and (not isinstance(kind_claim, str) or kind_claim != "Bearer"):
            raise AuditAccessError(401, "unauthorized")
        if "events" in claims or claims.get("iss") != self._issuer:
            raise AuditAccessError(401, "unauthorized")
        now = self._clock()
        exp_claim = claims.get("exp")
        if isinstance(exp_claim, bool) or not isinstance(exp_claim, (int, float)) or not math.isfinite(exp_claim):
            raise AuditAccessError(401, "unauthorized")
        if exp_claim <= now - self._leeway:
            raise AuditAccessError(401, "unauthorized")
        for optional_claim in ("nbf", "iat"):
            if optional_claim in claims:
                moment = claims[optional_claim]
                if isinstance(moment, bool) or not isinstance(moment, (int, float)) or not math.isfinite(moment):
                    raise AuditAccessError(401, "unauthorized")
                if moment > now + self._leeway:
                    raise AuditAccessError(401, "unauthorized")
        return claims


class RoleAuthorizer:
    """Enforces that only authorized audit roles can inspect sign-in records or digests."""

    def __init__(
        self,
        *,
        expected_issuer: str,
        verifier: TokenVerifier,
        allowed_realm_roles: frozenset[str] = AUTHORIZED_REALM_ROLES,
        allowed_management_roles: frozenset[str] = AUTHORIZED_MANAGEMENT_ROLES,
    ) -> None:
        self._expected_issuer = expected_issuer
        self._verifier = verifier
        self._allowed_realm_roles = allowed_realm_roles
        self._allowed_management_roles = allowed_management_roles

    def authorize_headers(self, headers: Mapping[str, str]) -> AuthorizedCaller:
        normalized = {key.lower(): header_val for key, header_val in headers.items()}
        if normalized.get("cookie"):
            raise AuditAccessError(401, "unauthorized")
        auth_header = normalized.get("authorization") or ""
        scheme, _, raw_credential = auth_header.partition(" ")
        trimmed = raw_credential.strip()
        if scheme.lower() != "bearer" or not trimmed or " " in trimmed:
            raise AuditAccessError(401, "unauthorized")
        claims = self._verifier.verify_token(trimmed)
        issuer = claims.get("iss")
        subject = claims.get("sub")
        if issuer != self._expected_issuer or not isinstance(subject, str) or not subject:
            raise AuditAccessError(401, "unauthorized")
        if not self._carries_authorized_role(claims):
            raise AuditAccessError(403, "forbidden")
        return AuthorizedCaller(issuer=issuer, subject=subject, raw_credential=trimmed)

    def _carries_authorized_role(self, claims: Mapping[str, object]) -> bool:
        realm_access = claims.get("realm_access")
        if isinstance(realm_access, Mapping):
            realm_roles = realm_access.get("roles")
            if isinstance(realm_roles, Sequence) and not isinstance(realm_roles, (str, bytes)):
                if any(isinstance(role, str) and role in self._allowed_realm_roles for role in realm_roles):
                    return True
        resource_access = claims.get("resource_access")
        if isinstance(resource_access, Mapping):
            management = resource_access.get("realm-management")
            if isinstance(management, Mapping):
                mgmt_roles = management.get("roles")
                if isinstance(mgmt_roles, Sequence) and not isinstance(mgmt_roles, (str, bytes)):
                    if any(isinstance(role, str) and role in self._allowed_management_roles for role in mgmt_roles):
                        return True
        return False


class EventSanitizer:
    """Produces canonical sign-in event dictionaries without passwords, codes or session keys."""

    @staticmethod
    def is_forbidden_detail_key(detail_key: str) -> bool:
        lowered = detail_key.lower()
        return any(marker in lowered for marker in FORBIDDEN_DETAIL_PARTS)

    def sanitize(self, raw_event: Mapping[str, object]) -> dict[str, object] | None:
        event_type = raw_event.get("type")
        if not isinstance(event_type, str) or event_type not in SIGN_IN_EVENT_TYPES:
            return None
        raw_time = raw_event.get("time")
        if isinstance(raw_time, bool) or not isinstance(raw_time, int):
            raise UpstreamEventError("Sign-in event is missing an integer timestamp")
        raw_details = raw_event.get("details")
        clean_details: dict[str, str] = {}
        if isinstance(raw_details, Mapping):
            for detail_key, detail_val in sorted(raw_details.items(), key=lambda pair: str(pair[0])):
                key_text = str(detail_key)
                if not self.is_forbidden_detail_key(key_text) and isinstance(detail_val, str):
                    clean_details[key_text] = detail_val
        raw_id = raw_event.get("id")
        event_id = raw_id if isinstance(raw_id, str) and raw_id else ""
        return {
            "id": event_id,
            "time": raw_time,
            "type": event_type,
            "realmId": raw_event.get("realmId") if isinstance(raw_event.get("realmId"), str) else None,
            "clientId": raw_event.get("clientId") if isinstance(raw_event.get("clientId"), str) else None,
            "userId": raw_event.get("userId") if isinstance(raw_event.get("userId"), str) else None,
            "ipAddress": raw_event.get("ipAddress") if isinstance(raw_event.get("ipAddress"), str) else None,
            "error": raw_event.get("error") if isinstance(raw_event.get("error"), str) else None,
            "details": clean_details,
        }


class Sha256DigestHasher:
    """Unkeyed SHA-256 daily integrity digest strategy."""

    @property
    def algorithm(self) -> str:
        return "sha256"

    def compute(self, canonical_payload: bytes) -> str:
        return hashlib.sha256(canonical_payload).hexdigest()


class HmacSha256DigestHasher:
    """Keyed HMAC-SHA256 daily integrity digest strategy."""

    def __init__(self, key_material: bytes) -> None:
        if len(key_material) < 32:
            raise ValueError("HMAC digest key must be at least 32 bytes")
        self._key_material = bytes(key_material)

    @property
    def algorithm(self) -> str:
        return "hmac-sha256"

    def compute(self, canonical_payload: bytes) -> str:
        return hmac.new(self._key_material, canonical_payload, hashlib.sha256).hexdigest()


class JsonFileDigestLedger:
    """Stores per-day integrity digests in a mode-0600 JSON file."""

    def __init__(self, ledger_path: Path) -> None:
        self._path = Path(ledger_path)
        self._lock = threading.Lock()

    def _load_all(self) -> dict[str, dict[str, object]]:
        if not self._path.exists():
            return {}
        try:
            parsed = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise LedgerUnavailableError("Could not read digest ledger") from err
        if not isinstance(parsed, dict) or not isinstance(parsed.get("days", {}), dict):
            raise LedgerUnavailableError("Invalid digest ledger structure")
        return dict(parsed.get("days", {}))

    def read_entry(self, day: dt.date) -> StoredDigestEntry | None:
        with self._lock:
            days = self._load_all()
        record = days.get(day.isoformat())
        if record is None:
            return None
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("digest"), str)
            or not HEX_DIGEST_PATTERN.fullmatch(record["digest"])
            or not isinstance(record.get("algorithm"), str)
            or not isinstance(record.get("event_count"), int)
        ):
            raise LedgerUnavailableError("Corrupted entry in digest ledger")
        return StoredDigestEntry(
            date_text=day.isoformat(),
            event_count=int(record["event_count"]),
            algorithm=str(record["algorithm"]),
            digest=str(record["digest"]),
        )

    def write_entry(self, entry: StoredDigestEntry) -> None:
        with self._lock:
            days = self._load_all()
            days[entry.date_text] = entry.to_dict()
            serialized = json.dumps({"days": days}, indent=2, sort_keys=True) + "\n"
            parent_dir = self._path.parent
            try:
                parent_dir.mkdir(parents=True, exist_ok=True)
                descriptor, temp_name = tempfile.mkstemp(dir=str(parent_dir), prefix=".digest-ledger-")
                temp_path = Path(temp_name)
                try:
                    os.fchmod(descriptor, 0o600)
                    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                        handle.write(serialized)
                    os.replace(temp_path, self._path)
                except Exception:
                    temp_path.unlink(missing_ok=True)
                    raise
            except OSError as err:
                raise LedgerUnavailableError("Could not write digest ledger") from err


class JsonFileEventSource:
    """Reads sign-in events from a local JSON file for offline verification."""

    def __init__(self, events_path: Path) -> None:
        self._path = Path(events_path)

    def fetch_events(
        self, day: dt.date, bearer_credential: str | None = None
    ) -> Sequence[Mapping[str, object]]:
        del bearer_credential
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise UpstreamEventError("Could not read events file") from err
        records = document.get("events") if isinstance(document, dict) else document
        if not isinstance(records, list):
            raise UpstreamEventError("Events file must hold a JSON list or an object with 'events'")
        start_ms, end_ms = utc_day_bounds_ms(day)
        selected: list[Mapping[str, object]] = []
        for record in records:
            if not isinstance(record, Mapping):
                raise UpstreamEventError("Each event entry must be a JSON object")
            event_time = record.get("time")
            if not isinstance(event_time, bool) and isinstance(event_time, int) and start_ms <= event_time < end_ms:
                selected.append(record)
        return selected


class KeycloakAdminEventSource:
    """Reads sign-in events for one UTC day from Keycloak's Admin REST API."""

    def __init__(
        self,
        *,
        keycloak_url: str,
        realm: str = "platform",
        default_credential_supplier: Callable[[], str] | None = None,
        allow_local_http: bool = False,
    ) -> None:
        _checked_endpoint(keycloak_url, allow_local_http=allow_local_http)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", realm):
            raise ValueError("Invalid realm identifier")
        self._base_url = keycloak_url.rstrip("/")
        self._realm = realm
        self._credential_supplier = default_credential_supplier
        self._allow_local_http = allow_local_http

    def fetch_events(
        self, day: dt.date, bearer_credential: str | None = None
    ) -> Sequence[Mapping[str, object]]:
        supplied = self._credential_supplier() if self._credential_supplier is not None else ""
        credential = supplied or bearer_credential
        if not credential:
            raise AuditAccessError(401, "unauthorized")
        start_ms, end_ms = utc_day_bounds_ms(day)
        collected: list[Mapping[str, object]] = []
        for page_index in range(MAX_PAGES):
            offset = page_index * PAGE_SIZE
            query_pairs = [
                *[("type", kind) for kind in sorted(SIGN_IN_EVENT_TYPES)],
                ("first", str(offset)),
                ("max", str(PAGE_SIZE)),
            ]
            query_string = urllib.parse.urlencode(query_pairs)
            url = f"{self._base_url}/admin/realms/{self._realm}/events?{query_string}"
            status, payload = _http_get_json(
                url,
                allow_local_http=self._allow_local_http,
                bearer_credential=credential,
            )
            if status in (401, 403):
                code = "unauthorized" if status == 401 else "forbidden"
                raise AuditAccessError(status, code)
            if not isinstance(payload, list):
                raise UpstreamEventError("Keycloak events endpoint did not return a JSON array")
            reached_older_day = False
            for record in payload:
                if not isinstance(record, Mapping):
                    raise UpstreamEventError("Keycloak returned a non-object event entry")
                raw_time = record.get("time")
                if isinstance(raw_time, bool) or not isinstance(raw_time, int):
                    raise UpstreamEventError("Keycloak returned an event without an integer timestamp")
                if start_ms <= raw_time < end_ms:
                    collected.append(record)
                elif raw_time < start_ms:
                    reached_older_day = True
            if len(payload) < PAGE_SIZE or reached_older_day:
                break
        return collected


class LoginAuditService:
    """Domain service for reading sanitized sign-in events and computing daily integrity digests."""

    def __init__(
        self,
        *,
        event_source: LoginEventSource,
        hasher: DigestHasher,
        sanitizer: EventSanitizer | None = None,
        ledger: DigestLedger | None = None,
    ) -> None:
        self._event_source = event_source
        self._hasher = hasher
        self._sanitizer = sanitizer if sanitizer is not None else EventSanitizer()
        self._ledger = ledger

    def list_day_events(
        self, day: dt.date, *, bearer_credential: str | None = None
    ) -> list[dict[str, object]]:
        start_ms, end_ms = utc_day_bounds_ms(day)
        raw_events = self._event_source.fetch_events(day, bearer_credential=bearer_credential)
        sanitized: list[dict[str, object]] = []
        for raw_event in raw_events:
            cleaned = self._sanitizer.sanitize(raw_event)
            if cleaned is not None and start_ms <= int(cleaned["time"]) < end_ms:  # type: ignore[arg-type]
                sanitized.append(cleaned)
        sanitized.sort(
            key=lambda ev: (
                int(ev["time"]),  # type: ignore[arg-type]
                str(ev["id"]),
                str(ev["type"]),
                str(ev["userId"] or ""),
                str(ev["ipAddress"] or ""),
                str(ev["clientId"] or ""),
            )
        )
        return sanitized

    def _canonical_day_bytes(self, day: dt.date, events: Sequence[Mapping[str, object]]) -> bytes:
        envelope = {"date": day.isoformat(), "events": list(events)}
        return json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def produce_daily_digest(
        self,
        day: dt.date,
        *,
        bearer_credential: str | None = None,
        record_in_ledger: bool = False,
    ) -> DailyDigestReport:
        events = self.list_day_events(day, bearer_credential=bearer_credential)
        digest_hex = self._hasher.compute(self._canonical_day_bytes(day, events))
        if record_in_ledger:
            if self._ledger is None:
                raise LedgerUnavailableError("No digest ledger is configured")
            self._ledger.write_entry(
                StoredDigestEntry(
                    date_text=day.isoformat(),
                    event_count=len(events),
                    algorithm=self._hasher.algorithm,
                    digest=digest_hex,
                )
            )
        return DailyDigestReport(
            date_text=day.isoformat(),
            event_count=len(events),
            algorithm=self._hasher.algorithm,
            digest=digest_hex,
            verified=False,
            matches=None,
        )

    def verify_daily_digest(
        self,
        day: dt.date,
        *,
        expected_digest: str | None = None,
        bearer_credential: str | None = None,
    ) -> DailyVerificationReport:
        reference = expected_digest
        if reference is None:
            if self._ledger is None:
                raise LedgerUnavailableError("No digest ledger is configured")
            stored = self._ledger.read_entry(day)
            if stored is None:
                raise DigestNotFoundError(f"No stored digest for {day.isoformat()}")
            if stored.algorithm != self._hasher.algorithm:
                raise InvalidAuditRequestError("Digest algorithm differs from stored ledger entry")
            reference = stored.digest
        if not isinstance(reference, str) or not HEX_DIGEST_PATTERN.fullmatch(reference):
            raise InvalidAuditRequestError("expected_digest must be a 64-character lowercase hex string")
        events = self.list_day_events(day, bearer_credential=bearer_credential)
        actual = self._hasher.compute(self._canonical_day_bytes(day, events))
        matches = hmac.compare_digest(actual, reference)
        return DailyVerificationReport(
            date_text=day.isoformat(),
            event_count=len(events),
            algorithm=self._hasher.algorithm,
            expected_digest=reference,
            actual_digest=actual,
            matches=matches,
        )


def make_http_server(
    *,
    service: LoginAuditService,
    authorizer: RoleAuthorizer,
    host: str = "127.0.0.1",
    port: int = 0,
    request_timeout: float = 10.0,
) -> HTTPServer:
    """Create the HTTP server exposing `/v1/login-events` and `/v1/login-events/daily-digest`."""

    routes = {
        "/v1/login-events": "GET",
        "/v1/login-events/daily-digest": "POST",
    }

    class RequestHandler(BaseHTTPRequestHandler):
        server_version = "login_audit"
        sys_version = ""
        timeout = request_timeout

        def do_GET(self) -> None:
            self._dispatch()

        do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_GET

        def _dispatch(self) -> None:
            split_url = urllib.parse.urlsplit(self.path)
            expected_method = routes.get(split_url.path)
            if expected_method is None:
                self.close_connection = True
                self._send_json(404, {"error": "not_found"})
                return
            if self.command != expected_method:
                self.close_connection = True
                self._send_json(405, {"error": "method_not_allowed"})
                return
            try:
                body_bytes = self._read_bounded_body()
                caller = authorizer.authorize_headers(dict(self.headers.items()))
                if split_url.path == "/v1/login-events":
                    status, reply = self._handle_list_events(split_url.query, caller)
                else:
                    status, reply = self._handle_daily_digest(body_bytes, caller)
            except AuditAccessError as access_err:
                status, reply = access_err.status, {"error": access_err.code}
            except InvalidAuditRequestError:
                status, reply = 400, {"error": "bad_request"}
            except DigestNotFoundError:
                status, reply = 404, {"error": "digest_not_found"}
            except LedgerUnavailableError:
                status, reply = 400, {"error": "ledger_unavailable"}
            except OverflowError:
                self.close_connection = True
                status, reply = 413, {"error": "too_large"}
            except UpstreamEventError:
                status, reply = 502, {"error": "upstream_failed"}
            self._send_json(status, reply)

        def _read_bounded_body(self) -> bytes:
            raw_length = (self.headers.get("Content-Length") or "0").strip()
            if not raw_length.isdigit() or int(raw_length) > MAX_BODY_BYTES:
                raise OverflowError("Request body exceeds ceiling")
            byte_count = int(raw_length)
            return self.rfile.read(byte_count) if byte_count else b""

        def _handle_list_events(
            self, raw_query: str, caller: AuthorizedCaller
        ) -> tuple[int, dict[str, object]]:
            params = urllib.parse.parse_qs(raw_query, keep_blank_values=True)
            if set(params) != {"date"} or len(params["date"]) != 1:
                raise InvalidAuditRequestError("Expected exactly one date parameter")
            day = parse_utc_date(params["date"][0])
            events = service.list_day_events(day, bearer_credential=caller.raw_credential)
            return 200, {"date": day.isoformat(), "events": events}

        def _handle_daily_digest(
            self, raw_body: bytes, caller: AuthorizedCaller
        ) -> tuple[int, dict[str, object]]:
            try:
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as err:
                raise InvalidAuditRequestError("Malformed JSON body") from err
            if not isinstance(payload, dict):
                raise InvalidAuditRequestError("Request body must be a JSON object")
            allowed_keys = {"date", "expected_digest", "record_in_ledger", "verify_stored"}
            if set(payload) - allowed_keys:
                raise InvalidAuditRequestError("Unknown field in request body")
            day = parse_utc_date(payload.get("date"))
            expected_digest = payload.get("expected_digest")
            record_flag = payload.get("record_in_ledger", False)
            verify_flag = payload.get("verify_stored", False)
            if not isinstance(record_flag, bool) or not isinstance(verify_flag, bool):
                raise InvalidAuditRequestError("Boolean flags must be booleans")
            if record_flag and (verify_flag or expected_digest is not None):
                raise InvalidAuditRequestError("Cannot combine record_in_ledger with verification")
            if expected_digest is not None or verify_flag:
                ref_digest = str(expected_digest) if expected_digest is not None else None
                verification = service.verify_daily_digest(
                    day,
                    expected_digest=ref_digest,
                    bearer_credential=caller.raw_credential,
                )
                return (200 if verification.matches else 409), verification.to_http_dict()
            produced = service.produce_daily_digest(
                day,
                bearer_credential=caller.raw_credential,
                record_in_ledger=record_flag,
            )
            return 200, produced.to_dict()

        def _send_json(self, status: int, reply_body: dict[str, object]) -> None:
            encoded = json.dumps(reply_body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:
            # Never write tokens, addresses or payloads to standard error.
            del format, args

    return HTTPServer((host, port), RequestHandler)
