# SPDX-License-Identifier: AGPL-3.0
"""CC-45: remove a company's approved records whose retention period has ended.

The test calls the product HTTP method ``press_tr.api.retention.purge_expired_records``.
It needs no bench. ``frappe`` is a stub with an in-memory ``PTR Retention Record`` table. The
stub applies the same filters, row reads and delete permission as the product code asks for.

Every record is made-up sample data in a test area. Two companies take part. Each test uses its
own records.
"""

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

DOCTYPE = "PTR Retention Record"
NOW = datetime(2026, 12, 25, 12, 0, 0)
OPERATOR = "operator@example.test"
APPROVER = "approver@example.test"


class PermissionDenied(Exception):
	pass


class ValidationFailed(Exception):
	pass


def matches(row, filters):
	for field, condition in filters.items():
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


def expect_doctype(doctype):
	if doctype != DOCTYPE:
		raise AssertionError(f"unexpected document type {doctype}")


class FakeSite:
	"""One test site: records, teams the user may write, and the user's roles."""

	def __init__(self, records, writable_teams, roles):
		self.records = {row["name"]: dict(row) for row in records}
		self.writable_teams = set(writable_teams)
		self.roles = set(roles)
		self.reads = []
		self.deleted = []

	def module(self):
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.ValidationError = ValidationFailed
		frappe._ = lambda text, context=None: text
		frappe.whitelist = lambda **_options: lambda function: function
		frappe.session = SimpleNamespace(user=OPERATOR)

		def only_for(role):
			if role not in self.roles:
				raise PermissionDenied(role)

		def throw(message, exc=None, title=None):
			raise (exc or ValidationFailed)(message)

		def get_doc(doctype, name):
			if doctype != "Team":
				raise AssertionError(f"unexpected document {doctype}")

			def check_permission(permtype):
				if name not in self.writable_teams:
					raise PermissionDenied(name)

			return SimpleNamespace(name=name, check_permission=check_permission)

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None):
			if doctype == "PTR Team Invitation":
				# CC-P223 removes the company's personal records. These sites have none.
				return []
			expect_doctype(doctype)
			rows = sorted(
				(row for row in self.records.values() if matches(row, filters or {})),
				key=lambda row: row["name"],
			)[:limit]
			self.reads.extend(row["team"] for row in rows)
			return [{field: row.get(field) for field in fields} for row in rows]

		def get_value(doctype, name, fields, as_dict=False, for_update=False):
			expect_doctype(doctype)
			if not for_update:
				raise AssertionError("the cleanup must lock the row before it decides")
			if isinstance(name, dict):
				# CC-P223: the legal hold check of one company.
				found = sorted(row["name"] for row in self.records.values() if matches(row, name))
				self.reads.extend(name["team"] for _found in found)
				return found[0] if found else None
			row = self.records.get(name)
			if row is None:
				return None
			self.reads.append(row["team"])
			return {field: row.get(field) for field in fields}

		def delete_doc(doctype, name, delete_permanently=False):
			expect_doctype(doctype)
			if not delete_permanently:
				raise AssertionError("the cleanup must not keep a copy in Deleted Document")
			if "System Manager" not in self.roles:
				raise PermissionDenied(name)
			del self.records[name]
			self.deleted.append(name)

		frappe.only_for = only_for
		frappe.throw = throw
		frappe.get_doc = get_doc
		frappe.get_all = get_all
		frappe.delete_doc = delete_doc
		frappe.db = SimpleNamespace(get_value=get_value)

		frappe_utils = ModuleType("frappe.utils")
		frappe_utils.now_datetime = lambda: NOW
		frappe.utils = frappe_utils
		return {"frappe": frappe, "frappe.utils": frappe_utils}


def record(name, team, *, status="Approved", retain_days=-1, legal_hold=0):
	return {
		"name": name,
		"team": team,
		"deletion_status": status,
		"approved_by": APPROVER if status == "Approved" else None,
		"approved_at": NOW - timedelta(days=400) if status == "Approved" else None,
		"retain_until": NOW + timedelta(days=retain_days),
		"legal_hold": legal_hold,
	}


def call_purge(site, team):
	"""Call the product HTTP method with the stub ``frappe`` of one test site.

	``press_tr.api`` imports the whole sign-in stack in its package file. The test loads the
	method's own file, ``api/retention.py``, so only that file and the cleanup module run.
	"""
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


class RetentionCleanupTest(unittest.TestCase):
	def test_cc_45_a_approved_expired_record_is_removed(self):
		site = FakeSite(
			[
				record("trial-expired", "company-a"),
				record("trial-still-kept", "company-a", retain_days=30),
			],
			writable_teams={"company-a"},
			roles={"System Manager"},
		)

		cleanup_report = call_purge(site, "company-a")

		self.assertEqual(cleanup_report, {"team": "company-a", "removed": ["trial-expired"]})
		self.assertEqual(site.deleted, ["trial-expired"])
		# The retention period of the kept record stays as it was.
		self.assertEqual(site.records["trial-still-kept"]["retain_until"], NOW + timedelta(days=30))

	def test_cc_45_b_pending_records_stay_and_other_companies_are_untouched(self):
		# CC-P223 changed the legal hold rule: a hold keeps every record of the company.
		# test_cc_p223.py covers the held company.
		other_company = record("other-company-expired", "company-b")
		site = FakeSite(
			[
				record("trial-expired", "company-a"),
				record("trial-pending", "company-a", status="Pending"),
				other_company,
			],
			writable_teams={"company-a"},
			roles={"System Manager"},
		)

		cleanup_report = call_purge(site, "company-a")

		self.assertEqual(cleanup_report["removed"], ["trial-expired"])
		self.assertIn("trial-pending", site.records)
		self.assertEqual(site.records["other-company-expired"], other_company)
		self.assertNotIn("company-b", site.reads)

	def test_cc_45_company_without_write_permission_is_refused(self):
		site = FakeSite(
			[record("other-company-expired", "company-b")],
			writable_teams={"company-a"},
			roles={"System Manager"},
		)
		with self.assertRaises(PermissionDenied):
			call_purge(site, "company-b")
		self.assertEqual(site.deleted, [])
		self.assertEqual(site.reads, [])

	def test_cc_45_user_without_operator_role_is_refused(self):
		site = FakeSite([record("trial-expired", "company-a")], writable_teams={"company-a"}, roles=set())
		with self.assertRaises(PermissionDenied):
			call_purge(site, "company-a")
		self.assertIn("trial-expired", site.records)


if __name__ == "__main__":
	unittest.main()
