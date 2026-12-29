# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `platform_core.api.support_consent` (CC-P361)."""

from __future__ import annotations

import unittest

from platform_core.tests import test_cc_p361 as site_harness
from platform_core.tests import test_cc_p361_approval as harness

consent = harness.consent
FOREIGN_SITE = "cc-p361-foreign.localhost"


class TestSupportConsentEndpointAccess(harness.ReportConsentTest):
	"""Verify guest denial and that another site's approval is neither shown, used nor changed."""

	def guest_site(self) -> None:
		self.make_site("cc-p361-guest.localhost", user="Guest")

	def foreign_approval(self):
		"""An approval of another site, in the same cache. The signed-in user is this site's administrator."""
		site = self.make_site("cc-p361-own.localhost")
		scope = [site_harness.access.audit_records.OPERATOR_REPORT_SCOPE]
		return site, site.approve(scope, site=FOREIGN_SITE)

	def test_allow_operator_audit_report_guest_denied(self):
		self.guest_site()
		self.assert_status(403, consent.allow_operator_audit_report, reason="KVKK", hours=1)

	def test_allow_operator_audit_report_foreign_data_denied(self):
		site, _foreign = self.foreign_approval()
		given = consent.allow_operator_audit_report(reason="KVKK", hours=1)
		self.assertEqual(given["site"], site.site)
		site.frappe.local.site = "cc-p361-third.localhost"
		self.assert_status(403, self.read_as, site, site_harness.OPERATOR)

	def test_list_operator_audit_report_approvals_guest_denied(self):
		self.guest_site()
		self.assert_status(403, consent.list_operator_audit_report_approvals)

	def test_list_operator_audit_report_approvals_foreign_data_denied(self):
		self.foreign_approval()
		self.assertEqual(consent.list_operator_audit_report_approvals(), [])

	def test_revoke_operator_audit_report_guest_denied(self):
		self.guest_site()
		self.assert_status(403, consent.revoke_operator_audit_report, approval_id="SUP-0000")

	def test_revoke_operator_audit_report_foreign_data_denied(self):
		site, foreign = self.foreign_approval()
		self.assert_status(403, consent.revoke_operator_audit_report, approval_id=foreign.approval_id)
		store = site_harness.support_access.FrappeApprovalStore(site.cache)
		self.assertEqual(store.get(foreign.approval_id).status, "Active")


if __name__ == "__main__":
	unittest.main()
