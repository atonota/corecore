# SPDX-License-Identifier: MIT
"""CC-P398: Raven is a channel to talk with the conductor. Raven is not a specialist.

Expected behaviour comes from task CC-P398:

- CC-P398-A: a member asks about a record in a shared channel. The answer comes in a direct message.
  No record data shows in the channel.
- CC-P398-B: a member asks about a record without permission. The record's existence is not told.
- CC-P398-C: one of Raven's own bots tries to change a record. The change is refused.
- The model calls go through the model gateway. Without the gateway route the channel stays closed.

Each test opens its own in-memory "cc-p398" trial site with Raven, two users with different roles and
the real conductor. Raven's "Raven Bot" document is a stand-in with the public methods of Raven v3.3.0.
The calls enter where Frappe calls them: the `doc_events` entries of `hooks.py`.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[3]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests import test_cc_p368 as records_base

HOOKS = APP_ROOT / "platform_core" / "hooks.py"
ACCESS_API = "platform_core.access.api"
BOT = "cc-p398-conductor"
BOT_USER = "cc-p398-conductor-bot"
SHARED_CHANNEL = "cc-p398-general"
USER_A = records_base.USER_A
USER_B = records_base.USER_B


def _doc_event(doctype: str, event: str) -> list[str]:
	tree = ast.parse(HOOKS.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "doc_events":
			entry = ast.literal_eval(node.value)[doctype][event]
			return [entry] if isinstance(entry, str) else list(entry)
	return []


def _resolve(dotted: str):
	module_name, _dot, attribute = dotted.rpartition(".")
	return getattr(importlib.import_module(module_name), attribute)


class FakeRavenBot(dict):
	"""The conductor's "Raven Bot" document. Only Raven's public bot methods are used."""

	def __init__(self) -> None:
		super().__init__(name=BOT, raven_user=BOT_USER, is_ai_bot=0)
		self.raven_user = BOT_USER
		self.sent: list[tuple[str, str]] = []
		self.channel_posts: list[str] = []

	def get_dm_channel_id(self, user_id: str) -> str:
		return f"{BOT_USER} _ {user_id}"

	def send_direct_message(self, user_id: str, text: str | None = None, **_options) -> str:
		self.sent.append((user_id, text or ""))
		return f"cc-p398-dm-{len(self.sent)}"

	def send_message(self, channel_id: str, text: str | None = None, **_options) -> str:
		self.channel_posts.append(channel_id)
		return "cc-p398-channel-message"


class RavenSite(records_base.CcP368TrialSite):
	"""`cc-p398` trial site: Raven with the conductor's bot, two users and company records."""

	def __enter__(self) -> RavenSite:
		super().__enter__()
		self.bot = FakeRavenBot()
		self.conf["raven_conductor_bot"] = BOT
		self.raven_settings = {"enable_ai_integration": 0, "enable_openai_services": 0}
		frappe = self.frappe
		self._stack.enter_context(patch.object(frappe, "get_cached_doc", lambda doctype, name: (
			self.bot if (doctype, name) == ("Raven Bot", BOT) else None), create=True))
		# The access engine's public functions. Both users hold an active membership of the site's company.
		access_api = types.ModuleType(ACCESS_API)
		access_api.raven_membership_closed = lambda user: False
		access_api.is_raven_doctype = lambda doctype: isinstance(doctype, str) and doctype.startswith("Raven ")
		access_api.raven_model_calls_on = lambda: any(self.raven_settings.values())
		self._stack.enter_context(patch.dict(sys.modules, {ACCESS_API: access_api}))
		return self

	def post(self, user: str, text: str, *, channel: str = SHARED_CHANNEL, mention: bool = True) -> dict:
		"""The member sends a Raven message from the web client: a cookie session with its CSRF token."""
		self.sign_in(user)
		self.frappe.local.yz_tools = None
		self.frappe.request = SimpleNamespace(
			method="POST",
			path="/api/method/raven.api.raven_message.send_message",
			is_json=True,
			body="{}",
			args={},
			cookies={"sid": "cc-p398-session"},
		)
		self.frappe.session.data = {("csrf" + "_token"): self._csrf_stamp}
		message = {
			"doctype": "Raven Message",
			"name": f"cc-p398-msg-{len(self.model.requests)}",
			"channel_id": channel,
			"owner": user,
			"message_type": "Text",
			"is_bot_message": 0,
			"content": text,
			"mentions": [{"user": BOT_USER}] if mention else [],
		}
		for dotted in _doc_event("Raven Message", "after_insert"):
			_resolve(dotted)(SimpleNamespace(**message, get=message.get), "after_insert")
		return message


