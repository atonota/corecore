"""Link committed tenant audit records to independently expiring agent database events."""

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import islice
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


# Each time prefix has at most 256 children. References with identical tenant
# timestamps share a hash, whose fields expire independently in Redis 7.4.
_TIME_BYTES = 8


def _time_path(at):
	delta = at - datetime.min
	micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
	return micros.to_bytes(_TIME_BYTES, "big").hex()


def _index_event(batch, root, at, reference, deadline):
	path = _time_path(at)
	for offset in range(0, len(path), 2):
		key = root + path[:offset]
		child = path[offset : offset + 2]
		batch.hsetnx(key, child, "1")
		# New edges acquire a deadline. Shared edges survive until their last
		# descendant expires, even when concurrent writers register out of order.
		batch.hpexpireat(key, deadline, child, nx=True)
		batch.hpexpireat(key, deadline, child, gt=True)
	key = root + path
	batch.hset(key, reference, "1")
	batch.hpexpireat(key, deadline, reference)


def _publish(database, prefix, reference, at, kind):
	# XX prevents a delayed callback from recreating an expired event.
	return database.set(
		f"{prefix}event:{reference}", json.dumps({"at": at.isoformat(), "kind": kind}), xx=True, keepttl=True
	)


def register_event(digest, reference, kind, record_name):
	if reference is None or reference == digest:
		return
	if kind not in EVENT_TYPES or not record_name:
		raise ValueError("Invalid conversation event")
	url = trace_url()
	prefix = _key_prefix(digest)
	at = _record_time(kind, reference, record_name)
	if not at:
		raise ValueError("Missing conversation event")
	root = f"{prefix}order:{kind}:"
	with connect_agent_database(url) as database, database.pipeline() as batch:
		deadline = database.pexpiretime(f"{prefix}event:{reference}")
		if deadline <= 0:
			raise ValueError("Conversation reference expired")
		_index_event(batch, root, at, reference, deadline)
		batch.execute()

	def after_commit():
		try:
			# A savepoint rollback can leave a callback registered for a missing row.
			if _site().db.transaction_writes:
				return
			at = _record_time(kind, reference, record_name)
			if at:
				with connect_agent_database(url) as database:
					_publish(database, prefix, reference, at, kind)
		except Exception:
			# Preserve the reservation for recovery by the next audit read.
			logging.getLogger(__name__).warning("Conversation event publication needs retry")

	_site().db.after_commit.add(after_commit)


def _members(database, root, size, path=""):
	if len(path) == _TIME_BYTES * 2:
		at = datetime.min + timedelta(microseconds=int(path, 16))
		cursor = 0
		while True:
			cursor, fields = database.hscan(root + path, cursor=cursor, count=size)
			yield from ((ref, at) for ref in fields)
			if not cursor:
				return
	for child in sorted(database.hkeys(root + path)):
		yield from _members(database, root, size, path + child)


def _live_references(database, prefix, kind, refs):
	values = database.mget([f"{prefix}event:{ref}" for ref in refs])
	live = [ref for ref, value in zip(refs, values, strict=True) if value and value.startswith("{")]
	pending = [ref for ref, value in zip(refs, values, strict=True) if value == "pending"]
	if pending and not _site().db.transaction_writes:
		# A worker may die between the tenant commit and Redis publication.
		# Recover a whole page in one read, without publishing uncommitted rows.
		field = "attempted_at" if kind == "usage" else "creation"
		records = _site().db.get_values(EVENT_TYPES[kind], {"session_id": ["in", pending]}, ["session_id", field])
		with database.pipeline() as batch:
			for ref, at in records:
				_publish(batch, prefix, ref, at, kind)
			published = batch.execute()
		live.extend(ref for (ref, _), ok in zip(records, published, strict=True) if ok)
	return live


def _indexed_pages(database, prefix, kind, size):
	ordered = _members(database, f"{prefix}order:{kind}:", size)
	while members := list(islice(ordered, size)):
		live = _live_references(database, prefix, kind, [ref for ref, _ in members])
		if live:
			yield live, members[-1][1]


@contextmanager
def audit_references(digest):
	"""Yield a bounded legacy filter and ordered pages for each tenant record type."""
	url = trace_url()
	if url is None:
		yield digest, lambda kind, size: ()
		return
	prefix = _key_prefix(digest)
	today = _day()
	days = range(today - DAYS, today + 1)
	with connect_agent_database(url) as database:
		legacy = database.mget([f"{prefix}{day}" for day in days])
		yield ["in", [digest, *sorted({ref for ref in legacy if ref})]], (
			lambda kind, size: _indexed_pages(database, prefix, kind, size)
		)
