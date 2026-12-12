"""Store conversation digests in the agent database selected by ai_trace_redis_url.

A tenant record holds an opaque daily reference. The agent database maps the digest
to that reference and stores a timestamped event kind for each conversation write.
Both expire 90 days after the last write in that UTC day. Reads never extend retention.
"""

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


def store_reference(digest, kind=None):
	if not digest:
		return None
	url = trace_url()
	if url is None:
		conf = _site().conf
		if conf.get("developer_mode") in (1, "1") or conf.get("allow_tests") in (1, "1"):
			return digest
		raise ValueError("Conversation traces require ai_trace_redis_url")
	with connect_agent_database(url) as database:
		key = f"{_key_prefix(digest)}{_day()}"
		# Keep the daily reference and timestamped events in one transaction.
		with database.pipeline() as pipe:
			pipe.set(key, "ref-" + uuid4().hex, nx=True, ex=TTL)
			pipe.getex(key, ex=TTL)
			if kind is not None:
				if kind not in ("action", "proposal", "usage"):
					raise ValueError("Unknown conversation event kind")
				pipe.xadd(key + ":events", {"kind": kind})
				pipe.expire(key + ":events", TTL)
			return pipe.execute()[1]


def session_filter(digest):
	url = trace_url()
	if url is None:
		return digest
	prefix = _key_prefix(digest)
	today = _day()
	with connect_agent_database(url) as database:
		references = database.mget([f"{prefix}{today - age}" for age in range(DAYS + 1)])
	# Include tenant records written before the separate database was configured.
	return ["in", [digest, *(reference for reference in references if reference)]]
