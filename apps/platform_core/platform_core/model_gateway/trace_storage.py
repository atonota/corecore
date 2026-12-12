"""Store conversation digests in the agent database selected by ai_trace_redis_url.

A tenant record holds an opaque daily reference. The agent database maps the digest
to that reference for 90 days after the last write in that UTC day. Reads never
extend retention. Sites without a separate database keep the existing local layout.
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


def store_reference(digest):
	if not digest:
		return None
	url = _site().conf.get("ai_trace_redis_url")
	if url is None:
		return digest
	with connect_agent_database(url) as database:
		key = f"{_key_prefix(digest)}{_day()}"
		# Concurrent inserts must use the same reference. Both operations run atomically.
		with database.pipeline() as pipe:
			pipe.set(key, "ref-" + uuid4().hex, nx=True, ex=TTL)
			pipe.getex(key, ex=TTL)
			return pipe.execute()[1]


def session_filter(digest):
	url = _site().conf.get("ai_trace_redis_url")
	if url is None:
		return digest
	prefix = _key_prefix(digest)
	today = _day()
	with connect_agent_database(url) as database:
		references = database.mget([f"{prefix}{today - age}" for age in range(DAYS + 1)])
	# Include tenant records written before the separate database was configured.
	return ["in", [digest, *(reference for reference in references if reference)]]
