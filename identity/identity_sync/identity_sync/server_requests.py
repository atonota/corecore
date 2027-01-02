# SPDX-License-Identifier: MIT
"""Request parsing shared by the service endpoints: body and query checks, request ids and the rate limit.

The endpoints themselves are in `identity_sync.server`. Nothing here talks to Keycloak or the store.
"""

from __future__ import annotations

import contextvars
import io
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass

from identity_sync.metrics import PROMETHEUS_CONTENT_TYPE

DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, MAX_OFFSET = 100, 500, 1_000_000
MAX_TEAM_LENGTH = 140
_NUMBER = re.compile(r"^[0-9]{1,7}$")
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
    flag_value = payload.get(name, default)
    if not isinstance(flag_value, bool):
        raise _BadRequest
    return flag_value


def _text(payload: Mapping[str, object], name: str, *, required: bool = False, max_length: int = 150) -> str:
    text_value = payload.get(name, None if required else "")
    if not isinstance(text_value, str) or len(text_value) > max_length or (required and not text_value):
        raise _BadRequest
    return text_value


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
