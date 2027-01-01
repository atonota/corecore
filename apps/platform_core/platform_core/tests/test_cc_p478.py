# SPDX-License-Identifier: MIT
"""CC-P478 (AI-03): the AI field read re-checks the user's mask permission.

Isolated sample `ai_03`: one contract on company A with a masked `contract_value` field
(Frappe 16 `mask`). The clerk role has no mask permission, the manager role has it.

- CC-P478-A: the masked field never enters the suggestion context or the tool result of the clerk.
- CC-P478-B: the same field reaches the manager. A user of company B reads nothing of company A.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p478 -v)
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

CONTRACT = "AI03 Contract"
PROJECT = "AI03 Project"
RECORD = "AI03-CON-001"
CLERK = "clerk@company-a.example.test"
MANAGER = "manager@company-a.example.test"
FOREIGN = "member@company-b.example.test"
CONTRACT_VALUE = 845000.25
MASK = "XXXXXXXX"


def _field(fieldname, fieldtype, options="", mask=0):
	return SimpleNamespace(
		fieldname=fieldname, fieldtype=fieldtype, options=options, label=fieldname.title(),
		permlevel=0, hidden=0, read_only=0, mask=mask, reqd=0,
	)


def _module(name, **attributes):
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _Meta:
	"""Server Meta stand-in. `get_masked_fields` answers for the session user, as in Frappe 16."""

	def __init__(self, name, fields, site):
		self.name, self.fields, self.site = name, fields, site
		self.module, self.custom, self.istable, self.issingle, self.title_field = "AI03", 1, 0, 0, "title"

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read", **_kw):
		return [field.fieldname for field in self.fields]

	def get_permlevel_access(self, permission_type="read", **_kw):
		return [0]

	def get_table_fields(self):
		return []

	def get_masked_fields(self, parenttype=None):
		return [field for field in self.fields if field.mask and self.site.user not in self.site.unmaskers]


class _Doc:
	def __init__(self, site, doctype, name, **values):
		self.site, self.doctype, self.name, self.modified = site, doctype, name, "2026-12-31 10:00:00"
		self.values = dict(values)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def __getattr__(self, key):
		if key in ("site", "values"):
			raise AttributeError(key)
		return self.values.get(key)

	def check_permission(self, ptype="read"):
		if not self.site.has_permission(self.doctype, ptype, doc=self):
			raise PermissionError("not permitted")

	def apply_fieldlevel_read_permissions(self):
		# Frappe 16 replaces a masked value with its mask marker for a user without mask permission.
		for field in self.site.metas[self.doctype].get_masked_fields():
			self.values[field.fieldname] = MASK

	def as_dict(self):
		return {"name": self.name, "doctype": self.doctype, "modified": self.modified, **self.values}


class _CompanySite:
	"""Company A's isolated site. Company B's member holds no permission on it."""

	def __init__(self, user):
		self.user = user
		self.unmaskers = {MANAGER}
		self.readers = {CLERK, MANAGER}
		self.metas = {
			PROJECT: _Meta(PROJECT, [_field("title", "Data")], self),
			CONTRACT: _Meta(CONTRACT, [
				_field("subject", "Data"), _field("project", "Link", options=PROJECT),
				_field("contract_value", "Currency", mask=1),
			], self),
		}
		self.projects = {"AI03-PRJ-1": "Ankara bakim", "AI03-PRJ-2": "Izmir kurulum"}
		self.contract = _Doc(
			self, CONTRACT, RECORD, subject="Yillik bakim", project="", contract_value=CONTRACT_VALUE
		)

	def has_permission(self, doctype, ptype="read", doc=None, user=None, **_kw):
		return (user or self.user) in self.readers

	def get_list(self, doctype, fields=None, filters=None, **_kw):
		if doctype != PROJECT or self.user not in self.readers:
			return []
		rows = [{"name": name, "title": title} for name, title in self.projects.items()]
		return [{key: row.get(key) for key in (fields or ["name"])} for row in rows]

	def get_doc(self, doctype, name):
		return _Doc(self, CONTRACT, RECORD, **self.contract.values)

	def frappe_modules(self):
		frappe = _module(
			"frappe", __path__=[], _=lambda text, context=None, **_kw: text,
			DoesNotExistError=LookupError, PermissionError=PermissionError, ValidationError=ValueError,
			AuthenticationError=PermissionError,
			flags=SimpleNamespace(mute_messages=False),
			local=SimpleNamespace(site="ai-03.localhost", module_app={}),
			session=SimpleNamespace(user=self.user),
			conf={
				"sdk_ai_fields": {CONTRACT: ["project"]},
				"ai_reference_suggestion_route": "ai03-route",
			},
			get_meta=lambda doctype: self.metas[doctype],
			has_permission=self.has_permission, get_list=self.get_list, get_doc=self.get_doc,
			get_hooks=lambda *_a, **_kw: [], get_installed_apps=lambda: ["platform_core"],
			clear_messages=lambda: None, log_error=lambda **_kw: None,
			scrub=lambda text: str(text).strip().lower().replace(" ", "_"),
		)
		frappe_utils = _module(
			"frappe.utils", __path__=[], get_datetime=lambda moment: moment,
			get_system_timezone=lambda: "UTC", now_datetime=lambda: datetime(2026, 12, 31, 10),
		)
		# idpass consent is outside this task. Both company A users may have personal data processed.
		return {
			"frappe": frappe, "frappe.utils": frappe_utils,
			"frappe.utils.response": _module("frappe.utils.response", json_handler=str),
			"frappe.mcp": _module("frappe.mcp"), "frappe.mcp.tools": _module("frappe.mcp.tools", ToolArguments=object),
			"pydantic": _module("pydantic", Field=lambda *_a, **_kw: None),
			"platform_core.identity.api": _module("platform_core.identity.api", may_process_personal_data=bool),
		}


class _ContextCapture:
	"""Represents the model gateway. It records the outbound context and picks a permitted record."""

	def __init__(self):
		self.contexts = []

	def select(self, *, candidates, context, **_kw):
		self.contexts.append(dict(context))
		return candidates[-1].record_id


def _enter(test_case, user):
	site = _CompanySite(user)
	test_case.enterContext(patch.dict(sys.modules, site.frappe_modules()))
	names = ("platform_core.ai.policy", "platform_core.ai.fields", "platform_core.ai.tools.read", "platform_core.sdk")
	for module_name in names + ("platform_core.ai.tools.envelope", "platform_core.ai.timestamps"):
		sys.modules.pop(module_name, None)
	policy, fields, read, sdk = (importlib.import_module(name) for name in names)
	ai_pkg = importlib.import_module("platform_core.ai")
	test_case.enterContext(patch.object(ai_pkg, "policy", policy, create=True))
	test_case.enterContext(patch.object(ai_pkg, "fields", fields, create=True))
	return site, sdk, read


class TestCCP478AMaskedFieldStaysOutForClerk(unittest.TestCase):
	def test_cc_p478_a_masked_field_absent_from_clerk_context_and_tool_result(self):
		site, sdk, read = _enter(self, CLERK)
		gateway = _ContextCapture()

		suggestion = sdk.suggest_reference(site.contract, "project", selector=gateway)
		tool_result = read.get_document(CONTRACT, RECORD)

		self.assertEqual(suggestion["record"], "AI03-PRJ-2")
		self.assertEqual(gateway.contexts, [{"subject": "Yillik bakim"}])
		self.assertNotIn("contract_value", tool_result["document"])
		self.assertNotIn(MASK, str(tool_result))
		self.assertNotIn(str(CONTRACT_VALUE), str(tool_result))


class TestCCP478BSameFieldReachesManager(unittest.TestCase):
	def test_cc_p478_b_same_field_reaches_manager_and_foreign_company_reads_nothing(self):
		site, sdk, read = _enter(self, MANAGER)
		gateway = _ContextCapture()

		sdk.suggest_reference(site.contract, "project", selector=gateway)
		tool_result = read.get_document(CONTRACT, RECORD)

		self.assertEqual(gateway.contexts, [{"subject": "Yillik bakim", "contract_value": CONTRACT_VALUE}])
		self.assertEqual(tool_result["document"]["contract_value"], CONTRACT_VALUE)

		site.user = FOREIGN
		sys.modules["frappe"].session.user = FOREIGN
		with self.assertRaises(read.ToolDenied):
			read.get_document(CONTRACT, RECORD)
		with self.assertRaises(PermissionError):
			sdk.suggest_reference(site.contract, "project", selector=gateway)
		self.assertEqual(len(gateway.contexts), 1)


if __name__ == "__main__":
	unittest.main()
