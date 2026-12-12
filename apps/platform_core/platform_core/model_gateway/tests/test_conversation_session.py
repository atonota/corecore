"""The usage log carries an opaque reference to the conversation index (G-90)."""

import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core import conversation
from platform_core.model_gateway import gateway, ledger, policy

HEADER = "Mcp-Conversation-Id"
# A made-up value shaped like a credential. A client may send one by mistake.
RAW = "fsat_" + "x1" * 20
DIGEST = hashlib.sha256(RAW.encode()).hexdigest()
DEFINITION = Path(ledger.__file__).parent / "doctype" / "plt_ai_usage_log" / "plt_ai_usage_log.json"


def request_with(header):
	"""Stand in for one HTTP request that carries the given conversation header."""
	fake = SimpleNamespace(
		request=object(), get_request_header=lambda name: header if name == HEADER else None
	)
	return patch.object(conversation, "frappe", fake)


class ConversationDigestTests(unittest.TestCase):
	def test_header_becomes_its_sha256_digest(self):
		with request_with(RAW):
			self.assertEqual(conversation.session_id(), DIGEST)

	def test_missing_header_gives_no_value(self):
		with request_with(None):
			self.assertIsNone(conversation.session_id())
		with request_with(""):
			self.assertIsNone(conversation.session_id())

	def test_background_work_without_a_request_gives_no_value(self):
		with patch.object(conversation, "frappe", SimpleNamespace(request=None)):
			self.assertIsNone(conversation.session_id())

	def test_different_conversations_get_different_values(self):
		with request_with("conversation-1"):
			first = conversation.session_id()
		with request_with("conversation-2"):
			second = conversation.session_id()
		self.assertNotEqual(first, second)


class UsageLogSessionTests(unittest.TestCase):
	def _begin(self, **extra):
		model = SimpleNamespace(name="fixture-model", cost_currency="USD")
		named = SimpleNamespace(name="fixture")
		with (
			patch.object(ledger, "frappe") as fake,
			patch("platform_core.model_gateway.trace_storage.trace_url", return_value="redis://fixture"),
			patch.object(ledger, "register_event"),
			patch.object(ledger, "now_datetime", return_value="2026-01-01 00:00:00"),
		):
			fake.session.user = "user@example.test"
			ledger.begin("fixture-route", named, named, named, model, cost=1, tokens=10, **extra)
		return fake.get_doc.call_args.args[0]

	def test_definition_has_an_optional_text_field(self):
		fields = {field["fieldname"]: field for field in json.loads(DEFINITION.read_text())["fields"]}
		field = fields["session_id"]
		self.assertEqual(field["fieldtype"], "Data")
		self.assertFalse(field.get("reqd"))
		self.assertTrue(field.get("read_only"))
		self.assertIn("SHA-256", field["description"])
		self.assertIn("session_id", json.loads(DEFINITION.read_text())["field_order"])

	def test_ledger_writes_an_opaque_reference(self):
		self.assertRegex(self._begin(session_id=DIGEST)["session_id"], r"^ref-[0-9a-f]{32}$")

	def test_ledger_leaves_the_field_empty_by_default(self):
		self.assertIsNone(self._begin()["session_id"])

	def test_raw_conversation_id_reaches_no_field(self):
		with request_with(RAW):
			row = self._begin(session_id=conversation.session_id())
		self.assertNotIn(RAW, json.dumps(row, default=str))

	def test_reservation_passes_the_digest_to_the_ledger(self):
		account = SimpleNamespace(name="original", enabled=1, has_monthly_budget=0)
		api = SimpleNamespace(name="fixture", account="original", modified="initial", enabled=1)
		model = SimpleNamespace(context_size=128, prices_known=0)
		target = SimpleNamespace(account=account, api=api, model=model, provider=Mock())
		request = gateway.policy.Request([{"role": "user", "content": "test"}], [], None, 12)
		with (
			patch.object(gateway.frappe, "db", Mock()),
			patch.object(gateway.frappe, "session", SimpleNamespace(user="fixture")),
			patch.object(gateway, "scoped_lock"),
			patch.object(gateway, "lock_row", side_effect=[account, api, SimpleNamespace(enabled=1)]),
			patch.object(ledger, "price", return_value=None),
			patch.object(ledger, "remaining", return_value=None),
			patch.object(ledger, "api_quota", return_value=True),
			patch.object(ledger, "site_quota", return_value=True),
			patch.object(ledger, "begin") as begin,
		):
			gateway._reserve(None, target, request, session=DIGEST)
		self.assertEqual(begin.call_args.kwargs["session_id"], DIGEST)


class GatewayEntryTests(unittest.TestCase):
	def _entry(self, call):
		with (
			request_with(RAW),
			patch.object(policy, "require_user"),
			patch.object(policy, "parse", return_value=Mock()),
			patch.object(gateway, "_require_clean_transaction"),
			patch.object(gateway, "route_targets", return_value=(Mock(), [Mock()])),
			patch.object(gateway, "_target", return_value=Mock()),
			patch.object(gateway, "_dispatch", return_value={}) as dispatch,
		):
			call()
		return dispatch.call_args

	def test_complete_sends_the_digest_of_its_request_header(self):
		sent = self._entry(lambda: gateway.complete("fixture-route", []))
		self.assertEqual(sent.kwargs["session"], DIGEST)

	def test_test_api_never_carries_a_conversation(self):
		sent = self._entry(lambda: gateway.test_api("fixture-api", "fixture-model"))
		self.assertIsNone(sent.kwargs.get("session"))
		self.assertNotIn(DIGEST, sent.args)
