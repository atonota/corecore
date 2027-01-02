# SPDX-License-Identifier: MIT
"""CC-P753: a module record event reaches one private Raven channel as a link to the record.

Raven v3.3.0 stays a separate app (docs/decisions/0049-raven-trial.md). The core uses only Raven's
records and the public `send_message` method of the "Raven Bot" document. Raven is not required.

- The site setting `raven_record_event_channels` maps an event key to a Raven channel, for example
  `{"flow_09.note_changed": "notes-team"}`. `raven_record_event_bot` names the bot that writes.
  Without both settings, or without Raven, the channel is closed and nothing is sent.
- Only a private group channel that is not archived receives events. Raven decides its members,
  and `access.raven_access` closes Raven to a user whose membership ended.
- The message names the record type only. It links the record with Raven's `link_doctype` and
  `link_document`, so the reader opens the record from the message. Raven's preview reads the record
  with the reader's own permissions, so a reader without access sees no field value.
- A repeated event of the same record version sends no second message: the bot already has a message
  in the channel that links the record and is not older than the record's last change.
- `automation._deliver` runs `forward` as its own step after the commit. A failure is logged.
  The saved record and the rules of the event stay as they are.
"""

from __future__ import annotations

import html

import frappe
from frappe import _

RAVEN_APP = "raven"
CHANNELS_SETTING = "raven_record_event_channels"
BOT_SETTING = "raven_record_event_bot"
CONTEXT = "platform_core.sdk"


def _text_setting(setting: object) -> str | None:
	return setting.strip() if isinstance(setting, str) and setting.strip() else None


def _channel_for(key: str) -> str | None:
	channels = frappe.conf.get(CHANNELS_SETTING)
	return _text_setting(channels.get(key)) if isinstance(channels, dict) else None


def _private_channel(channel: str) -> bool:
	"""True for a private group channel that is not archived. A missing channel is never open."""
	fields = ["type", "is_archived", "is_direct_message", "is_thread"]
	row = frappe.db.get_value("Raven Channel", channel, fields, as_dict=True)
	if not row or row.get("type") != "Private":
		return False
	return not (row.get("is_archived") or row.get("is_direct_message") or row.get("is_thread"))


def forward(event) -> str | None:
	"""Send one channel message for a committed record event. Returns the message name, or None."""
	channel = _channel_for(event.key)
	bot_name = _text_setting(frappe.conf.get(BOT_SETTING))
	if not channel or not bot_name or RAVEN_APP not in frappe.get_installed_apps():
		return None
	if not _private_channel(channel):
		return None
	doctype, name = event.payload["doctype"], event.payload["name"]
	bot = frappe.get_cached_doc("Raven Bot", bot_name)
	changed = frappe.db.get_value(doctype, name, "modified")
	sent = {
		"channel_id": channel,
		"bot": bot.raven_user,
		"link_doctype": doctype,
		"link_document": name,
		"creation": (">=", changed),
	}
	if changed is None or frappe.db.exists("Raven Message", sent):
		return None
	text = _("A {0} record changed.", context=CONTEXT).format(_(doctype))
	return bot.send_message(channel, f"<p>{html.escape(text)}</p>", link_doctype=doctype, link_document=name)
