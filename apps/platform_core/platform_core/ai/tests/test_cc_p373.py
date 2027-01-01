# SPDX-License-Identifier: MIT
"""CC-P373-B: a record event that fires a Flow Trigger opens no Flow Session.

`FakeFlow` repeats the steps of Flow's `new_session` and `triggers.fire` (Frappe 16.68.0,
`frappe/flow/lib/session.py` and `frappe/flow/triggers/triggers.py`): the row is inserted, then the
flow server gets the session. The insert runs the "Flow Session" `before_insert` hooks by their dotted
name from `platform_core.hooks`, as Frappe does. A fake `frappe` module stands in for the bench, so the
file runs without one:

	python3 -B -m unittest discover -s apps/platform_core/platform_core/ai/tests -p test_cc_p373.py -v
"""

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[3]
if str(APP) not in sys.path:
	sys.path.insert(0, str(APP))


class FakePermissionError(Exception):
	pass


def fake_frappe():
	module = types.ModuleType("frappe")
	module.PermissionError = FakePermissionError
	module._ = lambda text, context=None: text

	def throw(message, exc=Exception):
		raise exc(message)

	module.throw = throw
	return module


class FakeFlow:
	"""Flow's session start: insert the row with the doc_events hooks, then call the flow server."""

	def __init__(self):
		self.sessions = []
		self.server_sessions = []

	def _run_hooks(self, doc, method):
		hooks = importlib.import_module("platform_core.hooks")
		for path in hooks.doc_events.get("Flow Session", {}).get(method, []):
			module, name = path.rsplit(".", 1)
			getattr(importlib.import_module(module), name)(doc, method)

	def new_session(self, source="Manual", approval_mode=None):
		doc = {
			"doctype": "Flow Session",
			"source": source,
			"approval_mode": "Auto-approve" if source == "Trigger" else approval_mode or "Auto",
		}
		self._run_hooks(doc, "before_insert")
		self.sessions.append(doc)
		self.server_sessions.append(doc)
		return doc

	def fire_record_event(self):
		"""`triggers.fire` runs the agent with source "Trigger" for a saved record."""
		return self.new_session(source="Trigger")


class TestCcP373B(unittest.TestCase):
	def setUp(self):
		patcher = patch.dict(sys.modules, {"frappe": fake_frappe()})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.flow = FakeFlow()

	def test_cc_p373_b_record_event_trigger_opens_no_session(self):
		with self.assertRaises(FakePermissionError):
			self.flow.fire_record_event()
		self.assertEqual(self.flow.sessions, [])
		self.assertEqual(self.flow.server_sessions, [])

	def test_cc_p373_b_manual_auto_approve_session_is_refused(self):
		with self.assertRaises(FakePermissionError):
			self.flow.new_session(approval_mode="Auto-approve")
		self.assertEqual(self.flow.server_sessions, [])

	def test_cc_p373_b_manual_session_that_asks_still_opens(self):
		for mode in ("Ask", "Auto"):
			self.flow.new_session(approval_mode=mode)
		self.assertEqual([doc["approval_mode"] for doc in self.flow.server_sessions], ["Ask", "Auto"])

	def test_cc_p373_b_hook_is_registered_once(self):
		hooks = importlib.import_module("platform_core.hooks")
		self.assertEqual(
			hooks.doc_events["Flow Session"]["before_insert"],
			["platform_core.ai.flow_session_guard.refuse_unattended_session"],
		)


if __name__ == "__main__":
	unittest.main()
