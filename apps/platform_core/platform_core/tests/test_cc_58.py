# SPDX-License-Identifier: MIT
"""CC-58: a module action runs in the same process as the request.

The call entry turns the request into a typed command. The registered handler then runs directly.
No HTTP request leaves the server. Each test builds its own site, so the two examples share nothing.
The "etiket" module and its handler live only in this test. The core gets no business model.
"""

import socket
from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe
import requests

from platform_core.api.app_modules import call
from platform_core.shell import app_modules

MODULE = "etiket"
HANDLER = "etiket.api.add_tag"


class _Site:
	"""One isolated test site. The "etiket" module declares one action, "add_tag"."""

	def __init__(self):
		self.tags: list[dict] = []
		self.handler_calls: list[dict] = []
		self.outbound: list[tuple] = []
		self.commands: list = []

		def add_tag(record: str, tag: str):
			self.handler_calls.append({"record": record, "tag": tag})
			entry = {"record": record, "tag": tag}
			self.tags.append(entry)
			return entry

		add_tag.__module__ = "etiket.api"
		self.functions = {HANDLER: add_tag}
		self.whitelisted = [add_tag]
		self.allowed_methods = {add_tag: ["POST"]}

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name == MODULE:
			return {"add_tag": [HANDLER]}
		return {}

	def _outbound(self, *args, **kwargs):
		"""Stands in for every external server. A call here is a test failure."""
		self.outbound.append(args)
		raise AssertionError("A module call must not leave the process.")

	def request(self, **kwargs):
		"""One HTTP request to the module call entry of this site."""
		real_check = app_modules.LocalModuleDispatcher.check_permission
		site = self

		def recording_check(dispatcher, command):
			site.commands.append(command)
			return real_check(dispatcher, command)

		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session"))
			enter(patch.object(frappe.local, "conf", frappe._dict()))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			enter(patch.object(frappe.local, "session", frappe._dict(user="member@example.com")))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
			enter(patch.object(frappe, "allowed_http_methods_for_whitelisted_func", self.allowed_methods))
			enter(patch.object(frappe, "whitelisted", self.whitelisted))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_installed_apps",
					return_value=["frappe", "platform_core", MODULE],
				)
			)
			enter(patch("platform_core.shell.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.api.app_modules._", lambda message, **kw: message))
			enter(patch("platform_core.shell.app_modules.frappe.get_hooks", side_effect=self.hooks))
			enter(
				patch(
					"platform_core.shell.app_modules.frappe.get_attr", side_effect=self.functions.__getitem__
				)
			)
			enter(
				patch("platform_core.shell.app_modules.frappe.get_site_config", return_value=frappe._dict())
			)
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			# The handler runs directly. The generic Frappe dispatcher is not used.
			enter(patch.object(frappe, "call", side_effect=AssertionError("frappe.call was used")))
			# Every way out of the process is closed.
			enter(patch.object(socket.socket, "connect", self._outbound))
			enter(patch.object(socket, "create_connection", self._outbound))
			enter(patch.object(requests.Session, "request", self._outbound))
			enter(patch.object(app_modules.LocalModuleDispatcher, "check_permission", recording_check))
			return unwrap(call)(**kwargs)


class TestModuleActionInProcess(TestCase):
	def test_cc_58_a_add_tag_runs_the_local_handler_once(self):
		"""CC-58-A: the "add_tag" command runs the local handler once."""
		site = _Site()

		tagged = site.request(
			module=MODULE,
			action="add_tag",
			params='{"record": "NOTE-0001", "tag": "acil", "ignore_permissions": 1, "unknown": "x"}',
		)

		self.assertEqual(tagged, {"record": "NOTE-0001", "tag": "acil"})
		self.assertEqual(site.handler_calls, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.tags, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.outbound, [])
		# The request became one typed command before the handler ran.
		self.assertEqual(len(site.commands), 1)
		command = site.commands[0]
		self.assertIsInstance(command, app_modules.ModuleCommand)
		self.assertEqual((command.module, command.action), (MODULE, "add_tag"))
		self.assertEqual(command.params["record"], "NOTE-0001")
		with self.assertRaises(TypeError):
			command.params["tag"] = "changed"

	def test_cc_58_b_unknown_command_calls_no_external_server(self):
		"""CC-58-B: an unknown command is refused. No handler runs and no external server is called."""
		site = _Site()

		with self.assertRaises(frappe.PermissionError):
			site.request(module=MODULE, action="remove_all_tags", params={"record": "NOTE-0002"})

		self.assertEqual(site.handler_calls, [])
		self.assertEqual(site.tags, [])
		self.assertEqual(site.outbound, [])
		self.assertEqual([command.action for command in site.commands], ["remove_all_tags"])

	def test_command_rejects_a_value_that_is_not_text(self):
		for module, action in ((None, "add_tag"), (MODULE, 3), (["etiket"], "add_tag")):
			with (
				self.subTest(module=module, action=action),
				patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
				patch("platform_core.shell.app_modules._", lambda message, **kw: message),
				self.assertRaises(frappe.PermissionError),
			):
				app_modules.ModuleCommand(module, action, {})
