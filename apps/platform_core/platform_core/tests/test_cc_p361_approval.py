# SPDX-License-Identifier: MIT
"""CC-P361: the tenant administrator allows, lists and takes back the operator's access report.

The report itself is tested in `test_cc_p361.py`. These tests start at the administrator's own
endpoints in `platform_core.api.support_consent` and end at the report, so an approval that the
administrator gives is the approval the operator reads with. The site stand-in is shared.
"""

import importlib
import sys
import unittest
from unittest.mock import patch

from platform_core.tests import test_cc_p361 as base

REPORT_SCOPE = [{"doctype": "Access Audit Report", "record_name": "kvkk"}]


def _load():
	if base.REAL_FRAPPE:
		return importlib.import_module("platform_core.api.support_consent")
	with patch.dict(sys.modules, base._stand_ins()):
		sys.modules["platform_core.identity.api"] = base.identity_api
		sys.modules["platform_core.identity.support_access"] = base.support_access
		sys.modules["platform_core.access.audit_records"] = base.access.audit_records
		sys.modules["platform_core.access"].audit_records = base.access.audit_records
		sys.modules["platform_core.identity"].support_access = base.support_access
		sys.modules.pop("platform_core.api.support_consent", None)
		return importlib.import_module("platform_core.api.support_consent")


consent = _load()


class ReportConsentTest(base.OperatorTest):
	def make_site(self, name: str, user: str = base.APPROVER) -> base.OperatorSite:
		site = super().make_site(name, user)
		patcher = patch.object(consent, "frappe", site.frappe)
		patcher.start()
		self.addCleanup(patcher.stop)
		# “Tenant Admin” has full rights on “User Permission” (`access/tenant_admin.py`, `GRANTS`).
		site.withdrawn = set()
		site.frappe.has_permission = lambda doctype, ptype: (
			doctype == "User Permission"
			and "Tenant Admin" in site.frappe.get_roles()
			and ptype not in site.withdrawn
		)
		members = {base.APPROVER: "Tenant Admin", base.MEMBER: "Employee"}
		patcher = patch.object(
			base.identity_api.site_membership, "active_membership", lambda user, _organization: members.get(user)
		)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.fill(site)
		return site

	def read_as(self, site, user: str):
		previous, site.frappe.session.user = site.frappe.session.user, user
		try:
			return site.call("list_operator_audit_records", record_type="Activity Log")
		finally:
			site.frappe.session.user = previous

	def assert_status(self, status: int, action, *args, **kwargs) -> None:
		with self.assertRaises(Exception) as raised:
			action(*args, **kwargs)
		self.assertEqual(getattr(raised.exception, "http_status_code", None), status)

	def test_the_operator_reads_only_after_the_administrator_allows_it(self):
		site = self.make_site("cc-p361-c.localhost")
		self.assert_status(403, self.read_as, site, base.OPERATOR)

		given = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)

		self.assertEqual(given["status"], "Active")
		self.assertEqual(given["scope"], REPORT_SCOPE)
		self.assertEqual((given["operator"], given["approved_by"]), (base.OPERATOR, base.APPROVER))
		self.assertAlmostEqual(given["expires_at"] - given["approved_at"], 2 * 3600, delta=5)
		page = self.read_as(site, base.OPERATOR)
		self.assertEqual(page["approval_id"], given["approval_id"])
		self.assertNotIn(base.MEMBER, str(page))
		self.assertEqual(len(site.inserted), 1)

	def test_the_approval_opens_no_other_record(self):
		site = self.make_site("cc-p361-c2.localhost")
		consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		site.frappe.session.user = base.OPERATOR
		self.assertIsNone(base.identity_api.support_approval_id(doctype="ToDo", record_name="TODO-0001"))
		self.assertIsNone(
			base.identity_api.support_approval_id(doctype="Access Audit Report", record_name="other")
		)

	def test_the_administrator_takes_the_approval_back(self):
		site = self.make_site("cc-p361-d.localhost")
		given = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		self.assertEqual(
			[row["approval_id"] for row in consent.list_operator_audit_report_approvals()], [given["approval_id"]]
		)

		taken = consent.revoke_operator_audit_report(approval_id=given["approval_id"])

		self.assertEqual((taken["status"], taken["revoked_by"]), ("Revoked", base.APPROVER))
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])
		self.assert_status(403, self.read_as, site, base.OPERATOR)

	def test_an_expired_approval_closes_the_report(self):
		site = self.make_site("cc-p361-e.localhost")
		site.approve([base.access.audit_records.OPERATOR_REPORT_SCOPE], expires_in=-1)
		self.assert_status(403, self.read_as, site, base.OPERATOR)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_only_a_tenant_administrator_of_this_company_decides(self):
		site = self.make_site("cc-p361-f.localhost")
		given = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		# A “Tenant Admin” role without an active membership of this company is not enough.
		site.roles["cc-p361.yabanci@example.test"] = ["Tenant Admin"]
		for user in (base.MEMBER, base.OPERATOR, "Guest", "Administrator", "cc-p361.yabanci@example.test"):
			site.frappe.session.user = user
			with self.subTest(user=user):
				self.assert_status(403, consent.allow_operator_audit_report, reason="x", hours=1)
				self.assert_status(403, consent.list_operator_audit_report_approvals)
				self.assert_status(403, consent.revoke_operator_audit_report, approval_id=given["approval_id"])
		site.frappe.session.user = base.APPROVER
		self.assertEqual(len(consent.list_operator_audit_report_approvals()), 1)

	def test_an_administrator_without_the_document_right_is_refused(self):
		site = self.make_site("cc-p361-j.localhost")
		site.withdrawn.add("write")
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_the_endpoint_takes_back_only_approvals_of_the_report(self):
		site = self.make_site("cc-p361-g.localhost")
		other = site.approve([("ToDo", "TODO-0001")])
		self.assert_status(403, consent.revoke_operator_audit_report, approval_id=other.approval_id)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_a_wrong_reason_or_time_gets_400_and_gives_nothing(self):
		site = self.make_site("cc-p361-h.localhost")
		for query in (
			{"reason": "", "hours": 1},
			{"reason": "   ", "hours": 1},
			{"reason": 5, "hours": 1},
			{"reason": "x" * 2001, "hours": 1},
			{"reason": "KVKK", "hours": 0},
			{"reason": "KVKK", "hours": 25},
			{"reason": "KVKK", "hours": "abc"},
			{"reason": "KVKK", "hours": True},
			{"reason": "KVKK", "hours": 1.5},
		):
			with self.subTest(query=query):
				self.assert_status(400, consent.allow_operator_audit_report, **query)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])
		self.assert_status(403, self.read_as, site, base.OPERATOR)

	def test_a_site_without_a_support_user_gives_no_approval(self):
		site = self.make_site("cc-p361-i.localhost")
		del site.frappe.conf["support_session_user"]
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)


if __name__ == "__main__":
	unittest.main()
