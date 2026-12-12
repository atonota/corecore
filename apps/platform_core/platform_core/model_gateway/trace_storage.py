"""Link committed tenant audit records to independently expiring agent database events."""

import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

DAYS = 90
TTL = DAYS * 86400


def _site():
	import frappe

	return frappe.local


def connect_agent_database(url):
	from redis import Redis

	return Redis.from_url(url, decode_responses=True, socket_connect_timeout=5, socket_timeout=5)


def _key_prefix(digest):
	return f"ai-trace:{_site().site}:{digest}:"


def _day():
	return datetime.now(timezone.utc).date().toordinal()


def trace_url():
	url = _site().conf.get("ai_trace_redis_url")
	if url is None:
		return None
	if not isinstance(url, str):
		raise ValueError("Invalid ai_trace_redis_url")
	return url.strip() or None


EVENT_TYPES = {
	"action": "PLT AI Action Log",
	"proposal": "PLT AI Action Proposal",
	"usage": "PLT AI Usage Log",
}


def store_reference(digest):
	"""Reserve a digest link, without claiming that its tenant record has committed."""
	if not digest:
		return None
	url = trace_url()
	if url is None:
		conf = _site().conf
		if conf.get("developer_mode") in (1, "1") or conf.get("allow_tests") in (1, "1"):
			return digest
		raise ValueError("Conversation traces require ai_trace_redis_url")
	reference = "ref-" + uuid4().hex
	key = f"{_key_prefix(digest)}event:{reference}"
	with connect_agent_database(url) as database:
		if not database.set(key, "pending", nx=True, ex=TTL):
			raise ValueError("Conversation reference already exists")
	return reference


def _record_time(kind, reference, name=None):
	filters = {"session_id": reference}
	if name is not None:
		filters["name"] = name
	field = "attempted_at" if kind == "usage" else "creation"
	return _site().db.get_value(EVENT_TYPES[kind], filters, field)


def _publish(database, key, at, kind):
	# XX prevents a delayed callback from recreating an expired link.
	return database.set(key, json.dumps({"at": at.isoformat(), "kind": kind}), xx=True, keepttl=True)


def register_event(digest, reference, kind, record_name):
	if reference is None or reference == digest:
		return
	if kind not in EVENT_TYPES or not record_name:
		raise ValueError("Invalid conversation event")
	url = trace_url()
	key = f"{_key_prefix(digest)}event:{reference}"

	def after_commit():
		try:
			# A savepoint rollback can leave a callback registered for a missing row.
			if _site().db.transaction_writes:
				return
			at = _record_time(kind, reference, record_name)
			if at:
				with connect_agent_database(url) as database:
					_publish(database, key, at, kind)
		except Exception:
			# Preserve the reservation for recovery by the next audit read.
			logging.getLogger(__name__).warning("Conversation event publication needs retry")

	_site().db.after_commit.add(after_commit)


def session_filter(digest):
	url = trace_url()
	if url is None:
		return digest
	prefix = _key_prefix(digest)
	today = _day()
	with connect_agent_database(url) as database:
		# Read older daily references until their original expiry.
		legacy = database.mget([f"{prefix}{today - age}" for age in range(DAYS + 1)])
		references = {reference for reference in legacy if reference}
		for key in database.scan_iter(match=f"{prefix}event:*"):
			stored_event = database.get(key)
			if not stored_event:
				continue
			reference = key.rsplit(":", 1)[1]
			if stored_event.startswith("{"):
				references.add(reference)
			elif not _site().db.transaction_writes:
				# Recover a missed callback from the committed tenant record, including
				# after process death. Never publish from a reader's uncommitted writes.
				for kind in EVENT_TYPES:
					at = _record_time(kind, reference)
					if at:
						if _publish(database, key, at, kind):
							references.add(reference)
						break
	return ["in", [digest, *sorted(references)]]
