"""Service HTTP endpoints. The contract is in `contracts/identity_sync.openapi.yaml`.

The server uses the Python standard-library `http.server` module. Each request runs in its own
thread, at most `MAX_REQUEST_THREADS` at once (CC-P191). Reads run side by side. Writes share one
lock and run one after another, so a slow target call holds up other writes but never a read.

Authentication rules:

- The event endpoint requires a signature covering the timestamp, execution mode, and body.
- Other endpoints require a service token. Every manually started command has an endpoint here.
- The AI agent only reads and previews. Only the approval layer initiates execution.
  After human approval, the approval layer calls with its own service token.
- Execution requests contain the preview digest. The service refuses execution if the plan changed.
"""

from __future__ import annotations

import hashlib
import contextvars
import hmac
import io
import json
import logging
import re
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from identity_sync.app import App
from identity_sync.auth import TokenRejected, Verifier
from identity_sync.metrics import PROMETHEUS_CONTENT_TYPE, MetricsExporter
from identity_sync.events import (
    ACCOUNT_DELETION,
    REQUEST_KIND,
    RESOURCE_ID,
    Event,
    EventError,
    from_keycloak,
    looks_like_keycloak,
    parse_event,
)
from identity_sync.deadline import remaining
from identity_sync.deletion_ledger import LedgerError, parse_utc_timestamp
from identity_sync.httpjson import HttpError, TransportError, deadline
from identity_sync.keycloak_admin import TRIAL_ACTIONS, InviteResult, PlanChanged
from identity_sync.mapping import Tenant, service_client_id
from identity_sync import login_reads, pipeline
from identity_sync.pipeline import PreviewChanged, deletion_replay_report, replay_report
from identity_sync.store import Busy

__all__ = ["TokenRejected", "make_server"]

MAX_BODY_BYTES = 65536
_MAX_DRAIN_BYTES = 1024 * 1024
SIGNATURE_HEADER = "X-Identity-Sync-Signature"
TIMESTAMP_HEADER = "X-Identity-Sync-Timestamp"
SIGNATURE_WINDOW_SECONDS = 300
DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, MAX_OFFSET = 100, 500, 1_000_000
MAX_TEAM_LENGTH = 140
_NUMBER = re.compile(r"^[0-9]{1,7}$")
# docs/sozlesmeler.md, section 7: a re-authentication older than this is refused.
REAUTHENTICATION_MAX_AGE_SECONDS = 300
CLOCK_SKEW_SECONDS = 30
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_TIMESTAMP = re.compile(r"^[0-9]{1,12}$")
_CONTENT_LENGTH = re.compile(r"^[0-9]{1,12}$")
_LOG = logging.getLogger("identity_sync")
# CC-P196: the edge gives every request an id. The tenant site sends the same id here. Only
# letters, digits and hyphens are taken; any other value is ignored.
REQUEST_ID_HEADER = "X-Request-Id"
REQUEST_ID_LOG_KEY = "x-request-id"
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,128}")
_CURRENT_REQUEST_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)


def request_id(header_value: object) -> str | None:
    """Return the header value when it has only letters, digits and hyphens."""
    return header_value if isinstance(header_value, str) and _REQUEST_ID.fullmatch(header_value) else None


class _RequestIdFilter(logging.Filter):
    """End each log line written during a request with the caller's request id."""

    def filter(self, record: logging.LogRecord) -> bool:
        current = _CURRENT_REQUEST_ID.get()
        if current and getattr(record, "request_id_logged", None) is None:
            record.request_id_logged = current
            # The id has no "%", so the line still formats its arguments as before.
            record.msg = f"{record.msg} {REQUEST_ID_LOG_KEY}={current}"
        return True


_LOG.addFilter(_RequestIdFilter())
RESOLUTIONS = ("completed", "abandoned")
_RESOLVE_PATH = re.compile(r"^/v1/operations/([A-Za-z0-9_-]{1,128})/resolve$")
RESOLVE_ROUTE = "/v1/operations/{operation_id}/resolve"
# A finished trial request is remembered this long, so Press can repeat it safely (G-79).
TRIAL_RESULT_KEEP_SECONDS = 86400
# The platform list holds no personal data and may be kept for a short time (AJA-459).
LOGIN_PROVIDER_CACHE_SECONDS = 30.0
# Request threads that run at once (CC-P191). A request beyond the cap waits in the connection
# queue until a thread is free.
MAX_REQUEST_THREADS = 16
# Writes that may wait for the write lock at once. A waiting write gives its thread back, so the
# waits never use up the threads the reads need. A write beyond this number gets 503 `busy`.
MAX_WAITING_WRITES = 64
# Routes that change nothing. They run beside the writes. Every other route takes the write lock.
# `/v1/linked-accounts` is a POST only to keep the person's id out of the URL.
READ_ROUTES = frozenset(
    {
        "/healthz",
        "/metrics",
        "/v1/login-providers",
        "/v1/linked-accounts",
        "/v1/dead-letters",
        "/v1/operations",
        "/v1/deletion-outcomes",
    }
)

Reply = tuple[int, object]
Query = Mapping[str, list[str]]


class _BadRequest(Exception):
    pass


class _Forbidden(Exception):
    pass


class _ApprovalUsed(Exception):
    pass


@dataclass(frozen=True)
class _TextPayload:
    text: str
    content_type: str = PROMETHEUS_CONTENT_TYPE


class _DeadlineReader(io.RawIOBase):
    """Read from the socket and bound the total request duration.

    The socket timeout resets on each read. A client sending data slowly can avoid
    that limit. This class recalculates the remaining time before every read.
    """

    def __init__(self, connection: socket.socket, deadline: float) -> None:
        super().__init__()
        self._connection = connection
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    # RawIOBase declares a wider buffer type. This reader only ever gets these two.
    def readinto(self, buffer: bytearray | memoryview) -> int:  # type: ignore[override]
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("request deadline exceeded")
        self._connection.settimeout(remaining)
        return self._connection.recv_into(buffer)


def _json_object(body: bytes) -> dict[str, object]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise _BadRequest from None
    if not isinstance(payload, dict):
        raise _BadRequest
    return payload


def _flag(payload: Mapping[str, object], name: str, *, default: bool | None = None) -> bool:
    value = payload.get(name, default)
    if not isinstance(value, bool):
        raise _BadRequest
    return value


