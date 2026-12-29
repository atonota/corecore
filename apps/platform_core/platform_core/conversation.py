"""Shared, non-authorizing correlation for tenant AI records."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import hashlib
import re
import secrets

import frappe

CONVERSATION_HEADER = "Mcp-Conversation-Id"
DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_ACTIVE_CONVERSATION_ATTR = "ai_conversation_id"


def is_digest(candidate: object) -> bool:
	"""Return true when `candidate` is a 64-character lowercase SHA-256 hex digest."""
	return isinstance(candidate, str) and bool(DIGEST_PATTERN.fullmatch(candidate))


def new_session_id() -> str:
	"""Generate a fresh conversation SHA-256 digest without raw client input."""
	return hashlib.sha256(secrets.token_bytes(32)).hexdigest()


def session_id() -> str | None:
	"""Return the active bound conversation digest, or hash the optional client header."""
	local_state = getattr(frappe, "local", None)
	if local_state is not None:
		bound_digest = getattr(local_state, _ACTIVE_CONVERSATION_ATTR, None)
		if is_digest(bound_digest):
			return bound_digest
	header = frappe.get_request_header(CONVERSATION_HEADER) if getattr(frappe, "request", None) else None
	return hashlib.sha256(header.encode()).hexdigest() if header else None


@contextmanager
def bind(digest: str | None = None) -> Iterator[str]:
	"""Bind one conversation digest across every step and worker thread of a turn."""
	if digest is not None:
		if not is_digest(digest):
			raise ValueError("conversation digest must be a 64-character lowercase SHA-256 hex string")
		active_digest = digest
	else:
		active_digest = session_id() or new_session_id()
	local_state = getattr(frappe, "local", None)
	had_previous = local_state is not None and hasattr(local_state, _ACTIVE_CONVERSATION_ATTR)
	previous_digest = getattr(local_state, _ACTIVE_CONVERSATION_ATTR, None) if local_state is not None else None
	if local_state is not None:
		setattr(local_state, _ACTIVE_CONVERSATION_ATTR, active_digest)
	try:
		yield active_digest
	finally:
		current_local = getattr(frappe, "local", None)
		if current_local is not None:
			if had_previous:
				setattr(current_local, _ACTIVE_CONVERSATION_ATTR, previous_digest)
			else:
				setattr(current_local, _ACTIVE_CONVERSATION_ATTR, None)


def _trace_indexing_configured() -> bool:
	local_conf = getattr(getattr(frappe, "local", None), "conf", None)
	site_conf = local_conf if isinstance(local_conf, Mapping) else getattr(frappe, "conf", None)
	if not isinstance(site_conf, Mapping):
		return False
	configured_url = site_conf.get("ai_trace_redis_url")
	return isinstance(configured_url, str) and bool(configured_url.strip())


@contextmanager
def open_scope(digest: str | None = None) -> Iterator[str | None]:
	"""Bind and yield one conversation digest when correlation is active, otherwise yield None."""
	existing = session_id()
	if digest is None and existing is None and not _trace_indexing_configured():
		yield None
		return
	with bind(digest or existing or new_session_id()) as bound_digest:
		yield bound_digest
