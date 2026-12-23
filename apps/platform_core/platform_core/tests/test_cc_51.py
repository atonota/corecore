# SPDX-License-Identifier: MIT
"""CC-51: a module answers only the actions its class interface declares."""

from inspect import unwrap
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call_action
from platform_core.sdk import Module

MODULE_CLASS = "cc_sample.notes.Notes"


def _site(calls: list):
	"""Build one isolated sample module. Each test gets its own class and call log."""

	class Notes(Module):
		actions = ("list_notes",)

		def permitted(self, action):
			return True

		def list_notes(self):
			calls.append("list_notes")
			return [{"name": "NOTE-1"}, {"name": "NOTE-2"}]

		def clear(self):
			calls.append("clear")

		def _clear(self):
			calls.append("_clear")

	hook = {"name": "notes", "version": "1.0.0", "actions": ["list_notes", "clear"]}
	conf = frappe._dict(sdk_enabled_apps=["cc_sample"])
	return (
		patch("platform_core.api.app_modules.require_session"),
		patch.object(frappe, "get_installed_apps", return_value=["cc_sample"], create=True),
		patch.object(frappe, "conf", conf, create=True),
		patch.object(
			frappe,
			"get_hooks",
			side_effect=lambda name, app_name=None: [dict(hook, module_class=MODULE_CLASS)] if name == "sdk_modules" else [],
			create=True,
		),
		patch.object(frappe, "get_attr", side_effect={MODULE_CLASS: Notes}.__getitem__, create=True),
	)


def _run(calls: list, action: str):
	session, apps, conf, hooks, loader = _site(calls)
	with session, apps, conf, hooks, loader:
		return unwrap(call_action)("cc_sample.notes", action)


class TestCC51(TestCase):
	def test_cc_51_a_public_list_action_returns_sample_list(self):
		calls = []
		self.assertEqual(_run(calls, "list_notes"), [{"name": "NOTE-1"}, {"name": "NOTE-2"}])
		self.assertEqual(calls, ["list_notes"])

	def test_cc_51_b_private_clear_action_is_not_called(self):
		for action in ("_clear", "clear", "permitted", "call", "__init__"):
			with self.subTest(action=action):
				calls = []
				with self.assertRaises(frappe.PermissionError):
					_run(calls, action)
				self.assertEqual(calls, [])

	def test_module_without_permission_is_denied(self):
		calls = []
		class Closed(Module):
			actions = ("list_notes",)

			def list_notes(self):
				calls.append("list_notes")

		with self.assertRaises(PermissionError):
			Closed().call("list_notes")
		self.assertEqual(calls, [])
