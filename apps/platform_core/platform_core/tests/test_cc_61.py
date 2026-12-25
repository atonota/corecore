# SPDX-License-Identifier: MIT
"""CC-61: a module permission lives in the module's own name space.

The core joins the module name and the declared permission name, for example "etiket.okuma".
The server compares this full name with the roles of the session user.
Each test builds its own site, so the "etiket.okuma" and "belge.okuma" examples share nothing.
The "etiket" and "belge" modules live only in this test. The core gets no business model.
"""

from contextlib import ExitStack
from inspect import unwrap
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call
from platform_core.shell import app_modules


class _Site:
	"""One isolated test site with the "etiket" and "belge" modules."""

	def __init__(self, roles: list[str]):
		self.roles = list(roles)
		self.tags = [{"record": "NOTE-0001", "tag": "acil"}]
		self.handler_calls: list[str] = []

		def list_tags():
			self.handler_calls.append("list_tags")
			return list(self.tags)

		def read_documents():
			self.handler_calls.append("read_documents")
			return ["BELGE-0001"]

		def list_documents():
			self.handler_calls.append("list_documents")
			return ["BELGE-0001"]

		list_tags.__module__ = "etiket.api"
		read_documents.__module__ = "etiket.api"
		list_documents.__module__ = "belge.api"
		self.functions = {
			"etiket.api.list_tags": list_tags,
			"etiket.api.read_documents": read_documents,
			"belge.api.list_documents": list_documents,
		}
		self.whitelisted = list(self.functions.values())
		self.allowed_methods = {function: ["POST"] for function in self.whitelisted}

	def hooks(self, hook: str, app_name: str | None = None):
		declared = {
			("app_module_actions", "etiket"): {
				"list_tags": ["etiket.api.list_tags"],
				"read_documents": ["etiket.api.read_documents"],
			},
			# "read_documents" asks for the permission of another module. The core refuses it.
			("app_module_action_permissions", "etiket"): {
				"list_tags": ["okuma"],
				"read_documents": ["belge.okuma"],
			},
			("app_module_actions", "belge"): {"list_documents": ["belge.api.list_documents"]},
			("app_module_action_permissions", "belge"): {"list_documents": ["okuma"]},
		}
		return declared.get((hook, app_name), {})

	def request(self, **kwargs):
		"""One HTTP request to the module call entry of this site."""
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
					return_value=["frappe", "platform_core", "etiket", "belge"],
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
			# The roles come from the server. The request cannot add one.
			enter(patch("platform_core.shell.app_modules.frappe.get_roles", return_value=self.roles))
			enter(patch("platform_core.shell.app_modules.is_system_user", return_value=True))
			return unwrap(call)(**kwargs)


class TestModulePermissionNameSpace(TestCase):
	def test_cc_61_a_module_read_permission_lists_tags(self):
		"""CC-61-A: a user with the "etiket.okuma" permission lists the tags."""
		site = _Site(roles=["etiket.okuma"])

		tags = site.request(module="etiket", action="list_tags")

		self.assertEqual(tags, [{"record": "NOTE-0001", "tag": "acil"}])
		self.assertEqual(site.handler_calls, ["list_tags"])

	def test_cc_61_b_other_module_permission_is_refused(self):
		"""CC-61-B: the "belge.okuma" permission cannot be used for an "etiket" action."""
		site = _Site(roles=["belge.okuma"])

		# The user has only the permission of the "belge" module.
		with self.assertRaises(frappe.PermissionError):
			site.request(module="etiket", action="list_tags", params={"permission": "belge.okuma"})
		# An "etiket" action that asks for "belge.okuma" is refused too, although the user has it.
		with self.assertRaises(frappe.PermissionError):
			site.request(module="etiket", action="read_documents")
		self.assertEqual(site.handler_calls, [])

		# The same permission still works inside its own module.
		self.assertEqual(site.request(module="belge", action="list_documents"), ["BELGE-0001"])
		self.assertEqual(site.handler_calls, ["list_documents"])

	def test_a_bare_permission_name_is_not_enough(self):
		"""A role named only "okuma" has no module name space, so it opens nothing."""
		site = _Site(roles=["okuma", "Etiket.Okuma"])

		with self.assertRaises(frappe.PermissionError):
			site.request(module="etiket", action="list_tags")
		self.assertEqual(site.handler_calls, [])

	def test_invalid_permission_declaration_is_refused(self):
		for declared in (
			"",
			"etiket.",
			".okuma",
			"etiket.okuma.x",
			"Okuma",
			3,
			None,
			["okuma", "belge.okuma"],
		):
			with self.subTest(declared=declared):
				site = _Site(roles=["etiket.okuma", "belge.okuma"])
				original = site.hooks

				def hooks(hook, app_name=None, declaration=declared):
					if hook == "app_module_action_permissions" and app_name == "etiket":
						return {"list_tags": declaration if isinstance(declaration, list) else [declaration]}
					return original(hook, app_name)

				site.hooks = hooks
				with self.assertRaises(frappe.PermissionError):
					site.request(module="etiket", action="list_tags")
				self.assertEqual(site.handler_calls, [])

	def test_qualified_name_joins_module_and_permission(self):
		self.assertEqual(app_modules.qualified_permission("etiket", "okuma"), "etiket.okuma")
		self.assertEqual(app_modules.qualified_permission("etiket", "etiket.okuma"), "etiket.okuma")
		self.assertIsNone(app_modules.qualified_permission("etiket", "belge.okuma"))
