# SPDX-License-Identifier: MIT
"""CC-P493 (SIZE-CC-01): `platform_core.ai.fields` is split by responsibility.

Isolated sample `size_cc_01`: one service request DocType on company A. Company B's member and a
company A viewer role hold no read permission on its fields. No production data is used.

- CC-P493-A: `fields.py` and each of its parts hold at most 999 lines. Every part loads through
  `platform_core.ai.fields`.
- CC-P493-B: callers keep the old entry point. The names they use stay on `platform_core.ai.fields`,
  and a framework bound on it reaches the moved field checks for both companies and the viewer role.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p493 -v)
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

AI_DIR = APP_ROOT / "platform_core" / "ai"
MAX_LINES = 999
DOCTYPE = "SIZE01 Service Request"
CLERK = "clerk@company-a.example.test"
VIEWER = "viewer@company-a.example.test"
FOREIGN = "member@company-b.example.test"
# Names that SDK, tool and report callers read from `platform_core.ai.fields`.
CALLER_NAMES = (
	"DateProposal",
	"FieldPolicyService",
	"FieldTypeClassifier",
	"NumberDraftBuilder",
	"ReferenceCandidateFinder",
	"SelectOptionCatalog",
	"SelectOptionService",
	"SiteFieldApprovalPolicy",
	"ToolDenied",
	"allows_report_column",
	"check_filterable",
	"check_not_masked",
	"check_readable",
	"clean",
	"decide_field_changes",
	"extract_field",
	"field_policy_service",
	"field_read_permission_guard",
	"get_meta",
	"is_personal",
	"mask_row",
	"number_drafts",
	"offer_field_changes",
	"readable",
	"record_field_decision",
	"reference_suggestion_service",
	"select_option_service",
	"site_completer",
	"suggestion_source_verifier",
	"summarize_field",
	"writable",
)


def _module(name, **attributes):
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _field(fieldname, fieldtype):
	return SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, options="", permlevel=0, mask=0)


class _Meta:
	"""Server Meta stand-in. Field permissions follow the session user of the site."""

	def __init__(self, site):
		self.site, self.name, self.istable = site, DOCTYPE, 0
		self.fields = [_field("subject", "Data"), _field("amount", "Currency"), _field("internal_note", "Text")]

	def get_field(self, fieldname):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_permitted_fieldnames(self, parenttype=None, permission_type="read", **_kw):
		return [field.fieldname for field in self.fields] if self.site.user == CLERK else []

	def get_permlevel_access(self, permission_type="read", **_kw):
		return [0] if self.site.user == CLERK else []

	def get_table_fields(self):
		return []


def _company_a_frappe(user):
	"""Company A's site. Only `subject` and `amount` are open to AI on its service requests."""
	site = SimpleNamespace(user=user)
	meta = _Meta(site)
	return _module(
		"frappe",
		_=lambda text, context=None, **_kw: text,
		DoesNotExistError=LookupError,
		session=SimpleNamespace(user=user),
		conf={"ai_field_policies": {DOCTYPE: ["subject", "amount"]}},
		get_meta=lambda doctype: meta,
		clear_messages=lambda: None,
	)


def _load_fields(test_case):
	"""Load the entry point against a neutral framework stand-in, as a fresh site process does."""
	test_case.enterContext(patch.dict(sys.modules, {"frappe": _module("frappe", _=lambda text, **_kw: text)}))
	sys.modules.pop("platform_core.ai.fields", None)
	fields = importlib.import_module("platform_core.ai.fields")
	ai_pkg = importlib.import_module("platform_core.ai")
	test_case.enterContext(patch.object(ai_pkg, "fields", fields, create=True))
	return fields


class TestCCP493ASourceAndPartsStaySmall(unittest.TestCase):
	def test_cc_p493_a_fields_source_and_parts_hold_at_most_999_lines(self):
		fields = _load_fields(self)
		sources = [AI_DIR / "fields.py", *sorted((AI_DIR / "field_parts").glob("*.py"))]

		self.assertGreater(len(sources), 2, "fields.py has no parts")
		for source in sources:
			with self.subTest(source=source.name):
				self.assertLessEqual(len(source.read_text(encoding="utf-8").splitlines()), MAX_LINES)
		self.assertTrue(hasattr(fields, "extract_field"))
		for part in sources[1:]:
			if part.stem != "__init__":
				with self.subTest(part=part.stem):
					self.assertIn(f"platform_core.ai.field_parts.{part.stem}", sys.modules)


class TestCCP493BEntryPointKeepsBehaviour(unittest.TestCase):
	def setUp(self):
		self.fields = _load_fields(self)

	def _bind(self, user):
		framework = _company_a_frappe(user)
		self.enterContext(patch.object(self.fields, "frappe", framework))
		self.enterContext(patch.object(self.fields, "_", lambda text, context=None, **_kw: f"[tr] {text}"))
		return self.fields.get_meta(DOCTYPE)

	def test_cc_p493_b_entry_point_names_and_field_checks_for_two_companies(self):
		for name in CALLER_NAMES:
			with self.subTest(name=name):
				self.assertTrue(hasattr(self.fields, name))

		meta = self._bind(CLERK)
		self.assertEqual(self.fields.readable(meta) - set(self.fields.STANDARD_FIELDS), {"subject", "amount"})
		self.fields.check_readable(meta, "subject")
		with self.assertRaises(self.fields.ToolDenied) as closed:
			self.fields.check_readable(meta, "internal_note")
		self.assertEqual(closed.exception.code, "field_not_permitted")
		self.assertEqual(str(closed.exception), "[tr] You may not read field internal_note.")

		for user in (VIEWER, FOREIGN):
			with self.subTest(user=user), patch.object(self.fields.frappe.session, "user", user):
				other = self._bind(user)
				self.assertEqual(self.fields.readable(other), set(self.fields.STANDARD_FIELDS))
				with self.assertRaises(self.fields.ToolDenied) as denied:
					self.fields.check_readable(other, "subject")
				self.assertEqual(denied.exception.code, "field_not_permitted")


if __name__ == "__main__":
	unittest.main()
