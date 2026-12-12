"""Tool and model calls sharing a header resolve to one conversation (G-64, G-90)."""

import hashlib
import json
import time
import unittest
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe

from platform_core import conversation
from platform_core.ai import access
from platform_core.model_gateway import api as gateway_api

# A made-up value shaped like a credential. A client may send one by mistake.
RAW = "fsat_" + "x1" * 20


def request_with(header):
	"""Stand in for one HTTP request that carries the given conversation header."""
	fake = SimpleNamespace(
		request=object(),
		get_request_header=lambda name: header if name == access.CONVERSATION_HEADER else None,
	)
	return patch.object(conversation, "frappe", fake)


class SharedConversationTests(unittest.TestCase):
	def tool_row(self, header):
		with (
			request_with(header),
			patch.object(access.store, "insert_log", return_value="log") as insert,
			patch.object(access, "principal", return_value=access.HUMAN),
			patch.object(frappe, "local", SimpleNamespace()),
		):
			access.record("call", decision="allowed", tool="plt_search_doctypes", user="user@example.test")
		return insert.call_args.args[0]

	def model_row(self, header, *, persist=False):
		gateway, ledger = gateway_api.gateway, gateway_api.gateway.ledger
		account = SimpleNamespace(name="fixture", enabled=1)
		api = SimpleNamespace(name="fixture", account="fixture", modified="initial", enabled=1)
		model = SimpleNamespace(name="fixture", context_size=128, cost_currency="USD")
		target = SimpleNamespace(
			account=account, api=api, model=model, provider=SimpleNamespace(name="fixture")
		)
		request = SimpleNamespace(limit=12)

		def dispatch(route, _targets, _request, _deadline, tag=None, session=None):
			return gateway._reserve(route, target, request, tag, session)

		with (
			request_with(header),
			patch.object(gateway_api.policy, "require_user"),
			patch.object(gateway_api.policy, "parse", return_value=request),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(SimpleNamespace(name="route"), [target])),
			patch.object(gateway, "input_token_bound", return_value=10),
			patch.object(gateway, "_dispatch", side_effect=dispatch),
			patch.object(gateway, "scoped_lock"),
			patch.object(gateway, "lock_row", side_effect=[account, api, SimpleNamespace(enabled=1)]),
			ExitStack() as stack,
			patch.object(ledger, "price", return_value=None),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
		):
			if persist:
				return gateway_api.complete("route", [])
			stack.enter_context(patch.object(gateway.frappe, "db", Mock()))
			stack.enter_context(patch.object(gateway.frappe, "session", SimpleNamespace(user="user@example.test")))
			get_doc = stack.enter_context(patch.object(ledger.frappe, "get_doc"))
			gateway_api.complete("route", [])
			return get_doc.call_args.args[0]

	def test_one_helper_serves_both_modules(self):
		self.assertIs(access.session_id, conversation.session_id)
		self.assertIs(gateway_api.session_id, conversation.session_id)
		self.assertEqual(access.CONVERSATION_HEADER, gateway_api.CONVERSATION_HEADER)

	def test_tool_call_and_model_call_share_the_session_id(self):
		digest = hashlib.sha256(RAW.encode()).hexdigest()
		tool, model = self.tool_row(RAW), self.model_row(RAW)
		self.assertEqual(tool["session_id"], digest)
		self.assertEqual(model["session_id"], digest)
		self.assertEqual(model["doctype"], "PLT AI Usage Log")

	def test_model_and_tool_records_join_through_the_configured_database(self):
		from redis import Redis

		from platform_core.ai import store

		header = "synthetic-" + uuid4().hex
		digest = hashlib.sha256(header.encode()).hexdigest()
		url = frappe.conf.redis_cache
		prefix = f"ai-trace:{frappe.local.site}:{digest}:event:"
		usage = "PLT AI Usage Log"
		action_fields = {**self.tool_row(header), "user": frappe.session.user}
		rows = []
		with Redis.from_url(url, decode_responses=True) as database:
			with patch.dict(frappe.conf, {"ai_trace_redis_url": url}):
				try:
					model = self.model_row(header, persist=True)
					rows.append((usage, model))
					model_ref = frappe.db.get_value(usage, model, "session_id")
					model_key = prefix + model_ref
					self.assertEqual(json.loads(database.get(model_key))["kind"], "usage")
					self.assertGreater(database.ttl(model_key), 89 * 86400)
					database.expire(model_key, 60)

					discarded = store.insert_log(action_fields)
					discarded_ref = frappe.db.get_value(store.LOG, discarded, "session_id")
					self.assertEqual(database.get(prefix + discarded_ref), "pending")
					frappe.db.rollback()

					action = store.insert_log(action_fields)
					rows.append((store.LOG, action))
					action_ref = frappe.db.get_value(store.LOG, action, "session_id")
					proposal = store.insert_proposal({"session_id": digest})
					rows.append((store.PROPOSAL, proposal.name))
					references = {model_ref, action_ref, proposal.session_id, discarded_ref}
					self.assertEqual(len(references), 4)
					self.assertNotIn(digest, references)
					for reference in (action_ref, proposal.session_id):
						self.assertEqual(database.get(prefix + reference), "pending")
					frappe.db.commit()

					with gateway_api.audit_references(digest) as ((operator, legacy), pages):
						matches = list(legacy)
						for kind in ("usage", "action", "proposal"):
							for page, _ in pages(kind, 2):
								matches.extend(page)
					self.assertEqual(operator, "in")
					self.assertCountEqual(matches, [digest, model_ref, action_ref, proposal.session_id])
					for reference, kind in ((action_ref, "action"), (proposal.session_id, "proposal")):
						key = prefix + reference
						event = json.loads(database.get(key))
						self.assertEqual(set(event), {"kind", "at"})
						self.assertEqual(event["kind"], kind)
						datetime.fromisoformat(event["at"])
						self.assertGreater(database.ttl(key), 89 * 86400)
						self.assertLessEqual(database.ttl(key), 90 * 86400)
					self.assertGreater(database.ttl(model_key), 0)
					self.assertLessEqual(database.ttl(model_key), 60)
				finally:
					frappe.db.rollback()
					for doctype, name in rows:
						frappe.db.delete(doctype, {"name": name})
					frappe.db.commit()
					for key in database.scan_iter(match=f"ai-trace:{frappe.local.site}:{digest}:*"):
						database.delete(key)

	def test_redis_drops_expired_order_fields_while_another_action_remains(self):
		from redis import Redis

		from platform_core.ai import store
		from platform_core.model_gateway import trace_storage

		header = "synthetic-" + uuid4().hex
		digest = hashlib.sha256(header.encode()).hexdigest()
		prefix = f"ai-trace:{frappe.local.site}:{digest}:"
		fields = {**self.tool_row(header), "user": frappe.session.user}
		url = frappe.conf.redis_cache
		rows = []

		def contents(database):
			result = {}
			for key in database.scan_iter(match=prefix + "*"):
				if database.type(key) == "hash":
					for field in database.hkeys(key):
						result[key, field] = database.hpexpiretime(key, field)[0]
				else:
					self.assertEqual(database.type(key), "string")
					result[key, None] = database.pexpiretime(key)
			return result

		with Redis.from_url(url, decode_responses=True) as database, patch.dict(
			frappe.conf, {"ai_trace_redis_url": url}
		):
			try:
				with patch.object(trace_storage, "TTL", 3):
					rows.append(store.insert_log(fields))
				rows.append(store.insert_log(fields))
				frappe.db.commit()
				refs = [frappe.db.get_value(store.LOG, name, "session_id") for name in rows]
				keys = [prefix + "event:" + ref for ref in refs]
				old_deadline, live_deadline = (database.pexpiretime(key) for key in keys)
				before = contents(database)
				self.assertGreater(old_deadline, 0)
				self.assertGreater(live_deadline, old_deadline)
				self.assertEqual(set(before.values()), {old_deadline, live_deadline})
				self.assertTrue(any(field == refs[0] for _, field in before))
				self.assertTrue(any(field == refs[1] for _, field in before))
				seconds, micros = database.time()
				remaining = (old_deadline + 1) / 1000 - (seconds + micros / 1_000_000)
				time.sleep(max(0, remaining))
				self.assertEqual(contents(database), {
					item: deadline for item, deadline in before.items() if deadline == live_deadline
				})
			finally:
				frappe.db.rollback()
				for name in rows:
					frappe.db.delete(store.LOG, {"name": name})
				frappe.db.commit()
				for key in database.scan_iter(match=prefix + "*"):
					database.delete(key)

	def test_raw_conversation_id_reaches_neither_record(self):
		for row in (self.tool_row(RAW), self.model_row(RAW)):
			self.assertNotIn(RAW, repr(row))

	def test_different_conversations_do_not_match(self):
		self.assertNotEqual(
			self.tool_row("conversation-1")["session_id"], self.model_row("conversation-2")["session_id"]
		)

	def test_model_call_without_the_header_leaves_the_field_empty(self):
		self.assertIsNone(self.model_row(None)["session_id"])
