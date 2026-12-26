# SPDX-License-Identifier: AGPL-3.0
"""CC-P223: the retention cleanup deletes permanently and removes the company's personal records.

The test calls the product HTTP method ``press_tr.api.retention.purge_expired_records``.
It needs no bench. ``frappe`` is a stub with in-memory tables. Like Frappe, the stub's
``delete_doc`` keeps a copy in "Deleted Document" unless ``delete_permanently`` is true.

Every record is made-up sample data in a test area. Two companies take part.
"""

import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

RETENTION = "PTR Retention Record"
INVITATION = "PTR Team Invitation"
DELETED_DOCUMENT = "Deleted Document"
NOW = datetime(2026, 12, 25, 12, 0, 0)
APPROVER = "approver@example.test"


class PermissionDenied(Exception):
	pass


class ValidationFailed(Exception):
	pass


def matches(row, filters):
	for field, condition in (filters or {}).items():
		field_value = row.get(field)
		if isinstance(condition, list):
			operator, expected = condition
			if operator == "<=" and not (field_value is not None and field_value <= expected):
				return False
			if operator == ">" and not (field_value is not None and field_value > expected):
				return False
		elif field_value != condition:
			return False
	return True


class FakeSite:
	"""One test site with a table per document type and Frappe's "Deleted Document" copies."""

	def __init__(self, tables):
		self.tables = {doctype: {row["name"]: dict(row) for row in rows} for doctype, rows in tables.items()}
		self.tables.setdefault(DELETED_DOCUMENT, {})
		self.reads = []

	def rows(self, doctype):
		return self.tables.setdefault(doctype, {})

	def module(self):
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.ValidationError = ValidationFailed
		frappe._ = lambda text, context=None: text
		frappe.whitelist = lambda **_options: lambda function: function
		frappe.session = SimpleNamespace(user="operator@example.test")
		frappe.only_for = lambda role: None

		def throw(message, exc=None, title=None):
			raise (exc or ValidationFailed)(message)

		def get_doc(doctype, name):
			if doctype != "Team":
				raise AssertionError(f"unexpected document {doctype}")
			return SimpleNamespace(name=name, check_permission=lambda permtype: None)

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None):
			found = sorted(
				(row for row in self.rows(doctype).values() if matches(row, filters)),
				key=lambda row: row["name"],
			)[:limit]
			self.reads.extend(row.get("team") for row in found)
			if pluck:
				return [row[pluck] for row in found]
			return [{field: row.get(field) for field in fields} for row in found]

		def get_value(doctype, filters, fields, as_dict=False, for_update=False):
			if not for_update:
				raise AssertionError("the cleanup must lock the rows before it decides")
			if isinstance(filters, dict):
				found = sorted(name for name, row in self.rows(doctype).items() if matches(row, filters))
				return found[0] if found else None
			row = self.rows(doctype).get(filters)
			if row is None:
				return None
			return {field: row.get(field) for field in fields}

		def delete_doc(doctype, name, ignore_permissions=False, delete_permanently=False):
			row = self.rows(doctype).pop(name)
			if not delete_permanently:
				# Frappe keeps a copy of every deleted record unless asked not to.
				copy_name = f"deleted-{len(self.rows(DELETED_DOCUMENT)) + 1}"
				self.rows(DELETED_DOCUMENT)[copy_name] = {
					"name": copy_name,
					"deleted_doctype": doctype,
					"deleted_name": name,
					"data": dict(row),
				}

		frappe.throw = throw
		frappe.get_doc = get_doc
		frappe.get_all = get_all
		frappe.delete_doc = delete_doc
		frappe.db = SimpleNamespace(get_value=get_value)

		frappe_utils = ModuleType("frappe.utils")
		frappe_utils.now_datetime = lambda: NOW
		frappe.utils = frappe_utils
		return {"frappe": frappe, "frappe.utils": frappe_utils}


def retention(name, team, *, retain_days=-1, legal_hold=0):
	return {
		"name": name,
		"team": team,
		"deletion_status": "Approved",
		"approved_by": APPROVER,
		"approved_at": NOW - timedelta(days=400),
		"retain_until": NOW + timedelta(days=retain_days),
		"legal_hold": legal_hold,
	}


def invitation(name, team):
	return {"name": name, "team": team, "email": f"{name}@example.test", "status": "Pending"}


