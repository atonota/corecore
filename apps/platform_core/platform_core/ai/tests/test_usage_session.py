"""A tool call and a model call of one conversation are indexed under the same digest (G-64).

The two calls are separate HTTP requests. They share only the `Mcp-Conversation-Id` header.
Both writers receive the digest from the shared header helper.
"""

import hashlib
import unittest
from collections import defaultdict
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from redis.exceptions import ConnectionError as RedisConnectionError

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
	def setUp(self):
		callbacks = []
		db = MagicMock()
		db.after_commit.add.side_effect = callbacks.append

		def commit():
			for callback in callbacks:
				callback()
			callbacks.clear()

		db.commit.side_effect = commit
		site = SimpleNamespace(site="fixture", conf={"ai_trace_redis_url": "redis://fixture"}, db=db)
		self.enterContext(patch.object(frappe, "local", site))
		self.enterContext(patch.object(frappe, "db", db))
		fields = defaultdict(dict)
		self.database = MagicMock()
		self.database.pipeline.return_value = nullcontext(self.database)
		self.database.hset.side_effect = lambda key, ref, marker: fields[key].update({ref: marker})
		self.database.hdel.side_effect = lambda key, ref: fields[key].pop(ref, None)
		self.database.hkeys.side_effect = lambda key: list(fields[key])
		self.database.hgetall.side_effect = lambda key: fields[key].copy()
		self.enterContext(
			patch(
				"platform_core.model_gateway.trace_storage.connect_agent_database",
				return_value=nullcontext(self.database),
			)
		)

	def references(self, header, doctype):
		return gateway_api.audit_references(hashlib.sha256(header.encode()).hexdigest(), doctype)

	def tool_row(self, header):
		with (
			request_with(header),
			patch.object(frappe, "get_doc") as get_doc,
			patch.object(access, "principal", return_value=access.HUMAN),
		):
			get_doc.return_value.name = "fixture-action"
			access.record("call", decision="allowed", tool="plt_search_doctypes", user="user@example.test")
			frappe.db.commit()
		return get_doc.call_args.args[0]

	def model_row(self, header):
		gateway, ledger = gateway_api.gateway, gateway_api.gateway.ledger
		account = SimpleNamespace(name="fixture", enabled=1)
		api = SimpleNamespace(name="fixture", account="fixture", modified="initial", enabled=1)
		model = SimpleNamespace(name="fixture", context_size=128, cost_currency="USD")
		target = SimpleNamespace(
			account=account, api=api, model=model, provider=SimpleNamespace(name="fixture")
		)
		request = SimpleNamespace(limit=12, task=None)

		def dispatch(route, _targets, _request, _deadline, tag=None, session=None, provider_class=None):
			return {"usage_log": gateway._reserve(route, target, request, tag, session)}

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
			patch.object(gateway.frappe, "session", SimpleNamespace(user="user@example.test")),
			patch.object(ledger, "price", return_value=None),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
			patch.object(ledger, "now_datetime", return_value="2026-01-01 00:00:00"),
			patch.object(ledger.frappe, "get_doc") as get_doc,
		):
			get_doc.return_value.name = "fixture-usage"
			answer = gateway_api.complete("route", [])
			self.assertEqual(answer["usage_log"], "fixture-usage")
		return get_doc.call_args.args[0]

	def test_one_helper_serves_both_modules(self):
		self.assertIs(access.session_id, conversation.session_id)
		self.assertIs(gateway_api.session_id, conversation.session_id)
		self.assertEqual(access.CONVERSATION_HEADER, gateway_api.CONVERSATION_HEADER)

	def test_tool_and_model_references_share_the_conversation_index(self):
		tool, model = self.tool_row(RAW), self.model_row(RAW)
		for row, kind in ((tool, "PLT AI Action Log"), (model, "PLT AI Usage Log")):
			self.assertEqual(row["doctype"], kind)
			self.assertRegex(row["session_id"], r"^ref-[0-9a-f]{32}$")
			self.assertEqual(self.references(RAW, kind), [row["session_id"]])

	def test_raw_conversation_id_reaches_neither_record(self):
		for row in (self.tool_row(RAW), self.model_row(RAW)):
			self.assertNotIn(RAW, repr(row))

	def test_different_conversations_do_not_match(self):
		tool = self.tool_row("conversation-1")["session_id"]
		model = self.model_row("conversation-2")["session_id"]
		self.assertEqual(self.references("conversation-1", "PLT AI Action Log"), [tool])
		self.assertEqual(self.references("conversation-2", "PLT AI Usage Log"), [model])
		self.assertEqual(self.references("conversation-1", "PLT AI Usage Log"), [])
		self.assertEqual(self.references("conversation-2", "PLT AI Action Log"), [])

	def test_model_reservation_returns_during_publication_outage(self):
		commit = frappe.db.commit.side_effect

		def commit_with_outage():
			if frappe.db.after_commit.add.called:
				self.database.pipeline.side_effect = RedisConnectionError
			commit()

		frappe.db.commit.side_effect = commit_with_outage
		with self.assertLogs("platform_core.model_gateway.trace_storage", level="WARNING"):
			row = self.model_row(RAW)
		self.assertEqual(self.references(RAW, "PLT AI Usage Log"), [row["session_id"]])

	def test_model_reservation_returns_when_tenant_lookup_disconnects(self):
		with (
			patch.object(frappe.db, "exists", side_effect=ConnectionError),
			self.assertLogs("platform_core.model_gateway.trace_storage", level="WARNING"),
		):
			row = self.model_row(RAW)
		self.database.hdel.assert_not_called()
		self.assertEqual(self.references(RAW, "PLT AI Usage Log"), [row["session_id"]])

	def test_model_call_without_the_header_leaves_the_field_empty(self):
		self.assertIsNone(self.model_row(None)["session_id"])
