# SPDX-License-Identifier: MIT
"""FLOW-09: a record change of a module reaches its automation rule as one module event.

Expected behaviour comes from task CC-P640 (FLOW-09):
- A: a record change runs the rule once, even when the record is saved twice in one transaction.
- B: a record the rule itself changes publishes no new event, so the rule starts no loop.

The module "flow_09" declares `module_record_events = {"Flow Note": "note_changed"}`.
The rule app "flow_09_rules" listens with `module_event_listeners`.
The tests call the doc_events hook `platform_core.sdk.automation.publish_record_change`
on an isolated stand-in site. Each test builds its own site, so the cases share no state.
"""

from contextlib import ExitStack
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.utils import CallbackManager

from platform_core import hooks
from platform_core.sdk import automation

MODULE = "flow_09"
RULE_APP = "flow_09_rules"
RULE = "flow_09_rules.rules.on_note_changed"


class _Transaction:
	"""Stands in for the site database. It runs the callbacks in the same order as Frappe."""

	def __init__(self):
		self.after_commit = CallbackManager()
		self.after_rollback = CallbackManager()

	def commit(self):
		self.after_rollback.reset()
		self.after_commit.run()

	def rollback(self):
		self.after_commit.reset()
		self.after_rollback.run()


def _note(name, company, **values):
	return frappe._dict(doctype="Flow Note", name=name, company=company, **values)


class _Site:
	"""One isolated site with the "flow_09" module and the rule app that listens to it."""

	def __init__(self, test: TestCase, closed=(), rule_body=None):
		self.db = _Transaction()
		self.runs: list = []

		def on_note_changed(event):
			self.runs.append((event.key, dict(event.payload)))
			if rule_body:
				rule_body(event)

		on_note_changed.__module__ = "flow_09_rules.rules"
		record_events = {MODULE: {"Flow Note": ["note_changed"]}}
		listeners = {RULE_APP: {"flow_09.note_changed": [RULE]}}
		apps = ["frappe", "platform_core", MODULE, RULE_APP]

		def get_hooks(hook, app_name=None):
			declared = record_events if hook == automation.RECORD_EVENTS_HOOK else listeners
			return declared.get(app_name, {})

		stack = ExitStack()
		enter = stack.enter_context
		enter(patch.object(frappe.local, "db", self.db))
		enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		enter(patch.object(frappe.local, "conf", frappe._dict(closed_app_modules=list(closed))))
		enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
		enter(patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=apps))
		enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=get_hooks))
		enter(patch("platform_core.shell.app_modules.frappe.get_attr", side_effect={RULE: on_note_changed}.get))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_doctype_app",
				side_effect=lambda doctype: {"Flow Note": MODULE}.get(doctype, "frappe"),
			)
		)
		test.addCleanup(stack.close)

	def save(self, doc):
		"""Run the doc_events hook the way Frappe runs it after a save."""
		automation.publish_record_change(doc, "on_change")


class TestFlow09RecordEventRules(TestCase):
	def test_core_hook_binds_record_change_to_module_event(self):
		self.assertIn(
			"platform_core.sdk.automation.publish_record_change", hooks.doc_events["*"]["on_change"]
		)

	def test_flow_09_a_record_change_runs_one_rule(self):
		"""FLOW-09-A: one committed change runs the rule once, per record and company."""
		site = _Site(self)
		first = _note("FN-0001", "Company A", internal_note="not for the rule")

		site.save(first)
		site.save(first)
		site.save(_note("FN-0002", "Company B"))
		self.assertEqual(site.runs, [])
		site.db.commit()

		self.assertEqual(
			site.runs,
			[
				("flow_09.note_changed", {"doctype": "Flow Note", "name": "FN-0001", "company": "Company A"}),
				("flow_09.note_changed", {"doctype": "Flow Note", "name": "FN-0002", "company": "Company B"}),
			],
		)
		# A later commit delivers nothing again. A new change in a new transaction runs the rule again.
		site.db.commit()
		self.assertEqual(len(site.runs), 2)
		site.save(first)
		site.db.commit()
		self.assertEqual(len(site.runs), 3)

	def test_flow_09_b_rule_change_starts_no_loop(self):
		"""FLOW-09-B: the record the rule changes does not publish an event again."""
		site = None

		def rule_body(event):
			# The rule writes the same record and a second one. Frappe runs on_change for each.
			site.save(_note(event.payload["name"], event.payload["company"]))
			site.save(_note("FN-0099", event.payload["company"]))

		site = _Site(self, rule_body=rule_body)
		site.save(_note("FN-0003", "Company A"))
		site.db.commit()
		site.db.commit()

		self.assertEqual([payload["name"] for _key, payload in site.runs], ["FN-0003"])
		self.assertFalse(frappe.flags.in_module_automation)
		# After the rule ends, a user change runs the rule again.
		site.save(_note("FN-0003", "Company A"))
		site.db.commit()
		self.assertEqual(len(site.runs), 2)

	def test_rolled_back_closed_or_undeclared_change_runs_no_rule(self):
		site = _Site(self)
		site.save(_note("FN-0004", "Company A"))
		site.db.rollback()
		site.db.commit()
		site.save(frappe._dict(doctype="User", name="guest@example.com"))
		site.db.commit()
		self.assertEqual(site.runs, [])
		# The rolled back record can publish again in the next transaction.
		site.save(_note("FN-0004", "Company A"))
		site.db.commit()
		self.assertEqual(len(site.runs), 1)

		closed = _Site(self, closed=[MODULE])
		closed.save(_note("FN-0005", "Company A"))
		closed.db.commit()
		self.assertEqual(closed.runs, [])
