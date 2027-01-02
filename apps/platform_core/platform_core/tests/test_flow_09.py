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

from contextlib import ExitStack, suppress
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
	"""Stands in for the site database: one connection with Frappe's commit and rollback order.

	`saved` holds the committed rows. `open_rows` is what the open transaction sees.
	A commit starts a new transaction before it runs the callbacks, as `Database.commit` does.
	"""

	def __init__(self):
		self.before_commit = CallbackManager()
		self.after_commit = CallbackManager()
		self.after_rollback = CallbackManager()
		self.saved: list[tuple] = []
		self.open_rows: list[tuple] = []
		self.savepoints: dict[str, list[tuple]] = {}

	def write(self, doctype, name):
		self.open_rows.append((doctype, name))

	def delete(self, doctype, name):
		self.open_rows = [row for row in self.open_rows if row != (doctype, name)]

	def exists(self, doctype, name):
		return name if (doctype, name) in self.open_rows else None

	def savepoint(self, name):
		self.savepoints[name] = list(self.open_rows)

	def commit(self):
		self.after_rollback.reset()
		self.before_commit.run()
		self.saved = list(self.open_rows)
		self._run(self.after_commit)

	def rollback(self, *, save_point=None):
		if save_point:
			self.open_rows = list(self.savepoints[save_point])
			return
		self.before_commit.reset()
		self.after_commit.reset()
		self.open_rows = list(self.saved)
		self._run(self.after_rollback)

	def _run(self, callbacks):
		"""Like `run_after_transaction_callbacks`: a failing callback is logged, the next one runs."""
		while len(callbacks):
			with suppress(Exception):
				callbacks.run()

	def end_request(self):
		"""Commit, then close the connection. Rows still uncommitted are lost. Return the kept rows."""
		self.commit()
		return self.names("Flow Note"), self.names("Error Log")

	def names(self, doctype):
		return [name for kind, name in self.saved if kind == doctype]


def _note(name, company, **values):
	return frappe._dict(doctype="Flow Note", name=name, company=company, **values)


class _Site:
	"""One isolated site with the "flow_09" module and the rule app that listens to it."""

	def __init__(self, test: TestCase, closed=(), rule_body=None, event_name="note_changed", rules=None):
		self.db = _Transaction()
		self.runs: list = []

		def on_note_changed(event):
			self.runs.append((event.key, dict(event.payload)))
			if rule_body:
				rule_body(event)

		record_events = {MODULE: {"Flow Note": [event_name]}}
		functions = {RULE: on_note_changed, **(rules or {})}
		for function in functions.values():
			function.__module__ = "flow_09_rules.rules"
		listeners = {RULE_APP: {"flow_09.note_changed": list(functions)}}
		apps = ["frappe", "platform_core", MODULE, RULE_APP]

		def get_hooks(hook, app_name=None):
			declared = record_events if hook == automation.RECORD_EVENTS_HOOK else listeners
			return declared.get(app_name, {})

		self.rule = on_note_changed
		stack = ExitStack()
		enter = stack.enter_context
		enter(patch.object(frappe.local, "db", self.db))
		enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
		enter(patch.object(frappe.local, "conf", frappe._dict(closed_app_modules=list(closed))))
		enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
		enter(patch.object(automation, "_", lambda message, **kw: message, create=True))
		# The Error Log is a row of the same connection, so it also needs a commit.
		enter(patch.object(frappe, "log_error", self.log_error))
		enter(patch("platform_core.shell.app_modules.frappe.get_installed_apps", return_value=apps))
		enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=get_hooks))
		enter(patch("platform_core.shell.app_modules.frappe.get_attr", side_effect=functions.__getitem__))
		enter(
			patch(
				"platform_core.shell.app_modules.frappe.get_doctype_app",
				side_effect=lambda doctype: {"Flow Note": MODULE}.get(doctype, "frappe"),
			)
		)
		test.addCleanup(stack.close)

	def log_error(self, title=None, message=None):
		self.db.write("Error Log", title)

	def run_names(self):
		return [payload["name"] for _key, payload in self.runs]

	def save(self, doc):
		"""Write the row, then run the doc_events hook the way Frappe runs it after a save."""
		if not self.db.exists(doc.doctype, doc.name):
			self.db.write(doc.doctype, doc.name)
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


