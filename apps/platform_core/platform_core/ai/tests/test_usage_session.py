"""A tool call and a model call of one conversation carry the same `session_id` (G-64).

The two calls are separate HTTP requests. They share only the `Mcp-Conversation-Id` header.
Both records store the SHA-256 of that header, produced by one shared helper.
"""

import hashlib
import unittest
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

	def model_row(self, header):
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
			patch.object(gateway.frappe, "db", Mock()),
			patch.object(gateway.frappe, "session", SimpleNamespace(user="user@example.test")),
			patch.object(ledger, "price", return_value=None),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
			patch.object(ledger, "now_datetime", return_value="2026-01-01 00:00:00"),
			patch.object(ledger.frappe, "get_doc") as get_doc,
		):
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
		with Redis.from_url(url, decode_responses=True) as database:
			with patch.dict(frappe.conf, {"ai_trace_redis_url": url}):
				model = self.model_row(header)
				try:
					with patch.object(store.frappe, "get_doc") as get_doc:
						store.insert_log(self.tool_row(header))
						tool_fields = get_doc.call_args.args[0]
						store.insert_proposal({"session_id": digest, "preview_json": header})
					self.assertEqual(tool_fields["session_id"], model["session_id"])
					self.assertNotIn(digest, repr(model))
					self.assertNotIn(header, repr(tool_fields))
					self.assertEqual(
						gateway_api.session_filter(digest), ["in", [digest, model["session_id"]]]
					)
					keys = list(database.scan_iter(match=f"ai-trace:{frappe.local.site}:{digest}:*"))
					self.assertEqual(len(keys), 2)
					stream = next(key for key in keys if key.endswith(":events"))
					self.assertEqual(
						[event for _, event in database.xrange(stream)],
						[{"kind": "usage"}, {"kind": "action"}, {"kind": "proposal"}],
					)
					for key in keys:
						self.assertGreater(database.ttl(key), 89 * 86400)
						self.assertLessEqual(database.ttl(key), 90 * 86400)
				finally:
					for key in database.scan_iter(match=f"ai-trace:{frappe.local.site}:{digest}:*"):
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
