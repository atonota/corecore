# SPDX-License-Identifier: MIT
"""CC-P753: a module record event reaches a permitted Raven channel safely.

Expected behaviour comes from task CC-P753 (HYB-Q04):
- A: one record event of a module becomes one message in the configured Raven channel. The message
  links the record, so the reader returns to it. It carries no field value of the record.
- B: a repeated event sends no second message. A closed channel keeps the record and its rules.
  No real recipient gets a message: Raven is a stand-in with the public `send_message` of v3.3.0.

The record is saved through the FLOW-09 doc_events hook on the isolated stand-in site of
`test_flow_09`. Each test builds its own site, so the cases share no state.
"""

from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.sdk import automation, raven_events
from platform_core.tests.test_flow_09 import _note, _Site

KEY = "flow_09.note_changed"
CHANNEL = "cc-p753-notes"
BOT = "cc-p753-events"


class _FakeRaven:
	"""Raven's records on one site. `send_message` stores the message like Raven Bot v3.3.0 does."""

	def __init__(self, site: _Site, channels: dict):
		self.site, self.channels, self.messages = site, channels, []
		self.modified: dict[str, int] = {}
		self.clock = 0
		self.fail = False
		db_exists = site.db.exists
		site.db.exists = lambda doctype, filters: (
			self._sent(filters) if doctype == "Raven Message" else db_exists(doctype, filters)
		)
		site.db.get_value = self._get_value

	def tick(self) -> int:
		self.clock += 1
		return self.clock

	def save(self, note):
		self.modified[note.name] = self.tick()
		self.site.save(note)

	def _get_value(self, doctype, name, fields, as_dict=False):
		if doctype == "Raven Channel":
			row = self.channels.get(name)
			return frappe._dict(row) if row else None
		return self.modified.get(name)

	def _sent(self, filters):
		return any(
			all(row[field] == wanted for field, wanted in filters.items() if field != "creation")
			and row["creation"] >= filters["creation"][1]
			for row in self.messages
		)

	def get_cached_doc(self, doctype, name):
		self.site.test.assertEqual((doctype, name), ("Raven Bot", BOT))
		return frappe._dict(raven_user=f"{BOT}-user", send_message=self.send_message)

	def send_message(self, channel_id, text=None, link_doctype=None, link_document=None):
		if self.fail:
			raise ConnectionError("Raven is down")
		row = {"channel_id": channel_id, "bot": f"{BOT}-user", "text": text, "creation": self.tick()}
		self.messages.append({**row, "link_doctype": link_doctype, "link_document": link_document})
		return f"MSG-{len(self.messages)}"


def _site(test: TestCase, conf=None, channels=None, apps=("raven",)) -> tuple[_Site, _FakeRaven]:
	site = _Site(test)
	site.test = test
	raven = _FakeRaven(site, {CHANNEL: {"type": "Private"}} if channels is None else channels)
	settings = {"raven_record_event_channels": {KEY: CHANNEL}, "raven_record_event_bot": BOT}
	frappe.local.conf.update(settings if conf is None else conf)
	installed = ["frappe", "platform_core", "flow_09", "flow_09_rules", *apps]
	for target in (
		patch.object(frappe, "get_installed_apps", return_value=installed),
		patch.object(frappe, "get_cached_doc", raven.get_cached_doc),
		patch.object(raven_events, "_", lambda message, **kw: message),
	):
		target.start()
		test.addCleanup(target.stop)
	return site, raven


class TestCcP753RavenRecordEvents(TestCase):
	def test_cc_p753_a_record_event_reaches_the_channel_once_with_a_record_link(self):
		site, raven = _site(self)
		note = _note("FN-0001", "Company A", internal_note="not for the channel")

		raven.save(note)
		self.assertEqual(raven.messages, [])
		site.db.commit()

		self.assertEqual(len(raven.messages), 1)
		message = raven.messages[0]
		self.assertEqual(
			(message["channel_id"], message["link_doctype"], message["link_document"]),
			(CHANNEL, "Flow Note", "FN-0001"),
		)
		self.assertEqual(message["text"], "<p>A Flow Note record changed.</p>")
		self.assertNotIn("not for the channel", str(message))
		self.assertEqual(site.run_names(), ["FN-0001"])

		# The same event again, for example a second delivery, sends no second message.
		event = automation.ModuleEvent("flow_09", "note_changed", {"doctype": "Flow Note", "name": "FN-0001"})
		self.assertIsNone(raven_events.forward(event))
		automation._deliver(event)
		self.assertEqual(len(raven.messages), 1)

		# A new change of the record is a new event and sends a new message.
		raven.save(note)
		site.db.commit()
		self.assertEqual([row["link_document"] for row in raven.messages], ["FN-0001", "FN-0001"])

	def test_cc_p753_b_closed_channel_keeps_the_record_and_its_rule(self):
		cases = {
			"no settings": {"conf": {}},
			"no Raven": {"apps": ()},
			"public channel": {"channels": {CHANNEL: {"type": "Public"}}},
			"archived channel": {"channels": {CHANNEL: {"type": "Private", "is_archived": 1}}},
			"direct message": {"channels": {CHANNEL: {"type": "Private", "is_direct_message": 1}}},
			"channel of another tenant": {"channels": {}},
		}
		for label, options in cases.items():
			with self.subTest(label):
				site, raven = _site(self, **options)
				raven.save(_note("FN-0002", "Company B"))
				self.assertEqual(site.db.end_request(), (["FN-0002"], []))
				self.assertEqual((site.run_names(), raven.messages), (["FN-0002"], []))

		site, raven = _site(self)
		raven.fail = True
		raven.save(_note("FN-0003", "Company A"))
		self.assertEqual(
			site.db.end_request(), (["FN-0003"], ["Module event channel failed: flow_09.note_changed"])
		)
		self.assertEqual(site.run_names(), ["FN-0003"])
