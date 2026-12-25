# SPDX-License-Identifier: MIT
"""CC-180: a module call picks the handler of the version the client names.

The module declares one handler per version in the `app_module_action_versions` hook.
The call entry matches the version name exactly and reports the version it used in a response header.
Each test builds its own site, so the "supported first version" and "unknown version" examples share nothing.
The "etiket" module and its handlers live only in this test. No real key or external server is used.
"""

import socket
from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe
import requests

from platform_core.api.app_modules import VERSION_HEADER, call
from platform_core.shell import app_modules

MODULE = "etiket"
V1 = "etiket.api.list_tags_v1"
V2 = "etiket.api.list_tags_v2"
CURRENT = "etiket.api.list_tags"


class _Site:
	"""One isolated test site. "list_tags" has a first and a second version and an unversioned handler."""

	def __init__(self):
		self.calls: list[tuple[str, str]] = []
		self.outbound: list[tuple] = []
		self.response_headers: dict[str, str] = {}

		def list_tags_first_form(record: str):
			self.calls.append(("1", record))
			return {"record": record, "tags": ["acil"]}

		def list_tags_second_form(record: str):
			self.calls.append(("2", record))
			return {"record": record, "items": [{"tag": "acil", "color": "red"}]}

		def list_tags(record: str):
			self.calls.append(("current", record))
			return {"record": record, "items": [{"tag": "acil"}]}

		handlers = {V1: list_tags_first_form, V2: list_tags_second_form, CURRENT: list_tags}
		for path, function in handlers.items():
			function.__module__ = "etiket.api"
		self.functions = handlers
		self.whitelisted = list(handlers.values())
		self.allowed_methods = {function: ["POST"] for function in handlers.values()}

	def hooks(self, hook: str, app_name: str | None = None):
		if app_name != MODULE:
			return {}
		if hook == "app_module_actions":
			return {"list_tags": [CURRENT]}
		if hook == "app_module_action_versions":
			# Frappe turns each leaf of a nested hook dict into a list.
			return {"list_tags": {"1": [V1], "2": [V2]}}
		return {}

	def _outbound(self, *args, **kwargs):
		self.outbound.append(args)
		raise AssertionError("A module call must not leave the process.")

	def request(self, **kwargs):
		with ExitStack() as stack:
			enter = stack.enter_context
			enter(patch("platform_core.api.app_modules.require_session"))
			enter(patch.object(frappe.local, "conf", frappe._dict()))
			enter(patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)))
			enter(patch.object(frappe.local, "session", frappe._dict(user="member@example.com")))
			enter(patch.object(frappe.local, "request", SimpleNamespace(method="POST"), create=True))
			enter(patch.object(frappe.local, "response_headers", self.response_headers))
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
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			enter(patch.object(socket.socket, "connect", self._outbound))
			enter(patch.object(socket, "create_connection", self._outbound))
			enter(patch.object(requests.Session, "request", self._outbound))
			return unwrap(call)(**kwargs)


class TestVersionedModuleAction(TestCase):
	def test_cc_180_a_first_version_keeps_the_old_fields(self):
		"""CC-180-A: an old client that names version "1" gets the same fields as before."""
		site = _Site()

		reply = site.request(module=MODULE, action="list_tags", params={"record": "NOTE-0001"}, version="1")

		self.assertEqual(reply, {"record": "NOTE-0001", "tags": ["acil"]})
		self.assertEqual(site.calls, [("1", "NOTE-0001")])
		self.assertEqual(site.response_headers[VERSION_HEADER], "1")
		self.assertEqual(site.outbound, [])

	def test_cc_180_b_unknown_version_calls_no_handler(self):
		"""CC-180-B: an unknown version is refused. No handler runs, not even a near or default one."""
		for version in ("3", "v1", "1.0", " 1", "01", "", "latest"):
			with self.subTest(version=version):
				site = _Site()

				with self.assertRaises(frappe.PermissionError):
					site.request(module=MODULE, action="list_tags", params={"record": "NOTE-0002"}, version=version)

				self.assertEqual(site.calls, [])
				self.assertNotIn(VERSION_HEADER, site.response_headers)
				self.assertEqual(site.outbound, [])

	def test_each_version_runs_its_own_handler(self):
		site = _Site()

		reply = site.request(module=MODULE, action="list_tags", params={"record": "NOTE-0003"}, version="2")

		self.assertEqual(reply, {"record": "NOTE-0003", "items": [{"tag": "acil", "color": "red"}]})
		self.assertEqual(site.calls, [("2", "NOTE-0003")])
		self.assertEqual(site.response_headers[VERSION_HEADER], "2")

	def test_call_without_version_keeps_the_unversioned_handler(self):
		site = _Site()

		reply = site.request(module=MODULE, action="list_tags", params={"record": "NOTE-0004"})

		self.assertEqual(reply, {"record": "NOTE-0004", "items": [{"tag": "acil"}]})
		self.assertEqual(site.calls, [("current", "NOTE-0004")])
		self.assertNotIn(VERSION_HEADER, site.response_headers)

	def test_version_of_an_undeclared_action_is_refused(self):
		site = _Site()

		with self.assertRaises(frappe.PermissionError):
			site.request(module=MODULE, action="remove_tags", params={"record": "NOTE-0005"}, version="1")

		self.assertEqual(site.calls, [])

	def test_version_handler_must_belong_to_the_module(self):
		site = _Site()
		site.hooks = lambda hook, app_name=None: (
			{"list_tags": {"1": ["belge.api.list_all"]}} if hook == "app_module_action_versions" else {}
		)

		with self.assertRaises(frappe.PermissionError):
			site.request(module=MODULE, action="list_tags", params={"record": "NOTE-0006"}, version="1")

		self.assertEqual(site.calls, [])

	def test_command_rejects_a_version_that_is_not_text(self):
		for version in (1, ["1"], {"1": 1}):
			with (
				self.subTest(version=version),
				patch.object(frappe.local, "flags", frappe._dict(mute_messages=True)),
				patch("platform_core.shell.app_modules._", lambda message, **kw: message),
				self.assertRaises(frappe.PermissionError),
			):
				app_modules.ModuleCommand(MODULE, "list_tags", {}, version)
