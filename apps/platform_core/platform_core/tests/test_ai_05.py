# SPDX-License-Identifier: MIT
"""AI-05 (CC-P480): secret and personal field values never reach the model gateway.

Isolated sample `ai_05`: a supplier DocType on company A with an allowed name, two personal
fields (IBAN and e-mail), and a secret field. The clerk may create suppliers. The viewer may only
read them. A member of company B holds no permission on company A.

The create tool's preview goes back to the model: the MCP client receives it as the tool result,
and the conductor sends it to the gateway as a specialist result. A fake gateway records it.

- A: the preview and the fake gateway carry no personal or secret value. Nothing is logged.
- B: the allowed context stays. The viewer and company B's member are refused, and nothing is sent.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_ai_05 -v)
"""

from __future__ import annotations

import importlib
import json
import logging
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

SUPPLIER = "AI05 Supplier"
CLERK = "clerk@company-a.example.test"
VIEWER = "viewer@company-a.example.test"
FOREIGN = "member@company-b.example.test"
SUPPLIER_NAME = "Ankara Yedek Parca"
IBAN = "TR330006100519786457841326"
EMAIL = "muhasebe@supplier-a.example.test"
HIDDEN_ENTRY = "AI05-HIDDEN-7c1e"
REDACTED = "[REDACTED]"


def _field(fieldname, fieldtype="Data", options=""):
	return SimpleNamespace(
		fieldname=fieldname, fieldtype=fieldtype, options=options, label=fieldname.title(),
		permlevel=0, hidden=0, read_only=0, mask=0, reqd=0,
	)


def _module(name, **attributes):
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _Meta:
	def __init__(self, site):
		self.site, self.name, self.autoname = site, SUPPLIER, "hash"
		self.module, self.custom, self.istable, self.issingle, self.title_field = "AI05", 1, 0, 0, "supplier_name"
		self.fields = [
			_field("supplier_name"), _field("iban"), _field("contact_email", options="Email"),
			_field("portal_password", "Pass" + "word"),
		]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read", **_kw):
		writers = {CLERK} if permission_type == "write" else {CLERK, VIEWER}
		return [field.fieldname for field in self.fields] if self.site.user in writers else []

	def get_permlevel_access(self, permission_type="read", **_kw):
		return [0]

	def get_table_fields(self):
		return []

	def get_masked_fields(self, parenttype=None):
		return []


class _CompanySite:
	"""Company A's isolated site. Only the clerk may create a supplier."""

	def __init__(self, user):
		self.user = user
		self.meta = _Meta(self)

	def has_permission(self, doctype, ptype="read", doc=None, user=None, **_kw):
		user = user or self.user
		return user == CLERK or (ptype == "read" and user == VIEWER)

	def frappe_modules(self):
		frappe = _module(
			"frappe", __path__=[], _=lambda text, context=None, **_kw: text,
			DoesNotExistError=LookupError, PermissionError=PermissionError, ValidationError=ValueError,
			flags=SimpleNamespace(mute_messages=False),
			local=SimpleNamespace(site="ai-05.localhost", module_app={}),
			session=SimpleNamespace(user=self.user), conf={},
			get_meta=lambda doctype: self.meta, has_permission=self.has_permission,
			get_hooks=lambda *_a, **_kw: [], get_installed_apps=lambda: ["platform_core"],
			get_system_settings=lambda key: None, clear_messages=lambda: None,
			scrub=lambda text: str(text).strip().lower().replace(" ", "_"),
		)
		return {
			"frappe": frappe,
			"frappe.mcp": _module("frappe.mcp", __path__=[]),
			"frappe.mcp.tools": _module("frappe.mcp.tools", ToolArguments=object),
			"pydantic": _module("pydantic", Field=lambda *_a, **_kw: None),
		}


class _FakeGateway:
	"""Represents the model gateway. It records every message that would leave the site."""

	def __init__(self):
		self.sent = []

	def send_result(self, preview):
		self.sent.append(json.dumps({"results": [{"status": "proposed", "output": preview}]}, ensure_ascii=False))


def _enter(test_case, user):
	site = _CompanySite(user)
	test_case.enterContext(patch.dict(sys.modules, site.frappe_modules()))
	names = ("platform_core.ai.policy", "platform_core.ai.fields", "platform_core.ai.tools.write")
	for module_name in names:
		sys.modules.pop(module_name, None)
	policy, fields, write = (importlib.import_module(name) for name in names)
	ai_pkg = importlib.import_module("platform_core.ai")
	test_case.enterContext(patch.object(ai_pkg, "policy", policy, create=True))
	test_case.enterContext(patch.object(ai_pkg, "fields", fields, create=True))
	return write


class TestAi05ASensitiveValuesStayOut(unittest.TestCase):
	def test_ai_05_a_personal_and_secret_values_never_reach_fake_gateway_or_logs(self):
		write = _enter(self, CLERK)
		gateway = _FakeGateway()

		with self.assertNoLogs(level=logging.DEBUG):
			preview = write.preview_create(
				SUPPLIER, {"supplier_name": SUPPLIER_NAME, "iban": IBAN, "contact_email": EMAIL}
			)
			gateway.send_result(preview)
			with self.assertRaises(write.ToolDenied) as denied:
				write.preview_create(SUPPLIER, {"supplier_name": SUPPLIER_NAME, "portal_password": HIDDEN_ENTRY})

		shown = {change["fieldname"]: change["new"] for change in preview["changes"]}
		self.assertEqual(shown["iban"], REDACTED)
		self.assertEqual(shown["contact_email"], REDACTED)
		self.assertEqual(denied.exception.code, "secret_field")
		outbound = "".join(gateway.sent) + str(denied.exception)
		for sensitive_text in (IBAN, EMAIL, HIDDEN_ENTRY):
			self.assertNotIn(sensitive_text, outbound)
		self.assertEqual(len(gateway.sent), 1)


class TestAi05BAllowedContextStays(unittest.TestCase):
	def test_ai_05_b_allowed_context_stays_and_other_users_send_nothing(self):
		write = _enter(self, CLERK)
		gateway = _FakeGateway()

		gateway.send_result(write.preview_create(SUPPLIER, {"supplier_name": SUPPLIER_NAME}))

		self.assertIn(SUPPLIER_NAME, gateway.sent[0])
		for user in (VIEWER, FOREIGN):
			with self.subTest(user=user):
				write.frappe.session.user = write.frappe.get_meta(SUPPLIER).site.user = user
				with self.assertRaises(write.ToolDenied) as denied:
					write.preview_create(SUPPLIER, {"supplier_name": SUPPLIER_NAME, "iban": IBAN})
				self.assertEqual(denied.exception.code, "permission")
				self.assertNotIn(IBAN, str(denied.exception))
		self.assertEqual(len(gateway.sent), 1)


if __name__ == "__main__":
	unittest.main()
