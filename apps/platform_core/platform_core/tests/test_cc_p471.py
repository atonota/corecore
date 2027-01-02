# SPDX-License-Identifier: MIT
"""CC-P471 (MOD-10): a module is closed and opened again on one company's site.

Each company is its own site with its own site config and its own module records.
The test goes through the same entries as the panel: `set_module_state`, `set_module_setting`
and `call`. The records stand in for the doctypes each module owns. The core never writes them.
"""

from contextlib import ExitStack
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import frappe

from platform_core.api.app_modules import call, set_module_setting, set_module_state
from platform_core.tests import test_cc_57

CLOSED_KEY = "closed_app_modules"
DECLARATIONS = {"belge": {"color": "#111111"}, "etiket": {"color": "#222222"}}


def _create(title: str):
	"""Body of each fake module's "create" action. It writes one record of the module."""
	record = {"title": title}
	records.append(record)  # noqa: F821 - bound per module below
	return record


def _list_records():
	"""Body of each fake module's "list" action."""
	return list(records)  # noqa: F821 - bound per module below


class _Company(test_cc_57._Site):
	"""One company: its own site name, its own site config and its own record store per module."""

	def __init__(self, site: str):
		super().__init__(DECLARATIONS)
		self.name = site
		self.stores: dict[str, list[dict]] = {app: [] for app in self.modules}
		for app in self.modules:
			for action, body in (("create", _create), ("list_records", _list_records)):
				function = self.module_function(app, body)
				function.__globals__["records"] = self.stores[app]
				self.functions[f"{app}.api.{action}"] = function
		self.allowed_methods = dict.fromkeys(self.functions.values(), ["POST"])

	def hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_module_actions" and app_name in self.modules:
			return {action: [f"{app_name}.api.{action}"] for action in ("theme", "create", "list_records")}
		return super().hooks(hook, app_name)

	def enter(self, stack: ExitStack) -> None:
		super().enter(stack)
		stack.enter_context(patch.object(frappe.local, "site", self.name))

	def snapshot(self) -> tuple[dict, dict]:
		return deepcopy(self.config), deepcopy(self.stores)


class TestReopenKeepsCompanySettingsAndRecords(TestCase):
	def setUp(self):
		self.alfa = _Company("alfa.example")
		self.beta = _Company("beta.example")
		for company, color in ((self.alfa, "#aa0000"), (self.beta, "#00bb00")):
			company.request(call, module="belge", action="create", params={"title": f"{company.name} record"})
			company.request(set_module_setting, module="belge", key="color", setting_value=color)

	def test_cc_p471_a_reopen_keeps_settings_and_records_and_other_company(self):
		"""MOD-10-A: alfa closes and opens "belge". Its color and record stay. Beta is not touched."""
		beta_before = self.beta.snapshot()

		self.alfa.request(set_module_state, module="belge", enabled=False)
		self.assertEqual(self.alfa.config[CLOSED_KEY], ["belge"])
		with self.assertRaises(frappe.PermissionError):
			self.alfa.theme("belge")
		# While alfa's module is closed, beta still reads its own color and writes records.
		self.assertEqual(self.beta.theme("belge"), {"color": "#00bb00"})
		self.assertEqual(
			self.beta.request(call, module="belge", action="list_records"), [{"title": "beta.example record"}]
		)
		self.assertEqual(self.beta.snapshot(), beta_before)

		self.alfa.request(set_module_state, module="belge", enabled=True)
		self.assertEqual(self.alfa.config[CLOSED_KEY], [])
		self.assertEqual(self.alfa.theme("belge"), {"color": "#aa0000"})
		self.assertEqual(self.alfa.theme("etiket"), {"color": "#222222"})
		self.assertEqual(
			self.alfa.request(call, module="belge", action="list_records"), [{"title": "alfa.example record"}]
		)
		self.assertEqual(self.alfa.config["app_module_settings"], {"alfa.example:belge:color": "#aa0000"})
		self.assertEqual(self.beta.snapshot(), beta_before)
		self.assertEqual(self.beta.theme("belge"), {"color": "#00bb00"})

	def test_cc_p471_b_user_without_role_cannot_close_reopen_or_reconfigure(self):
		"""MOD-10-B: a user without the System Manager role changes nothing in either company."""
		self.alfa.request(set_module_state, module="belge", enabled=False)
		alfa_before, beta_before = self.alfa.snapshot(), self.beta.snapshot()

		def refuse(role, *args, **kwargs):
			self.assertEqual(role, "System Manager")
			raise frappe.PermissionError

		for company, enabled in ((self.alfa, True), (self.beta, False)):
			with ExitStack() as stack:
				company.enter(stack)
				stack.enter_context(patch.object(frappe, "only_for", side_effect=refuse))
				with self.subTest(site=company.name), self.assertRaises(frappe.PermissionError):
					set_module_state.__wrapped__(module="belge", enabled=enabled)
				with self.subTest(site=company.name), self.assertRaises(frappe.PermissionError):
					set_module_setting.__wrapped__(module="belge", key="color", setting_value="#bad000")

		self.assertEqual(self.alfa.snapshot(), alfa_before)
		self.assertEqual(self.beta.snapshot(), beta_before)
		with self.assertRaises(frappe.PermissionError):
			self.alfa.request(call, module="belge", action="create", params={"title": "while closed"})
		self.assertEqual(self.alfa.stores["belge"], [{"title": "alfa.example record"}])
		self.assertEqual(self.beta.theme("belge"), {"color": "#00bb00"})
