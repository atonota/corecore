# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.accounting` (CC-P384).

Verifies guest denial and foreign company denial on the two-company `cc-p384` trial site.
"""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p384 import (
	ACCOUNTANT_BETA,
	COMPANY_ALPHA,
	CUSTOMER_ALPHA,
	SENSITIVE_AMOUNTS,
	AccountingTrialCase,
	AccountingTrialSite,
	FakePermissionError,
)


class TestAccountingEndpointAccess(AccountingTrialCase):
	"""Verify guest denial and foreign company denial for every accounting read endpoint."""

	def assert_refused(self, site: AccountingTrialSite, caller: str, action: str, **params) -> None:
		"""Call `action` as `caller`. It must raise 403, leak no amount and mutate no table."""
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_bridge(site, action, **params)
		self.assertEqual(refusal.exception.http_status_code, 403)
		for amount_token in SENSITIVE_AMOUNTS:
			self.assertNotIn(amount_token, str(refusal.exception))
		self.assertEqual(site.tables, before)

	def test_get_party_account_summary_guest_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			"Guest",
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)

	def test_get_party_account_summary_foreign_data_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			ACCOUNTANT_BETA,
			"get_party_account_summary",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)

	def test_list_invoices_guest_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			"Guest",
			"list_invoices",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
		)

	def test_list_invoices_foreign_data_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			ACCOUNTANT_BETA,
			"list_invoices",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
		)

	def test_list_payments_guest_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			"Guest",
			"list_payments",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
		)

	def test_list_payments_foreign_data_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			ACCOUNTANT_BETA,
			"list_payments",
			company=COMPANY_ALPHA,
			party_kind="customer",
			party=CUSTOMER_ALPHA,
		)

	def test_get_cash_flow_guest_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			"Guest",
			"get_cash_flow",
			company=COMPANY_ALPHA,
			from_date="2026-11-01",
			to_date="2026-12-31",
		)

	def test_get_cash_flow_foreign_data_denied(self):
		self.assert_refused(
			AccountingTrialSite(),
			ACCOUNTANT_BETA,
			"get_cash_flow",
			company=COMPANY_ALPHA,
			from_date="2026-11-01",
			to_date="2026-12-31",
		)


# Hide the shared base class so unittest discovery does not run it twice here.
del AccountingTrialCase


if __name__ == "__main__":
	unittest.main()
