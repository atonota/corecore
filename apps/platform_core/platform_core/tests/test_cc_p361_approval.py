# SPDX-License-Identifier: MIT
"""CC-P361: the tenant administrator allows, lists and takes back the operator's access report.

The report itself is tested in `test_cc_p361.py`. These tests start at the administrator's own
endpoints in `platform_core.api.support_consent` and end at the report, so an approval that the
administrator gives is the approval the operator reads with. The site stand-in is shared.
"""

import importlib
import sys
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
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
		sys.modules["platform_core.identity"].api = base.identity_api
		sys.modules.pop("platform_core.api.support_consent", None)
		return importlib.import_module("platform_core.api.support_consent")


def _load_support_session():
	if base.REAL_FRAPPE:
		return importlib.import_module("platform_core.identity.support_session")
	with patch.dict(sys.modules, base._stand_ins()):
		sys.modules["platform_core.identity.support_access"] = base.support_access
		sys.modules.pop("platform_core.identity.support_session", None)
		return importlib.import_module("platform_core.identity.support_session")


consent = _load()
support_session = _load_support_session()


class ConsentSiteTest(base.OperatorTest):
	"""One trial site with its administrator, its members and its recorded decisions."""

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
		site.decisions = []
		patcher = patch.object(consent.audit_history, "append_audit_event", site.decisions.append)
		patcher.start()
		self.addCleanup(patcher.stop)
		# Rows of a request that fails are lost, committed rows stay.
		site.committed = []
		site.frappe.db.commit = lambda: site.committed.extend(site.decisions[len(site.committed) :])
		patcher = patch.object(consent, "filelock", lambda _name: nullcontext())
		patcher.start()
		self.addCleanup(patcher.stop)
		site.frappe.session.data = {}
		site.frappe.get_request_header = lambda _name: None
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


