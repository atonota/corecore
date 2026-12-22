# SPDX-License-Identifier: MIT
"""Index committed audit references in the site's configured agent database."""

import json
import logging
from time import time as _now
from uuid import uuid4

from redis.exceptions import RedisError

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

	deadline = int(_now()) + TTL
	pending = key + ":pending"

	site = _site()
	staged = getattr(site, "ai_trace_staged_references", None)
	if staged is None:
		staged = site.ai_trace_staged_references = set()
	staged.add(reference)

	def after_rollback():
		staged.discard(reference)
		try:
			if _site().db.exists(doctype, {"name": record_name, "session_id": reference}, cache=False):
				return
		except Exception as error:
			logging.getLogger(__name__).warning(
				"Conversation trace rollback check failed (%s)", type(error).__name__
			)
			return
		try:
			with connect_agent_database(url) as database:
				database.hdel(pending, reference)
		except RedisError as error:
			logging.getLogger(__name__).warning(
				"Conversation trace rollback cleanup failed (%s)", type(error).__name__
			)

	_site().db.after_rollback.add(after_rollback)
	with connect_agent_database(url) as database, database.pipeline() as batch:
		batch.hset(pending, reference, json.dumps([record_name, deadline]))
		batch.hexpireat(pending, deadline, reference)
		batch.execute()

	def after_commit():
		staged.discard(reference)
		try:
			committed = _site().db.exists(
				doctype, {"name": record_name, "session_id": reference}, cache=False
			)
		except Exception as error:
			# Keep the pending field when the tenant cannot confirm the committed row.
			logging.getLogger(__name__).warning(
				"Conversation trace publication deferred (%s)", type(error).__name__
			)
			return
		try:
			with connect_agent_database(url) as database, database.pipeline() as batch:
				if committed:
					batch.hset(key, reference, "1")
					batch.hexpireat(key, deadline, reference)
				batch.hdel(pending, reference)
				batch.execute()
		except RedisError as error:
			logging.getLogger(__name__).warning(
				"Conversation trace publication deferred (%s)", type(error).__name__
			)

	_site().db.after_commit.add(after_commit)


def audit_references(digest, doctype):
	key = _index(digest, doctype)
	with connect_agent_database(trace_url()) as database:
		# Read pending first so a concurrent publication cannot hide a reference.
		pending = database.hgetall(key + ":pending")
		references = dict.fromkeys(database.hkeys(key))
		staged = getattr(_site(), "ai_trace_staged_references", ())
		for reference, intent in pending.items():
			if reference in staged:
				continue
			record_name, deadline = json.loads(intent)
			if (
				reference not in references
				and _now() < deadline
				and _site().db.exists(doctype, {"name": record_name, "session_id": reference}, cache=False)
			):
				references[reference] = None
		return list(references)
