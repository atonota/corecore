"""Link committed tenant audit records to independently expiring agent database events."""

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from heapq import merge
from itertools import chain, islice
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


def _bucket_expiry(day):
	return (day + DAYS + 1 - datetime(1970, 1, 1).toordinal()) * 86400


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
	day = _day()
	at = _record_time(kind, reference, record_name)
	if not at:
		raise ValueError("Missing conversation event")
	index = f"{prefix}{kind}:{day}"
	token = uuid4().hex
	member = f"{at.isoformat(timespec='microseconds')}|{token}"
	with connect_agent_database(url) as database, database.pipeline() as batch:
		deadline = database.pexpiretime(f"{prefix}event:{reference}")
		if deadline <= 0:
			raise ValueError("Conversation reference expired")
		# Only this independently expiring key links the random index token to
		# a tenant row. A longer-lived daily index cannot identify that row.
		batch.set(f"{prefix}link:{token}", reference, pxat=deadline)
		batch.zadd(index, {member: 0})
		batch.expireat(index, _bucket_expiry(day))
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


def _members(database, index, size):
	"""Walk one conversation index in chronological, fixed-size pages."""
	lower = "-"
	while True:
		members = database.zrangebylex(index, lower, "+", start=0, num=size)
		if not members:
			return
		yield members
		if len(members) < size:
			return
		lower = "(" + members[-1]


def _live_references(database, prefix, kind, members):
	tokens = [member.split("|", 1)[1] for member in members]
	refs = [ref for ref in database.mget([f"{prefix}link:{token}" for token in tokens]) if ref]
	if not refs:
		return []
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


def _indexed_pages(database, prefix, days, kind, size):
	"""Merge day indexes by tenant record time, even for delayed commits."""
	indexes = [f"{prefix}{kind}:{day}" for day in days]
	# Only open iterators for active buckets. A quiet site costs one round trip.
	with database.pipeline(transaction=False) as batch:
		for index in indexes:
			batch.exists(index)
		active = batch.execute()
	streams = [
		chain.from_iterable(_members(database, index, min(size, 16)))
		for index, present in zip(indexes, active, strict=True)
		if present
	]
	ordered = merge(*streams)
	while members := list(islice(ordered, size)):
		live = _live_references(database, prefix, kind, members)
		if live:
			yield live, datetime.fromisoformat(members[-1].split("|", 1)[0])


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
			lambda kind, size: _indexed_pages(database, prefix, days, kind, size)
		)