class RavenConductorChannelTests(unittest.TestCase):
	def test_cc_p398_a_shared_channel_question_is_answered_in_a_direct_message(self) -> None:
		with RavenSite() as site:
			site.plan_one(records_base.RECORD_READER, {"doctype": records_base.INVOICE, "name": records_base.OWN_INVOICE})
			site.post(USER_A, f"What is the customer of {records_base.OWN_INVOICE}?")

			self.assertEqual(site.bot.channel_posts, [], "nothing is written to the shared channel")
			self.assertEqual([user for user, _text in site.bot.sent], [USER_A])
			self.assertIn(records_base.OWN_PARTY, site.bot.sent[0][1])
			self.assertEqual(site.frappe.session.user, USER_A, "the conductor runs with the member's rights")
			routes = {request["route"] for request in site.model.requests}
			self.assertEqual(routes, {records_base.conductor_base.CONDUCTOR_ROUTE}, "only the gateway route")

	def test_cc_p398_b_forbidden_record_reads_like_a_missing_one(self) -> None:
		answers = []
		for case in ("forbidden", "missing"):
			with RavenSite() as site:
				site.plan_one(records_base.RECORD_READER, records_base.PROBES[records_base.RECORD_READER][case])
				site.post(USER_A, "Show me that salary slip.", channel=FakeRavenBot().get_dm_channel_id(USER_A), mention=False)
				self.assertEqual([user for user, _text in site.bot.sent], [USER_A])
				answers.append(site.bot.sent[0][1])
		self.assertEqual(answers[0], answers[1])
		self.assertIn("found no record", answers[0])
		for private_value in (records_base.FORBIDDEN_SLIP, records_base.FORBIDDEN_PARTY):
			self.assertNotIn(private_value, answers[0])

	def test_message_not_for_the_bot_gets_no_answer(self) -> None:
		with RavenSite() as site:
			site.post(USER_B, "Team lunch at noon.", mention=False)
			self.assertEqual((site.bot.sent, site.model.requests), ([], []))

	def test_channel_stays_closed_without_the_gateway_route(self) -> None:
		for closing in ("no_route", "raven_model_calls", "raven_ai_bot"):
			with self.subTest(closing=closing), RavenSite() as site:
				if closing == "no_route":
					site.conf.pop(records_base.conductor_base.CONDUCTOR_ROUTE_KEY)
				elif closing == "raven_model_calls":
					site.raven_settings["enable_openai_services"] = 1
				else:
					site.bot["is_ai_bot"] = 1
				site.post(USER_B, "What is the stock?")
				self.assertEqual((site.bot.sent, site.model.requests), ([], []))

	def test_answer_text_is_escaped(self) -> None:
		with RavenSite():
			module = importlib.import_module("platform_core.ai.raven_conductor")
			self.assertEqual(module._as_html("<img src=x onerror=alert(1)>\n\nok"), "<p>&lt;img src=x onerror=alert(1)&gt;</p><p>ok</p>")


class RavenBotWriteTests(unittest.TestCase):
	def _raven_ai_module(self) -> types.ModuleType:
		"""A stand-in for `raven.ai.functions`: its code runs with that module's globals, as in Raven."""

		def update_document(doc, hooks):
			for hook in hooks:
				hook(doc, "before_validate")

		module = types.ModuleType("raven.ai.functions")
		module.update_document = types.FunctionType(update_document.__code__, module.__dict__, "update_document")
		return module

	def test_cc_p398_c_raven_bot_record_change_is_refused(self) -> None:
		with RavenSite() as site:
			for event in ("before_validate", "before_cancel", "on_trash"):
				hooks = [_resolve(dotted) for dotted in _doc_event("*", event) if "raven_conductor" in dotted]
				self.assertEqual(len(hooks), 1, event)
			guard = [_resolve(dotted) for dotted in _doc_event("*", "before_validate") if "raven_conductor" in dotted]
			raven_ai = self._raven_ai_module()
			invoice = SimpleNamespace(doctype=records_base.INVOICE, name=records_base.OWN_INVOICE)
			with self.assertRaises(site.frappe.PermissionError):
				raven_ai.update_document(invoice, guard)
			# The bot's own reply is a Raven record and still goes out.
			raven_ai.update_document(SimpleNamespace(doctype="Raven Message", name="cc-p398-reply"), guard)
			# The same record change outside Raven's AI code is left to the other checks.
			guard[0](invoice, "before_validate")
			self.assertEqual(json.dumps(site.bot.sent), "[]")


if __name__ == "__main__":
	unittest.main()