def _text(payload: Mapping[str, object], name: str, *, required: bool = False, max_length: int = 150) -> str:
    value = payload.get(name, None if required else "")
    if not isinstance(value, str) or len(value) > max_length or (required and not value):
        raise _BadRequest
    return value


def _event_mode(query: Query) -> str:
    """Return the event request mode. An ambiguous `dry_run` value never enables execution."""
    values = query.get("dry_run", ["false"])
    if values == ["true"]:
        return "preview"
    if values == ["false"]:
        return "execute"
    raise _BadRequest


def _page(query: Query) -> tuple[int, int]:
    """Read `limit` and `offset` of a list request. A list that can grow always has a limit."""

    def number(name: str, default: int, low: int, high: int) -> int:
        values = query.get(name, [str(default)])
        if len(values) != 1 or not _NUMBER.fullmatch(values[0]) or not low <= int(values[0]) <= high:
            raise _BadRequest
        return int(values[0])

    if set(query) - {"limit", "offset"}:
        raise _BadRequest
    return number("limit", DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE), number("offset", 0, 0, MAX_OFFSET)


def _paged(name: str, rows: list, limit: int, offset: int) -> dict[str, object]:
    body: dict[str, object] = {name: rows[:limit]}
    if len(rows) > limit:
        body["next_offset"] = offset + limit
    return body


def _team_query(query: Query) -> str:
    """Read the required `team` query parameter for deletion outcomes."""
    if set(query) != {"team"}:
        raise _BadRequest
    team_values = query["team"]
    if len(team_values) != 1:
        raise _BadRequest
    team_name = team_values[0]
    if (
        not team_name
        or len(team_name) > MAX_TEAM_LENGTH
        or team_name.strip() != team_name
        or any(ord(character) < 32 or ord(character) == 127 for character in team_name)
    ):
        raise _BadRequest
    return team_name