class ReportConsentTest(ConsentSiteTest):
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

	def test_an_operator_acting_as_the_administrator_cannot_decide(self):
		site = self.make_site("cc-p361-k.localhost")
		consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		cases = {
			"impersonation": {"data": {"impersonated_by": base.OPERATOR}, "header": None},
			"token": {"data": {}, "header": "token abc:def"},
		}
		for label, session in cases.items():
			site.frappe.session.data = session["data"]
			site.frappe.get_request_header = lambda _name, header=session["header"]: header
			with self.subTest(session=label):
				self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=24)
				self.assert_status(403, consent.revoke_operator_audit_report)
				self.assert_status(403, consent.list_operator_audit_report_approvals)
		self.assertEqual(len(site.decisions), 1)

	def test_a_new_approval_replaces_the_earlier_one(self):
		site = self.make_site("cc-p361-l.localhost")
		first = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=24)
		second = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=1)
		active = consent.list_operator_audit_report_approvals()
		self.assertEqual([row["approval_id"] for row in active], [second["approval_id"]])

		consent.revoke_operator_audit_report()

		self.assert_status(403, self.read_as, site, base.OPERATOR)
		self.assertEqual(
			[(event.subject, event.reference_name) for event in site.committed],
			[
				("Support access report approval given", first["approval_id"]),
				("Support access report approval revoked", first["approval_id"]),
				("Support access report approval given", second["approval_id"]),
				("Support access report approval revoked", second["approval_id"]),
			],
		)
		self.assertIn("KVKK incelemesi", site.decisions[0].content)

	def test_a_decision_that_was_not_stored_is_not_reported_as_done(self):
		site = self.make_site("cc-p361-m.localhost")
		stored, store_value = site.cache.values, site.cache.set_value
		site.cache.set_value = lambda *_args, **_kwargs: None
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)
		self.assertEqual(stored, {})

		site.cache.set_value = store_value
		given = consent.allow_operator_audit_report(reason="KVKK", hours=1)
		site.cache.set_value = lambda *_args, **_kwargs: None
		self.assert_status(503, consent.revoke_operator_audit_report)
		site.cache.set_value = store_value
		self.assertEqual(consent.list_operator_audit_report_approvals()[0]["approval_id"], given["approval_id"])

	def test_an_approval_that_is_not_confirmed_is_closed_and_recorded(self):
		"""The write worked, but the answer of the cache was lost."""
		site = self.make_site("cc-p361-q.localhost")
		store = base.support_access.FrappeApprovalStore
		with patch.object(store, "read_back", lambda _self, _approval_id: None):
			self.assert_status(503, consent.allow_operator_audit_report, reason="KVKK", hours=24)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])
		self.assert_status(403, self.read_as, site, base.OPERATOR)
		self.assertEqual(
			[(event.subject, event.status) for event in site.committed],
			[
				("Support access report approval given", "Success"),
				("Support access report approval not confirmed", "Failed"),
			],
		)

	def test_no_approval_works_without_its_audit_row(self):
		site = self.make_site("cc-p361-n.localhost")

		def refuse(_event):
			raise RuntimeError("audit history refused")

		with patch.object(consent.audit_history, "append_audit_event", refuse), self.assertRaises(RuntimeError):
			consent.allow_operator_audit_report(reason="KVKK", hours=1)
		self.assert_status(403, self.read_as, site, base.OPERATOR)

	def test_an_approval_stays_visible_when_the_support_user_setting_becomes_a_list(self):
		site = self.make_site("cc-p361-o.localhost")
		consent.allow_operator_audit_report(reason="KVKK", hours=1)
		site.frappe.conf["support_session_user"] = [base.OPERATOR, "cc-p361.ikinci@example.test"]
		self.assertEqual(len(consent.list_operator_audit_report_approvals()), 1)
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)
		consent.revoke_operator_audit_report()
		self.assert_status(403, self.read_as, site, base.OPERATOR)

	def test_the_session_guard_follows_the_administrators_decision(self):
		"""The guard of the support session asks for the same approval as the report."""
		site = self.make_site("cc-p361-p.localhost")

		def allowed() -> bool:
			identity = SimpleNamespace(api=base.identity_api)
			with (
				patch.dict(sys.modules, {"platform_core.identity": identity}),
				patch.object(support_session, "frappe", site.frappe),
			):
				return support_session._is_audit_report_approved()

		site.frappe.session.user = "Guest"
		self.assertFalse(allowed())
		site.frappe.session.user = base.APPROVER
		consent.allow_operator_audit_report(reason="KVKK", hours=1)
		site.frappe.session.user = "Guest"
		self.assertTrue(allowed())
		site.frappe.session.user = base.APPROVER
		consent.revoke_operator_audit_report()
		self.assertFalse(allowed())

	def test_the_administrator_takes_the_approval_back(self):
		site = self.make_site("cc-p361-d.localhost")
		given = consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		self.assertEqual(
			[row["approval_id"] for row in consent.list_operator_audit_report_approvals()], [given["approval_id"]]
		)

		(taken,) = consent.revoke_operator_audit_report()

		self.assertEqual(
			(taken["approval_id"], taken["status"], taken["revoked_by"]),
			(given["approval_id"], "Revoked", base.APPROVER),
		)
		self.assertEqual(consent.revoke_operator_audit_report(), [])
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])
		self.assert_status(403, self.read_as, site, base.OPERATOR)

	def test_an_expired_approval_closes_the_report(self):
		site = self.make_site("cc-p361-e.localhost")
		site.approve([base.access.audit_records.OPERATOR_REPORT_SCOPE], expires_in=-1)
		self.assert_status(403, self.read_as, site, base.OPERATOR)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_only_a_tenant_administrator_of_this_company_decides(self):
		site = self.make_site("cc-p361-f.localhost")
		consent.allow_operator_audit_report(reason="KVKK incelemesi", hours=2)
		# A “Tenant Admin” role without an active membership of this company is not enough.
		site.roles["cc-p361.yabanci@example.test"] = ["Tenant Admin"]
		for user in (base.MEMBER, base.OPERATOR, "Guest", "Administrator", "cc-p361.yabanci@example.test"):
			site.frappe.session.user = user
			with self.subTest(user=user):
				self.assert_status(403, consent.allow_operator_audit_report, reason="x", hours=1)
				self.assert_status(403, consent.list_operator_audit_report_approvals)
				self.assert_status(403, consent.revoke_operator_audit_report)
		site.frappe.session.user = base.APPROVER
		self.assertEqual(len(consent.list_operator_audit_report_approvals()), 1)

	def test_an_administrator_without_the_document_right_is_refused(self):
		site = self.make_site("cc-p361-j.localhost")
		site.withdrawn.add("write")
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_the_endpoint_leaves_approvals_of_other_records_alone(self):
		site = self.make_site("cc-p361-g.localhost")
		other = site.approve([("ToDo", "TODO-0001")])
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])
		self.assertEqual(consent.revoke_operator_audit_report(), [])
		store = base.support_access.FrappeApprovalStore(site.cache)
		self.assertEqual(store.get(other.approval_id).status, "Active")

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