def load_cleanup_module(modules):
	spec = importlib.util.spec_from_file_location(
		"press_tr.press_identity.retention", APP / "press_tr" / "press_identity" / "retention.py"
	)
	module = importlib.util.module_from_spec(spec)
	with patch.dict(sys.modules, modules):
		spec.loader.exec_module(module)
	return module


def call_purge(site, team):
	"""Call the product HTTP method with the stub ``frappe`` of one test site."""
	modules = site.module()
	package = ModuleType("press_tr.api")
	package.__path__ = [str(APP / "press_tr" / "api")]
	modules["press_tr.api"] = package
	with patch.dict(sys.modules, modules):
		sys.modules.pop("press_tr.press_identity.retention", None)
		spec = importlib.util.spec_from_file_location(
			"press_tr.api.retention", APP / "press_tr" / "api" / "retention.py"
		)
		endpoint = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(endpoint)
		try:
			return endpoint.purge_expired_records(team)
		finally:
			sys.modules.pop("press_tr.press_identity.retention", None)


class RetentionPermanentDeletionTest(unittest.TestCase):
	def test_cc_p223_a_expired_record_and_personal_records_leave_no_copy(self):
		other_invitation = invitation("other-invite", "company-b")
		site = FakeSite(
			{
				RETENTION: [retention("trial-expired", "company-a")],
				INVITATION: [
					invitation("trial-invite-1", "company-a"),
					invitation("trial-invite-2", "company-a"),
					other_invitation,
				],
			}
		)

		cleanup_report = call_purge(site, "company-a")

		self.assertEqual(cleanup_report, {"team": "company-a", "removed": ["trial-expired"]})
		self.assertEqual(site.rows(RETENTION), {})
		self.assertEqual(site.rows(DELETED_DOCUMENT), {})
		# Only the other company's personal record stays.
		self.assertEqual(site.rows(INVITATION), {"other-invite": other_invitation})
		self.assertNotIn("company-b", site.reads)

	def test_cc_p223_b_legal_hold_keeps_every_record(self):
		tables = {
			RETENTION: [
				retention("trial-expired", "company-a"),
				retention("trial-held", "company-a", legal_hold=1),
			],
			INVITATION: [invitation("trial-invite", "company-a")],
		}
		site = FakeSite(tables)

		cleanup_report = call_purge(site, "company-a")

		self.assertEqual(cleanup_report, {"team": "company-a", "removed": []})
		self.assertEqual(set(site.rows(RETENTION)), {"trial-expired", "trial-held"})
		self.assertEqual(set(site.rows(INVITATION)), {"trial-invite"})
		self.assertEqual(site.rows(DELETED_DOCUMENT), {})

	def test_cc_p223_c_second_run_removes_nothing_and_does_not_fail(self):
		kept = retention("trial-still-kept", "company-a", retain_days=30)
		site = FakeSite(
			{
				RETENTION: [retention("trial-expired", "company-a"), kept],
				INVITATION: [invitation("trial-invite", "company-a")],
			}
		)

		first = call_purge(site, "company-a")
		second = call_purge(site, "company-a")

		self.assertEqual(first["removed"], ["trial-expired"])
		self.assertEqual(second, {"team": "company-a", "removed": []})
		self.assertEqual(site.rows(RETENTION), {"trial-still-kept": kept})
		self.assertEqual(site.rows(INVITATION), {})
		self.assertEqual(site.rows(DELETED_DOCUMENT), {})

	def test_cc_p223_personal_record_list_is_checked(self):
		module = load_cleanup_module(FakeSite({}).module())
		self.assertEqual(module.TEAM_PERSONAL_DOCTYPES, ("PTR Team Invitation",))
		doctype_root = APP / "press_tr" / "press_identity" / "doctype"
		for doctype in module.TEAM_PERSONAL_DOCTYPES:
			folder = doctype.lower().replace(" ", "_")
			definition = json.loads((doctype_root / folder / f"{folder}.json").read_text())
			team_fields = [
				field
				for field in definition["fields"]
				if field["fieldname"] == "team" and field.get("options") == "Team"
			]
			# The cleanup finds the records through this link. A type without it would stay.
			self.assertEqual(len(team_fields), 1, doctype)
			self.assertTrue(team_fields[0].get("reqd"), doctype)


if __name__ == "__main__":
	unittest.main()