class _RateLimiter:
    """Counts requests per client address in one-minute windows.

    The service has endpoints that need no token: the health check and the signed event
    endpoint, which reads the body before it can check the signature. The limit keeps one
    address from flooding them. Counts live in memory and are dropped when the minute ends.
    """

    def __init__(self, per_minute: int) -> None:
        self._per_minute = per_minute
        self._window = -1
        self._counts: dict[str, int] = {}
        # Request threads count at the same time.
        self._lock = threading.Lock()

    def allow(self, address: str, now: float) -> bool:
        window = int(now // 60)
        with self._lock:
            if window != self._window:
                self._window, self._counts = window, {}
            self._counts[address] = self._counts.get(address, 0) + 1
            return self._counts[address] <= self._per_minute


class _Api:
    """Endpoint application logic, independent of HTTP details."""

    def __init__(self, app: App, *, metrics: MetricsExporter | None = None) -> None:
        self._app = app
        self._settings = app.settings
        self._metrics = metrics if metrics is not None else MetricsExporter(app.store)
        self._platforms = login_reads.CatalogCache(
            self._load_platforms, seconds=LOGIN_PROVIDER_CACHE_SECONDS, clock=time.monotonic
        )

    # --- event endpoint: signed, automatic ---

    def post_event(self, body: bytes, mode: str) -> Reply:
        dry_run = mode == "preview"
        payload = _json_object(body)
        try:
            if looks_like_keycloak(payload):
                payload = from_keycloak(payload, realm_id=self._settings.realm_id, realm=self._settings.realm)
                if payload.get("type") == "ORGANIZATION_MEMBERSHIP_CREATE" and "user_id" not in payload:
                    # Keycloak omits the user from member-addition events. The service cannot process this event.
                    _LOG.warning("ignored membership event without user")
                    return (200 if dry_run else 202), {"status": "ignored", "actions": []}
            event = parse_event(payload)
        except EventError:
            raise _BadRequest from None
        result = self._app.processor.handle(event, dry_run=dry_run)
        if not dry_run:
            self._settle_queued_jobs()
        return (200 if dry_run else 202), result.to_dict()

    def _settle_queued_jobs(self) -> None:
        """Continue queued account deletion jobs after an event is handled (H-5).

        The event is already handled. A failure here must not change its reply: the job stays
        queued and the next request or event tries again. The work is bounded in time and jobs.
        """
        try:
            results = self._app.processor.settle_queued_jobs()
        except sqlite3.Error:
            _LOG.warning("queued jobs were not continued; the next event tries again")
            return
        for job_id, result in results:
            _LOG.info("settle job=%s outcome=%s", job_id, result.status)

    # --- read endpoints ---

    def post_reconcile(self, body: bytes, azp: str) -> Reply:
        """Reconcile: only operators may preview or execute an approved repair."""
        payload = _json_object(body)
        if _flag(payload, "dry_run"):
            return 200, self._app.reconcile_plan().report()
        digest = self._approval("reconcile", payload, azp)
        try:
            result = self._app.reconcile_execute(digest)
        except PreviewChanged:
            self._audit("reconcile", payload, azp, "preview_changed")
            return 409, {"error": "preview_changed"}
        self._audit("reconcile", payload, azp, "executed")
        return 200, result

    def get_dead_letters(self, query: Query) -> Reply:
        limit, offset = _page(query)
        # One row more than asked tells whether another page exists.
        letters = self._app.store.dead_letters(limit=limit + 1, offset=offset)
        return 200, _paged("dead_letters", [self._app.processor.listed(letter) for letter in letters], limit, offset)

    def get_metrics(self, query: Query, body: bytes, azp: str) -> Reply:
        """Expose dead-letter backlog and reconciliation gauges in Prometheus text format."""
        if query or body:
            raise _BadRequest
        rendered_metrics = self._metrics.render_prometheus()
        _LOG.info("read operation=read_metrics azp=%s outcome=executed", azp)
        return 200, _TextPayload(rendered_metrics)

    # --- write endpoints: previews for callers, execution only through the approval layer ---

    def _approval(self, operation: str, payload: Mapping[str, object], azp: str) -> str:
        """Validate the execution request and return the approved preview digest.

        Only a client in `execute_azp` initiates execution. The request contains the approval ID
        and preview digest. The service logs the caller, approval, and digest.
        """
        digest = self._approved_digest(operation, payload, azp)
        self._claim(operation, payload, azp, digest)
        return digest

    def _approved_digest(self, operation: str, payload: Mapping[str, object], azp: str) -> str:
        """Check who asks and the shape of the approval. Consumes nothing."""
        platform_operation = operation in {"reconcile", "replay_dead_letters", "replay_deletions"}
        allowed = self._settings.operator_azp if platform_operation else self._settings.execute_azp
        wrong_domain = azp.startswith("site-") if platform_operation else self._tenant_of(azp) is None
        if azp not in allowed or wrong_domain:
            # Check the operation's trust domain even with directly constructed Settings.
            _LOG.warning("execute operation=%s azp=%s outcome=forbidden", operation, azp)
            raise _Forbidden
        digest = _text(payload, "preview_digest", required=True, max_length=64)
        approval_id = _text(payload, "approval_id", required=True, max_length=128)
        if not _DIGEST.fullmatch(digest) or not RESOURCE_ID.fullmatch(approval_id):
            raise _BadRequest
        return digest

    def _claim(
        self,
        operation: str,
        payload: Mapping[str, object],
        azp: str,
        digest: str,
        journal: tuple[str, list[str]] | None = None,
    ) -> None:
        """Consume the approval, and open the operation journal in the same transaction.

        An approval works once. It is consumed before any external write and stays bound to
        this digest. A changed plan needs a new preview and a new approval anyway.
        """
        if not self._app.store.claim_approval(str(payload["approval_id"]), digest, operation, journal=journal):
            self._audit(operation, payload, azp, "approval_used")
            raise _ApprovalUsed

    @staticmethod
    def _audit(operation: str, payload: Mapping[str, object], azp: str, outcome: str) -> None:
        """Audit record: who requested which plan, under which approval, and the outcome."""
        _LOG.info(
            "execute operation=%s azp=%s approval_id=%s preview_digest=%s outcome=%s",
            operation,
            azp,
            payload.get("approval_id"),
            payload.get("preview_digest"),
            outcome,
        )

    def post_replay(self, body: bytes, azp: str) -> Reply:
        payload = _json_object(body)
        dry_run = _flag(payload, "dry_run")
        include_unknown = _flag(payload, "include_unknown", default=False)
        if dry_run:
            report = replay_report(self._app.processor.replay_dead_letters(dry_run=True, include_unknown=include_unknown))
            return 200, {"results": report, "preview_digest": self._app.digest(report)}
        digest = self._approval("replay_dead_letters", payload, azp)
        try:
            results = self._app.processor.replay_dead_letters(include_unknown=include_unknown, expected_digest=digest)
        except PreviewChanged:
            self._audit("replay_dead_letters", payload, azp, "preview_changed")
            return 409, {"error": "preview_changed"}
        self._audit("replay_dead_letters", payload, azp, "executed")
        return 200, {"results": replay_report(results)}

    def post_deletion_replay(self, body: bytes, azp: str) -> Reply:
        payload = _json_object(body)
        dry_run = _flag(payload, "dry_run")
        allowed_fields = {"dry_run", "since"} if dry_run else {"dry_run", "since", "preview_digest", "approval_id"}
        if set(payload) != allowed_fields:
            raise _BadRequest
        since = _text(payload, "since", required=True, max_length=32)
        try:
            parse_utc_timestamp(since)
        except ValueError:
            raise _BadRequest from None
        if dry_run:
            outcomes = self._app.processor.replay_deletions(since=since, dry_run=True)
            return 200, {
                "since": since,
                "results": deletion_replay_report(outcomes),
                "preview_digest": self._app.processor.deletion_replay_digest(since, outcomes),
            }
        digest = self._approval("replay_deletions", payload, azp)
        try:
            outcomes = self._app.processor.replay_deletions(since=since, expected_digest=digest)
        except PreviewChanged:
            self._audit("replay_deletions", payload, azp, "preview_changed")
            return 409, {"error": "preview_changed"}
        self._audit("replay_deletions", payload, azp, "executed")
        return 200, {"since": since, "results": deletion_replay_report(outcomes)}

    def post_invitation(self, body: bytes, azp: str) -> Reply:
        payload = _json_object(body)
        dry_run = _flag(payload, "dry_run")
        email = _text(payload, "email", required=True, max_length=254)
        organization_id = _text(payload, "organization_id", required=True)
        first_name, last_name = _text(payload, "first_name"), _text(payload, "last_name")
        name_fields = {
            field: _text(payload, field)
            for field in ("second_last_name", "title", "pronunciation", "language", "name_order")
            if field in payload
        }
        if name_fields.get("name_order", "auto") not in ("auto", "given_first", "family_first"):
            raise _BadRequest
        # Keycloak has one family-name field. Keep both surnames in their original order.
        family = " ".join(filter(None, (last_name, name_fields.get("second_last_name"))))
        if not _EMAIL.fullmatch(email) or not RESOURCE_ID.fullmatch(organization_id):
            raise _BadRequest
        digest = None if dry_run else self._approved_digest("invite_user", payload, azp)
        keycloak = self._app.keycloak
        self._require_own_organization(azp, organization_id)
        preview = keycloak.invite_user(email, first_name, family, organization_id, dry_run=True)
        previews = [item.to_dict() for item in preview.previews]
        # The digest also covers the request fields: one invitation's approval does not fit another.
        # It is keyed, so it cannot be used to test a guessed e-mail.
        current = self._app.digest(
            {
                "email": email.lower(),
                "first_name": first_name,
                "last_name": last_name,
                **name_fields,
                "organization_id": organization_id,
                "previews": previews,
            }
        )
        if dry_run:
            return 200, {"subject": preview.subject, "previews": previews, "preview_digest": current}
        if digest != current:
            self._claim("invite_user", payload, azp, digest)  # a refused approval is spent too
            self._audit("invite_user", payload, azp, "preview_changed")
            return 409, {"error": "preview_changed"}
        # The approval and the journal are written together. A crash after this line leaves
        # the operation on record, so the spent approval is never the only trace.
        self._claim("invite_user", payload, azp, digest, (organization_id, [item.operation for item in preview.previews]))
        return self._run_invitation(payload, azp, email, first_name, family, organization_id, preview)

    def _run_invitation(
        self,
        payload: Mapping[str, object],
        azp: str,
        email: str,
        first_name: str,
        last_name: str,
        organization_id: str,
        preview: InviteResult,
    ) -> Reply:
        """Run an approved invitation and keep a step journal.

        Each step is recorded as `writing` before its request leaves. If the process stops,
        the journal shows which step may have happened. A human then checks Keycloak and
        resolves the operation. The journal is keyed by the approval id and stores no e-mail.
        """
        store = self._app.store
        operation_id = str(payload["approval_id"])
        if preview.subject:
            store.operation_subject(operation_id, preview.subject)
        try:
            # The service runs only the approved plan. If the plan changed, it writes nothing.
            result = self._app.keycloak.invite_user(
                email,
                first_name,
                last_name,
                organization_id,
                expected_previews=preview.previews,
                on_step=lambda step, status: store.operation_step(operation_id, step, status),
                on_subject=lambda subject: store.operation_subject(operation_id, subject),
            )
        except PlanChanged:
            store.operation_resolve(operation_id, "plan_changed")  # no step was started
            self._audit("invite_user", payload, azp, "preview_changed")
            return 409, {"error": "preview_changed"}
        except HttpError:
            store.operation_finish(operation_id, "failed")
            self._audit("invite_user", payload, azp, "upstream_failed")
            raise
        except TransportError:
            store.operation_finish(operation_id, "unknown")
            self._audit("invite_user", payload, azp, "unknown")
            raise
        store.operation_finish(operation_id, "done")
        self._audit("invite_user", payload, azp, "executed")
        return 200, {"subject": result.subject, "previews": [item.to_dict() for item in result.previews]}

    # --- account deletion (docs/sozlesmeler.md, section 7; PROJE-KAYDI.md, O-27) ---

    def post_account_deletion(self, body: bytes, azp: str, now: float) -> Reply:
        """Record and run the account deletion flow for one user. Only Press calls this.

        The customer asks for the deletion on Press. Press re-authenticates the customer in
        Keycloak and sends the time of that login. That fresh login is the owner's consent,
        so there is no preview and no approval id here.

        The request is recorded before the first write and goes through the same pipeline as a
        Keycloak event: queued when a step fails, continued from that step by hand or when Press
        sends the request again. The request id is a keyed digest of the account, so the same
        account is always the same job and the finished record does not name the user.
        """
        payload = _json_object(body)
        if set(payload) != {"issuer", "subject", "reauthenticated_at"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        issuer = _text(payload, "issuer", required=True, max_length=512)
        reauthenticated_at = payload["reauthenticated_at"]
        if not RESOURCE_ID.fullmatch(subject) or issuer != self._settings.issuer:
            raise _BadRequest
        if isinstance(reauthenticated_at, bool) or not isinstance(reauthenticated_at, int):
            raise _BadRequest
        request = self._app.processor.account_job(subject, time=int(now * 1000))
        request_id = request.id
        age = now - reauthenticated_at
        if age > REAUTHENTICATION_MAX_AGE_SECONDS or age < -CLOCK_SKEW_SECONDS:
            self._audit_deletion(azp, request_id, "reauthentication_required")
            return 403, {"error": "reauthentication_required"}
        # The whole request waits at most the anonymize timeout for the targets, after the wait for
        # the work lock. Press waits longer than that (H-5). A step cut short stays queued and a later
        # event or request continues the job.
        with deadline(self._settings.anonymize_timeout, grace=pipeline.RECORD_GRACE_SECONDS):
            result = self._app.processor.handle(request)
        self._audit_deletion(azp, request_id, result.status)
        return 200, {"status": result.status, "request_id": request_id, "actions": list(result.actions)}

    @staticmethod
    def _audit_deletion(azp: str, request_id: str, outcome: str) -> None:
        # The log names the request, never the person.
        _LOG.info("execute operation=delete_account azp=%s request_id=%s outcome=%s", azp, request_id, outcome)

    def get_deletion_outcomes(self, query: Query, body: bytes, azp: str) -> Reply:
        """List completed deletion outcomes of one Press company team. Only Press calls this."""
        if body:
            raise _BadRequest
        team_name = _team_query(query)
        outcomes = self._app.store.deletion_outcomes(team_name)
        _LOG.info("read operation=list_deletion_outcomes azp=%s outcome=executed", azp)
        return 200, {"outcomes": outcomes}

    # --- recovery key removal (AJA-420, design in AJA-426) ---

    def post_recovery_key_removal(self, body: bytes, azp: str, now: float) -> Reply:
        """Remove the old strong keys of a user after an approved recovery. Only Press calls this.

        A reviewer who is not the account owner approved the recovery record on Press. Press sends
        the record name and the approval time. The service removes the passkeys and hardware keys
        set up before that time and ends the user's Keycloak sessions. The call is repeatable.
        """
        payload = _json_object(body)
        if set(payload) != {"issuer", "subject", "review_id", "approved_at"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        issuer = _text(payload, "issuer", required=True, max_length=512)
        review_id = _text(payload, "review_id", required=True, max_length=128)
        approved_at = payload["approved_at"]
        if not RESOURCE_ID.fullmatch(subject) or not RESOURCE_ID.fullmatch(review_id) or issuer != self._settings.issuer:
            raise _BadRequest
        if isinstance(approved_at, bool) or not isinstance(approved_at, int):
            raise _BadRequest
        if approved_at <= 0 or approved_at > now + CLOCK_SKEW_SECONDS:
            raise _BadRequest
        # All Keycloak calls of one request share the anonymize timeout, like the deletion route
        # (AJA-4335). Each call also keeps its own timeout. When the time is up, the next call is
        # not sent and the sessions stay. Press may call again.
        with deadline(self._settings.anonymize_timeout):
            try:
                removed = self._app.keycloak.remove_recovery_keys(subject, approved_at * 1000)
            except (HttpError, TransportError):
                outcome = "deadline_passed" if remaining() == 0 else "upstream_failed"
                self._audit_key_removal(azp, review_id, outcome)
                raise
        self._audit_key_removal(azp, review_id, "done", removed)
        return 200, {"status": "done", "removed": removed}

    @staticmethod
    def _audit_key_removal(azp: str, review_id: str, outcome: str, removed: int | None = None) -> None:
        # The log names the review record, never the person.
        suffix = "" if removed is None else f" removed={removed}"
        _LOG.info(
            "execute operation=remove_recovery_keys azp=%s request_id=%s outcome=%s%s", azp, review_id, outcome, suffix
        )

    # --- trial accounts (G-79, design in AJA-3547, decision in AJA-3554) ---

    def post_trial_signup(self, body: bytes, azp: str) -> Reply:
        """Open a trial account or send its link again. Only the Press background job calls this.

        This endpoint does not pass the approval layer (docs/contracts.md, section 10). The
        approval is the email owner opening the link. The account gets no password, role, group or
        Organization. An existing account is never changed: an unverified one only gets the link
        again, a verified or disabled one gets nothing. A repeated `request_id` does no work again.
        """
        payload = _json_object(body)
        if set(payload) != {"email", "request_id"}:
            raise _BadRequest
        email = _text(payload, "email", required=True, max_length=254).strip().lower()
        request_id = _text(payload, "request_id", required=True, max_length=128)
        if not _EMAIL.fullmatch(email) or not RESOURCE_ID.fullmatch(request_id):
            raise _BadRequest
        # The log carries a keyed digest of the address. Nobody without the key can test a guess.
        email_digest = self._app.digest({"trial_email": email})
        store = self._app.store
        if (status := store.trial_signup(request_id)) is not None:
            self._audit_trial(azp, request_id, email_digest, f"{status} repeated=true")
            return 200, {"status": status, "request_id": request_id}
        keycloak = self._app.keycloak
        try:
            user = keycloak.find_user_by_email(email)
            if user is None:
                subject = keycloak.create_trial_user(email)
                status = "created"
            elif self._is_open_trial_account(user):
                subject = str(user["id"])
                status = "resent"
            else:
                subject, status = None, "skipped"
            if subject is not None:
                redirect = self._settings.trial_redirect_uri
                keycloak.send_execute_actions_email(
                    subject,
                    TRIAL_ACTIONS,
                    client_id=self._settings.trial_client_id if redirect else None,
                    redirect_uri=redirect or None,
                    lifespan=self._settings.trial_link_lifespan,
                )
        except (HttpError, TransportError):
            self._audit_trial(azp, request_id, email_digest, "upstream_failed")
            raise
        store.record_trial_signup(request_id, status, keep_seconds=TRIAL_RESULT_KEEP_SECONDS)
        self._audit_trial(azp, request_id, email_digest, status)
        return 200, {"status": status, "request_id": request_id}

    def _is_open_trial_account(self, user: Mapping[str, object]) -> bool:
        """An account the trial flow may have opened: enabled, unverified, and not set up yet.

        An invited account is unverified too. Its invitation link asks for a one-time code as
        well, so a trial link would skip that step. A member of an Organization, or an account
        with any credential, gets nothing.
        """
        if user.get("enabled") is not True or user.get("emailVerified") is not False:
            return False
        subject = str(user["id"])
        keycloak = self._app.keycloak
        return not keycloak.list_user_organizations(subject) and not keycloak.list_credentials(subject)

    @staticmethod
    def _audit_trial(azp: str, request_id: str, email_digest: str, outcome: str) -> None:
        # The log names the request and a keyed digest, never the person.
        _LOG.info(
            "execute operation=trial_signup azp=%s request_id=%s email_digest=%s outcome=%s",
            azp,
            request_id,
            email_digest,
            outcome,
        )

    # --- sessions: called by platform_core sites, not by the approval flow ---

    def post_revoke_session(self, body: bytes, azp: str) -> Reply:
        """End one Keycloak session (docs/sozlesmeler.md, section 7). Repeatable.

        A site may only end a session of a member of its own organization. The tenant comes from
        the token's `azp`, never from the body. The session must belong to the named user.
        """
        payload = _json_object(body)
        if set(payload) != {"sid", "subject"}:
            raise _BadRequest
        sid = _text(payload, "sid", required=True, max_length=128)
        subject = _text(payload, "subject", required=True, max_length=128)
        if not RESOURCE_ID.fullmatch(sid) or not RESOURCE_ID.fullmatch(subject):
            raise _BadRequest
        keycloak = self._app.keycloak
        try:
            tenant = self._tenant_of(azp)
            if tenant is None or not self._is_member(subject, tenant.organization):
                _LOG.warning("execute operation=revoke_session azp=%s outcome=forbidden", azp)
                raise _Forbidden
            # A session that is not in the user's list is already closed, or it belongs to
            # someone else. Either way nothing is deleted and the answer is the same.
            if sid in keycloak.list_user_session_ids(subject):
                keycloak.delete_session(sid)
        except (HttpError, TransportError):
            _LOG.warning("execute operation=revoke_session azp=%s outcome=upstream_failed", azp)
            raise
        # The session id is not a secret, but it is not needed in the log either.
        _LOG.info("execute operation=revoke_session azp=%s outcome=executed", azp)
        return 200, {"sid": sid, "revoked": True}

    # --- `atonota_login` reads: called by platform_core sites (AJA-459) ---

    def get_login_providers(self, body: bytes, azp: str) -> Reply:
        """The sign-in platforms the calling tenant may show. The request names no person.

        The tenant comes from the token's `azp`. General platforms and the platforms of the
        tenant's own organization are listed. A platform of another tenant is never named.
        """
        if body:
            raise _BadRequest
        tenant = self._login_tenant("list_login_providers", azp)
        try:
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
        except (HttpError, TransportError):
            _LOG.warning("read operation=list_login_providers azp=%s outcome=upstream_failed", azp)
            raise
        _LOG.info("read operation=list_login_providers azp=%s outcome=executed", azp)
        return 200, login_reads.provider_list(platforms)

    def post_linked_accounts(self, body: bytes, azp: str) -> Reply:
        """The tenant's platforms with a `linked` flag for one member, and the count of local sign-in ways.

        The person must be a member of the calling tenant's organization. An unknown person and
        a member of another tenant get the same 403. The reply is never kept.
        """
        payload = _json_object(body)
        if set(payload) != {"subject"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        if not RESOURCE_ID.fullmatch(subject):
            raise _BadRequest
        tenant = self._login_tenant("list_linked_accounts", azp)
        keycloak = self._app.keycloak
        try:
            if not self._is_member(subject, tenant.organization):
                _LOG.warning("read operation=list_linked_accounts azp=%s outcome=forbidden", azp)
                raise _Forbidden
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
            reply = login_reads.linked_accounts(
                platforms, keycloak.list_federated_identities(subject), keycloak.list_credentials(subject)
            )
        except (HttpError, TransportError):
            _LOG.warning("read operation=list_linked_accounts azp=%s outcome=upstream_failed", azp)
            raise
        # The log names the endpoint, the caller and the result, never the person.
        _LOG.info("read operation=list_linked_accounts azp=%s outcome=executed", azp)
        return 200, reply

    def post_unlink_account(self, body: bytes, azp: str) -> Reply:
        """Remove one platform link of a member (AJA-473). The reply is the new linked-account list.

        The person must be a member of the calling tenant's organization. The platform must be in the
        tenant's list; another tenant's platform and an unknown one get the same 400. A platform that
        is not linked changes nothing. The last way to sign in is kept and the reply is 409.
        """
        payload = _json_object(body)
        if set(payload) != {"subject", "provider"}:
            raise _BadRequest
        subject = _text(payload, "subject", required=True, max_length=128)
        provider = payload.get("provider")
        if not RESOURCE_ID.fullmatch(subject) or not isinstance(provider, str) or not login_reads.ALIAS.fullmatch(provider):
            raise _BadRequest
        operation = "unlink_account"
        tenant = self._login_tenant(operation, azp)
        keycloak = self._app.keycloak
        try:
            if not self._is_member(subject, tenant.organization):
                _LOG.warning("write operation=%s azp=%s outcome=forbidden", operation, azp)
                raise _Forbidden
            platforms = login_reads.visible_to(self._platforms.get(), tenant.organization)
            if provider not in {platform.alias for platform in platforms}:
                _LOG.warning("write operation=%s azp=%s outcome=unknown_platform", operation, azp)
                raise _BadRequest
            federated = keycloak.list_federated_identities(subject)
            credentials = keycloak.list_credentials(subject)
            if any(row.get("identityProvider") == provider for row in federated):
                if login_reads.remaining_ways_in(platforms, federated, credentials, provider) == 0:
                    _LOG.warning("write operation=%s azp=%s outcome=last_sign_in_method", operation, azp)
                    return 409, {"error": "last_sign_in_method"}
                keycloak.delete_federated_identity(subject, provider)
                federated = keycloak.list_federated_identities(subject)
                outcome = "executed"
            else:
                outcome = "not_linked"
            reply = login_reads.linked_accounts(platforms, federated, credentials)
        except (HttpError, TransportError):
            _LOG.warning("write operation=%s azp=%s outcome=upstream_failed", operation, azp)
            raise
        # The log names the endpoint, the caller and the result, never the person or the platform.
        _LOG.info("write operation=%s azp=%s outcome=%s", operation, azp, outcome)
        return 200, reply

    def _login_tenant(self, operation: str, azp: str) -> Tenant:
        tenant = self._tenant_of(azp)
        if tenant is None:
            _LOG.warning("read operation=%s azp=%s outcome=forbidden", operation, azp)
            raise _Forbidden
        return tenant

    def _load_platforms(self) -> tuple[login_reads.Platform, ...]:
        keycloak = self._app.keycloak
        aliases: dict[str, str | None] = {}

        def organization_alias(organization_id: str) -> str | None:
            if organization_id not in aliases:
                organization = keycloak.get_organization(organization_id)
                aliases[organization_id] = organization.alias if organization is not None else None
            return aliases[organization_id]

        return login_reads.catalog(keycloak.list_identity_providers(), organization_alias)

    def _tenant_of(self, azp: str) -> Tenant | None:
        """The tenant whose service client is calling. The tenant comes from the token, never from the body.

        Only `site-<tenant>-service` maps to a tenant. The browser client `site-<tenant>` does not.
        """
        return next((tenant for tenant in self._settings.tenants if service_client_id(tenant.name) == azp), None)

    def _require_own_organization(self, azp: str, organization_id: str) -> None:
        """A tenant site may only invite into its own organization.

        The execute list holds the tenant site clients. Without this check the site of one
        tenant could add users to the organization of another tenant. A caller that is not
        a tenant site (a preview client) is not bound to a tenant.
        """
        tenant = self._tenant_of(azp)
        if tenant is None:
            if azp in self._settings.execute_azp:
                # Listed to execute but bound to no tenant: nobody's organization is its own.
                _LOG.warning("execute operation=invite_user azp=%s outcome=forbidden", azp)
                raise _Forbidden
            return  # a preview client reads for the whole platform
        organization = self._app.keycloak.get_organization(organization_id)
        if organization is None or organization.alias != tenant.organization:
            _LOG.warning("execute operation=invite_user azp=%s outcome=forbidden", azp)
            raise _Forbidden

    def _is_member(self, subject: str, organization_alias: str) -> bool:
        keycloak = self._app.keycloak
        if keycloak.get_user(subject) is None:
            return False
        return any(org.alias == organization_alias for org in keycloak.list_user_organizations(subject))

    # --- unfinished multi-step work ---

    def get_operations(self, query: Query) -> Reply:
        limit, offset = _page(query)
        return 200, _paged("operations", self._app.store.operations(limit=limit + 1, offset=offset), limit, offset)

    def post_resolve_operation(self, operation_id: str, body: bytes, azp: str) -> Reply:
        """Close an unfinished operation after a human settled it on the target.

        This changes only the local journal. Only the approval layer may call it.
        """
        payload = _json_object(body)
        if azp not in self._settings.execute_azp or self._tenant_of(azp) is None:
            # A refused caller is not trusted with anything. The id it sent is not logged:
            # it may be any text, for example a customer number put there by mistake.
            _LOG.warning("execute operation=resolve_operation azp=%s outcome=forbidden", azp)
            raise _Forbidden
        resolution = _text(payload, "resolution", required=True, max_length=20)
        if resolution not in RESOLUTIONS:
            raise _BadRequest
        organization_id = self._app.store.operation_organization(operation_id)
        if organization_id is None:
            return 404, {"error": "not_found"}
        self._require_own_organization(azp, organization_id)
        if not self._app.store.operation_resolve(operation_id, resolution):
            return 404, {"error": "not_found"}
        _LOG.info(
            "execute operation=resolve_operation azp=%s operation_id=%s resolution=%s outcome=executed",
            azp,
            operation_id,
            resolution,
        )
        return 200, {"operation_id": operation_id, "state": "resolved", "resolution": resolution}


class _ThreadedHTTPServer(ThreadingHTTPServer):
    """Run each request in its own thread, at most `max_threads` at once (CC-P191).

    The accept loop waits for a free thread before it takes the next connection. Extra clients
    wait in the connection queue. The queue admits the supported burst of twenty clients:
    TCPServer's backlog of five can drop connections before HTTP dispatch.

    A request that waits for the write lock hands its slot back with `lend_slot()` and takes a
    slot again with `return_slot()` before it runs. So only running requests count against the cap.
    """

    request_queue_size = 128
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        request_handler: type[BaseHTTPRequestHandler],
        *,
        max_threads: int,
        on_thread_end: Callable[[], None],
    ) -> None:
        if max_threads < 1:
            raise ValueError("max_threads must be at least 1")
        self._slots = threading.BoundedSemaphore(max_threads)
        self._on_thread_end = on_thread_end
        self._stopping = threading.Event()
        super().__init__(address, request_handler)

    def process_request(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        # Poll, so `shutdown()` still ends the accept loop while every thread is busy.
        while not self._slots.acquire(timeout=0.05):
            if self._stopping.is_set():
                self.shutdown_request(request)
                return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            try:
                self._on_thread_end()
            finally:
                self._slots.release()

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    def lend_slot(self) -> None:
        self._slots.release()

    def return_slot(self) -> None:
        self._slots.acquire()

    def shutdown(self) -> None:
        self._stopping.set()
        super().shutdown()


def make_server(
    app: App,
    verifier: Verifier,
    *,
    host: str,
    port: int,
    request_timeout: float = 10.0,
    clock: Callable[[], float] = time.time,
    max_threads: int = MAX_REQUEST_THREADS,
) -> HTTPServer:
    """Build the server. `verifier` verifies service tokens and raises `TokenRejected` on failure.

    `request_timeout` is the total time allowed to read one request's headers and body.
    The unit is seconds. `clock` checks the signature time window.
    `max_threads` is the number of requests that run at once.
    """
    api = _Api(app)
    # Writes run one after another, as on the serial server before CC-P191.
    write_lock = threading.Lock()
    waiting_writes = threading.BoundedSemaphore(MAX_WAITING_WRITES)
    settings = app.settings
    secret = settings.webhook_secret.encode("utf-8")
    TokenHandler = Callable[[bytes, str], Reply]
    token_routes: dict[str, tuple[str, TokenHandler]] = {
        "/v1/reconcile": ("POST", api.post_reconcile),
        "/v1/dead-letters/replay": ("POST", api.post_replay),
        "/v1/deletions/replay": ("POST", api.post_deletion_replay),
        "/v1/invitations": ("POST", api.post_invitation),
        "/v1/sessions/revoke": ("POST", api.post_revoke_session),
        "/v1/login-providers": ("GET", api.get_login_providers),
        "/v1/linked-accounts": ("POST", api.post_linked_accounts),
        "/v1/linked-accounts/unlink": ("POST", api.post_unlink_account),
        "/v1/account-deletions": ("POST", lambda body, azp: api.post_account_deletion(body, azp, clock())),
        "/v1/recovery-key-removals": ("POST", lambda body, azp: api.post_recovery_key_removal(body, azp, clock())),
        "/v1/trial-signups": ("POST", api.post_trial_signup),
    }
    # Routes for platform_core site clients. Every other token route is for the preview and approval flow.
    # Read-only lists. They take paging values from the query.
    list_routes = {"/v1/dead-letters": api.get_dead_letters, "/v1/operations": api.get_operations}
    limiter = _RateLimiter(settings.rate_limit)
    # Each of these routes has its own caller list. The trial list may share the Press client with
    # the deletion list. It never shares a client with the execute, preview, session or operator lists.
    # The `atonota_login` reads are open to the tenant site clients only (AJA-459).
    special_routes = {
        "/v1/sessions/revoke": settings.session_azp,
        "/v1/login-providers": settings.session_azp,
        "/v1/linked-accounts": settings.session_azp,
        "/v1/linked-accounts/unlink": settings.session_azp,
        "/v1/account-deletions": settings.deletion_azp,
        "/v1/deletion-outcomes": settings.deletion_azp,
        # Press removes the old keys after an approved recovery. This is narrower than a deletion.
        "/v1/recovery-key-removals": settings.deletion_azp,
        # G-79: Press asks for a trial account. No approval layer: the email owner opens the link.
        "/v1/trial-signups": settings.trial_azp,
    }
    operator_routes = {
        "/metrics",
        "/v1/reconcile",
        "/v1/dead-letters/replay",
        "/v1/deletions/replay",
        "/v1/dead-letters",
        "/v1/operations",
    }
    methods = {
        "/healthz": "GET",
        "/metrics": "GET",
        "/v1/events": "POST",
        "/v1/deletion-outcomes": "GET",
        **{path: route[0] for path, route in token_routes.items()},
    }
    methods.update(dict.fromkeys(list_routes, "GET"))

    def route_name(path: str) -> str:
        """The name a log line uses for a request path.

        A known route is named by its template. Every other path is `unknown`: a client may
        put anything into a path, for example an e-mail address, and the log must not keep it.
        """
        if path in methods:
            return path
        if _RESOLVE_PATH.fullmatch(path):
            return RESOLVE_ROUTE
        return "unknown"

    class RequestHandler(BaseHTTPRequestHandler):
        server_version = "identity_sync"
        sys_version = ""
        # A client that stops reading must not block the server while it writes.
        timeout = request_timeout

        def setup(self) -> None:
            super().setup()
            # A thread is held while a request is read. A total deadline bounds header and body reads.
            self.rfile.close()
            deadline = time.monotonic() + request_timeout
            self.rfile = io.BufferedReader(_DeadlineReader(self.connection, deadline))

        def do_GET(self) -> None:
            token = _CURRENT_REQUEST_ID.set(request_id(self.headers.get(REQUEST_ID_HEADER)))
            try:
                status, body = self._guarded()
                if isinstance(body, _TextPayload):
                    raw = body.text.encode("utf-8")
                    content_type = body.content_type
                else:
                    raw = json.dumps(body).encode("utf-8")
                    content_type = "application/json"
                self.connection.settimeout(request_timeout)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)
            finally:
                _CURRENT_REQUEST_ID.reset(token)

        do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_GET

        def _guarded(self) -> Reply:
            parts = urlsplit(self.path)
            if not limiter.allow(self.client_address[0], clock()):
                self.close_connection = True  # the body was not read
                return 429, {"error": "rate_limited"}
            try:
                return self._respond(parts.path, parse_qs(parts.query, keep_blank_values=True))
            except _BadRequest:
                return 400, {"error": "bad_request"}
            except _Forbidden:
                return 403, {"error": "forbidden"}
            except _ApprovalUsed:
                return 409, {"error": "approval_used"}
            except Busy:
                # Another process is handling an event. The caller must retry.
                return 503, {"error": "busy"}
            except (sqlite3.Error, LedgerError):
                _LOG.error("storage failed on %s", route_name(parts.path))
                return 500, {"error": "storage_failed"}
            except (HttpError, TransportError) as error:
                _LOG.error("upstream failed on %s: %s", route_name(parts.path), error)
                return 502, {"error": "upstream_failed"}

        def _respond(self, path: str, query: Query) -> Reply:
            expected = methods.get(path)
            resolve = _RESOLVE_PATH.fullmatch(path)
            if expected is None and resolve is not None:
                expected = "POST"
            if expected is None:
                self.close_connection = True  # the body was not read
                return 404, {"error": "not_found"}
            if self.command != expected:
                self.close_connection = True
                return 405, {"error": "method_not_allowed"}
            if path == "/healthz":
                return 200, {"status": "ok"}
            body = self._read_body()
            if body is None:
                return 413, {"error": "too_large"}
            # Authenticate before interpreting the body, and before waiting for the write lock.
            if path == "/v1/events":
                mode = _event_mode(query)
                if not self._signature_ok(body, mode):
                    return 401, {"error": "bad_signature"}
                return self._write(lambda: api.post_event(body, mode))
            azp = self._caller()
            if azp is None:
                return 401, {"error": "unauthorized"}
            allowed = settings.operator_azp if path in operator_routes else special_routes.get(path, settings.staff_azp)
            if azp not in allowed or (path in operator_routes and azp.startswith("site-")):
                _LOG.warning("access route=%s azp=%s outcome=forbidden", route_name(path), azp)
                return 403, {"error": "forbidden"}
            call = self._handler(path, query, body, azp, resolve)
            return call() if path in READ_ROUTES else self._write(call)

        @staticmethod
        def _handler(
            path: str, query: Query, body: bytes, azp: str, resolve: re.Match[str] | None
        ) -> Callable[[], Reply]:
            if resolve is not None:
                return lambda: api.post_resolve_operation(resolve.group(1), body, azp)
            if path == "/metrics":
                return lambda: api.get_metrics(query, body, azp)
            if path == "/v1/deletion-outcomes":
                return lambda: api.get_deletion_outcomes(query, body, azp)
            if path in list_routes:
                return lambda: list_routes[path](query)
            return lambda: token_routes[path][1](body, azp)

        def _write(self, call: Callable[[], Reply]) -> Reply:
            """Run a write under the shared write lock, one write at a time (CC-P191).

            While it waits, the request gives its thread slot back, so reads keep running.
            """
            if not waiting_writes.acquire(blocking=False):
                return 503, {"error": "busy"}
            server = self.server
            try:
                server.lend_slot()
                try:
                    write_lock.acquire()
                finally:
                    server.return_slot()
            finally:
                waiting_writes.release()
            try:
                if server.stopping:
                    # The server is shutting down. A write that waited must not start now.
                    return 503, {"error": "busy"}
                return call()
            finally:
                write_lock.release()

        def _read_body(self) -> bytes | None:
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                length = 0
            else:
                length = int(raw_length) if _CONTENT_LENGTH.fullmatch(raw_length.strip()) else -1
            if 0 <= length <= MAX_BODY_BYTES:
                body = self.rfile.read(length)
                if len(body) != length:
                    raise _BadRequest  # the client closed the connection before completing the body
                return body
            if 0 < length <= _MAX_DRAIN_BYTES:
                self.rfile.read(length)  # drain the body so the client can read the response
            else:
                self.close_connection = True
            return None

        def _signature_ok(self, body: bytes, mode: str) -> bool:
            """Check the signature, time window, and single use.

            The signed content is `<timestamp>.<mode>.<body>`. Mode is `execute` or `preview`.
            This prevents a preview signature from authorizing execution.
            """
            given = self.headers.get(SIGNATURE_HEADER, "")
            timestamp = self.headers.get(TIMESTAMP_HEADER, "")
            if not secret or not _TIMESTAMP.fullmatch(timestamp):
                return False
            message = f"{timestamp}.{mode}.".encode("ascii") + body
            expected = "sha256=" + hmac.new(secret, message, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
                return False
            now = clock()
            if abs(now - int(timestamp)) > SIGNATURE_WINDOW_SECONDS:
                return False
            # A signature cannot be reused. Keep its record until the time window ends.
            expires_at = int(timestamp) + SIGNATURE_WINDOW_SECONDS + 1
            return app.store.claim_signature(expected, now=now, expires_at=expires_at)

        def _caller(self) -> str | None:
            """Verify the token and return the calling client's `azp` value."""
            # Reject requests containing both a cookie and a token (`docs/sozlesmeler.md`, section 3).
            if self.headers.get("Cookie"):
                return None
            scheme, _, token = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                return None
            try:
                claims = verifier(token.strip())
            except TokenRejected:
                return None
            except Exception as error:  # reject the request even if the verifier crashes
                _LOG.error("token verifier failed: %s", type(error).__name__)
                return None
            azp = claims.get("azp") if isinstance(claims, Mapping) else None
            return azp if isinstance(azp, str) and azp else None

        def log_message(self, format: str, *args: object) -> None:
            # The log carries the name of the route and the numeric status. Nothing the client
            # wrote is logged: no raw path, no id from the path, no query, no body.
            # A broken request has no `path` yet.
            status = str(args[1]) if len(args) > 1 else ""
            route = route_name(urlsplit(getattr(self, "path", "")).path)
            _LOG.info("%s %s", route, status if status.isdigit() else "-")

    return _ThreadedHTTPServer(
        (host, port), RequestHandler, max_threads=max_threads, on_thread_end=app.store.release_thread_connection
    )
