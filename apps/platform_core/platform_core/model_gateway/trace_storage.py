"""Index committed audit references in the site's configured agent database."""

from uuid import uuid4

TTL = 90 * 86400


def _site():
	import frappe

	return frappe.local


def connect_agent_database(url):
	from redis import Redis

	return Redis.from_url(url, decode_responses=True, socket_connect_timeout=5, socket_timeout=5)


def trace_url():
	url = _site().conf.get("ai_trace_redis_url")
	if not isinstance(url, str) or not url.strip():
		raise ValueError("Conversation traces require ai_trace_redis_url")
	return url.strip()


def store_reference(digest):
	if not digest:
		return None
	trace_url()
	return "ref-" + uuid4().hex


def _index(digest, doctype):
	return f"ai-trace:{_site().site}:{digest}:{doctype}"


def register_event(digest, reference, doctype, record_name):
	if reference is None:
		return
	url = trace_url()
	key = _index(digest, doctype)

	def after_commit():
		# Savepoint rollbacks can leave a callback for a discarded row.
		if not _site().db.exists(doctype, {"name": record_name, "session_id": reference}, cache=False):
			return
		with connect_agent_database(url) as database, database.pipeline() as batch:
			batch.hset(key, reference, "1")
			batch.hexpire(key, TTL, reference)
			batch.execute()

	_site().db.after_commit.add(after_commit)


def audit_references(digest, doctype):
	with connect_agent_database(trace_url()) as database:
		return database.hkeys(_index(digest, doctype))