class TestFlow09Transactions(TestCase):
	"""The rule runs after the commit of the user change, so the core owns the commit of its writes."""

	def test_rule_write_is_kept_when_the_request_ends(self):
		site = _Site(self, rule_body=lambda event: site.save(_note("FN-RULE", "Company A")))
		site.save(_note("FN-0001", "Company A"))

		self.assertEqual(site.db.end_request(), (["FN-0001", "FN-RULE"], []))

	def test_failing_rule_keeps_its_error_log_and_loses_its_half_write(self):
		def failing(event):
			site.db.write("Flow Note", "FN-HALF")
			self.assertTrue(frappe.flags.in_module_automation)
			raise RuntimeError("rule failed")

		def next_rule(event):
			site.db.write("Flow Note", "FN-NEXT")

		site = _Site(self, rule_body=failing, rules={"flow_09_rules.rules.next_rule": next_rule})
		site.save(_note("FN-0001", "Company A"))

		notes, errors = site.db.end_request()
		self.assertEqual(notes, ["FN-0001", "FN-NEXT"])
		self.assertEqual(errors, ["Module event listener failed: flow_09.note_changed"])

	def test_missing_rule_function_is_logged_and_the_next_record_still_runs(self):
		site = _Site(self)
		broken = patch.object(frappe, "get_attr", side_effect=[AttributeError("no such rule"), site.rule])
		site.save(_note("FN-0001", "Company A"))
		site.save(_note("FN-0002", "Company A"))
		with broken:
			_notes, errors = site.db.end_request()

		self.assertEqual(site.run_names(), ["FN-0002"])
		self.assertEqual(errors, ["Module event listener failed: flow_09.note_changed"])

	def test_rule_that_commits_runs_for_each_of_300_records(self):
		def committing(event):
			site.db.write("Flow Note", f"RULE-{event.payload['name']}")
			site.db.commit()

		site = _Site(self, rule_body=committing)
		names = [f"FN-{index:04}" for index in range(300)]
		for name in names:
			site.save(_note(name, "Company A"))
		notes, errors = site.db.end_request()

		self.assertEqual(site.run_names(), names)
		self.assertEqual(notes, names + [f"RULE-{name}" for name in names])
		self.assertEqual(errors, [])

	def test_rule_that_rolls_back_keeps_the_events_of_the_other_records(self):
		site = _Site(self, rule_body=lambda event: site.db.rollback())
		site.save(_note("FN-0001", "Company A"))
		site.save(_note("FN-0002", "Company A"))
		site.db.commit()
		self.assertEqual(site.run_names(), ["FN-0001", "FN-0002"])

		# The same record publishes again in the next transaction of the same process.
		site.save(_note("FN-0002", "Company A"))
		site.db.commit()
		self.assertEqual(site.run_names(), ["FN-0001", "FN-0002", "FN-0002"])

	def test_rule_rollback_keeps_the_other_callbacks_of_the_user_transaction(self):
		"""A failing rule must not drop a job or message the user change queued for after the commit."""
		site = _Site(self, rule_body=lambda event: site.db.rollback())
		sent = []
		site.save(_note("FN-0001", "Company A"))
		site.db.after_commit.add(lambda: sent.append(bool(frappe.flags.in_module_automation)))
		site.db.commit()

		self.assertEqual(sent, [False])

	def test_rollback_in_an_earlier_callback_does_not_block_later_changes(self):
		site = _Site(self)
		site.db.after_commit.add(site.db.rollback)
		site.save(_note("FN-0001", "Company A"))
		site.db.commit()
		site.save(_note("FN-0001", "Company A"))
		site.db.commit()

		self.assertEqual(site.run_names(), ["FN-0001"])


class TestFlow09Publishing(TestCase):
	def test_record_missing_after_the_commit_runs_no_rule(self):
		site = _Site(self)
		site.db.savepoint("row")
		site.save(_note("FN-UNDONE", "Company A"))
		site.db.rollback(save_point="row")
		# Frappe runs `on_change` for a deleted record too, before it removes the row.
		site.save(_note("FN-DELETED", "Company A"))
		site.db.delete("Flow Note", "FN-DELETED")
		site.save(_note("FN-KEPT", "Company A"))
		site.db.commit()

		self.assertEqual(site.run_names(), ["FN-KEPT"])

	def test_invalid_event_name_is_logged_and_the_record_is_saved(self):
		site = _Site(self, event_name="Note Changed")
		site.save(_note("FN-0001", "Company A"))

		self.assertEqual(site.db.end_request(), (["FN-0001"], ["The event name is not valid."]))
		self.assertEqual(site.runs, [])

	def test_undeclared_record_type_reads_no_subscription(self):
		site = _Site(self)
		with patch.object(automation, "_endpoints_open", return_value=True) as endpoints_open:
			with patch.object(frappe, "get_doctype_app", return_value=MODULE):
				site.save(frappe._dict(doctype="Other Note", name="ON-0001"))
			endpoints_open.assert_not_called()
			site.save(_note("FN-0001", "Company A"))
			endpoints_open.assert_called_once_with(MODULE)
