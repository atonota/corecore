# SPDX-License-Identifier: MIT
"""Raven as a channel to talk with the conductor (CC-P398, docs/decisions/0049-raven-trial.md).

Raven v3.3.0 is a separate app of the trial site. The core reaches it only through its records and
the public methods of the "Raven Bot" document. No Raven code is copied here.

1. A member writes to the conductor's Raven bot in a direct message, or mentions the bot in a channel.
   `on_message` runs after the "Raven Message" insert. The conductor answers with the member's own
   session and rights, so a record the member may not read is reported like a missing one.
2. The answer always goes to the member in the bot's direct message. Nothing is written to the
   channel where the question was asked, so no record data shows there.
3. The channel stays closed unless the conductor's model route of the model gateway is set, the bot
   is not one of Raven's own AI bots and every Raven model setting is off.
4. `guard_bot_write` runs in the record events. Raven's own AI bots (`raven.ai`) write no record
   outside Raven's own document types, whatever the bot's "Allow Bot to Write Documents" setting is.
"""

from __future__ import annotations

import html
import importlib
import sys
from collections.abc import Callable
from typing import Any

import frappe
from frappe import _

BOT_SETTING = "raven_conductor_bot"
RAVEN_BOT = "Raven Bot"
RAVEN_AI_PACKAGE = "raven.ai"
CONTEXT = "platform_core.ai"
ACCESS_API = "platform_core.access.api"


def _access_api() -> Any:
	"""The access engine's public functions, read when used."""
	return importlib.import_module(ACCESS_API)


def _site_bot_name() -> str | None:
	configured = frappe.conf.get(BOT_SETTING)
	return configured.strip() if isinstance(configured, str) and configured.strip() else None


def _gateway_route() -> str | None:
	from platform_core.ai import conductor

	return conductor._read_route()


def _raven_model_calls_on() -> bool:
	return _access_api().raven_model_calls_on()


def _human_session() -> bool:
	from platform_core.ai import access

	return access.principal() == access.HUMAN


def _ask_conductor(question: str) -> dict[str, Any]:
	from platform_core.ai import report_question

	return report_question.ask(question)


def _log_failure(error: Exception) -> None:
	from platform_core.ai import conductor
	from platform_core.ai.errors import log_tool_error

	log_tool_error(conductor.CONDUCTOR_TOOL_NAME, error)


class RavenConductorChannel:
	"""Takes a member's question from Raven to the conductor and answers in a direct message."""

	def __init__(
		self,
		*,
		bot_name_reader: Callable[[], str | None] = _site_bot_name,
		bot_loader: Callable[[str, str], Any] | None = None,
		route_reader: Callable[[], str | None] = _gateway_route,
		raven_model_calls_on: Callable[[], bool] = _raven_model_calls_on,
		human_session: Callable[[], bool] = _human_session,
		ask: Callable[[str], dict[str, Any]] = _ask_conductor,
		log_failure: Callable[[Exception], None] = _log_failure,
	) -> None:
		self._bot_name_reader = bot_name_reader
		self._bot_loader = bot_loader or (lambda doctype, name: frappe.get_cached_doc(doctype, name))
		self._route_reader = route_reader
		self._raven_model_calls_on = raven_model_calls_on
		self._human_session = human_session
		self._ask = ask
		self._log_failure = log_failure

	def open_bot(self) -> Any | None:
		"""The conductor's bot, or None while the channel is closed."""
		bot_name = self._bot_name_reader()
		if not bot_name or not self._route_reader() or self._raven_model_calls_on():
			return None
		bot = self._bot_loader(RAVEN_BOT, bot_name)
		return None if bot is None or bot.get("is_ai_bot") else bot

	def handle(self, message: Any) -> str | None:
		"""Answer one Raven message. Returns the name of the direct message sent, or None."""
		if message.get("is_bot_message") or message.get("message_type") != "Text":
			return None
		sender = message.get("owner")
		if sender != frappe.session.user or _access_api().raven_membership_closed(sender):
			return None
		question = (message.get("content") or "").strip()
		bot = self.open_bot() if question else None
		if bot is None or not self._addressed_to(bot, message, sender) or not self._human_session():
			return None
		try:
			reply = self._ask(question)
		except Exception as error:
			# The member's message is already saved. A failed answer must not undo it.
			self._log_failure(error)
			return None
		return bot.send_direct_message(sender, _as_html(reply.get("answer") or ""))

	@staticmethod
	def _addressed_to(bot: Any, message: Any, sender: str) -> bool:
		mentioned = {row.get("user") for row in message.get("mentions") or []}
		return bot.raven_user in mentioned or bot.get_dm_channel_id(sender) == message.get("channel_id")


def _as_html(answer: str) -> str:
	"""The conductor's text as escaped HTML. A record value never becomes markup in Raven."""
	return "".join(f"<p>{html.escape(line)}</p>" for line in answer.splitlines() if line.strip())


def on_message(doc, method: str | None = None) -> None:
	"""`doc_events` entry of "Raven Message": `after_insert`."""
	RavenConductorChannel().handle(doc)


def _raven_ai_running() -> bool:
	frame = sys._getframe(1)
	while frame is not None:
		module = frame.f_globals.get("__name__")
		if isinstance(module, str) and (module == RAVEN_AI_PACKAGE or module.startswith(RAVEN_AI_PACKAGE + ".")):
			return True
		frame = frame.f_back
	return False


def guard_bot_write(doc, method: str | None = None) -> None:
	"""`doc_events` entry for every type: Raven's own AI bots change no record outside Raven."""
	if _access_api().is_raven_doctype(doc.doctype) or not _raven_ai_running():
		return
	frappe.throw(_("Raven bots cannot change records.", context=CONTEXT), frappe.PermissionError)
