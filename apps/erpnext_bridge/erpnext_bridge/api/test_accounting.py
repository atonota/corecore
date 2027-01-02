# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.accounting` (CC-P384).

Verifies guest denial and foreign company denial on the two-company `cc-p384` trial site.
The bank matching endpoint (CC-P683) uses the two-company `fin06` trial site.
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
from platform_core.tests.test_cc_p683 import ACCOUNTANT_BETA as BANK_ACCOUNTANT_BETA
from platform_core.tests.test_cc_p683 import FakePermissionError as BankPermissionError
from platform_core.tests.test_cc_p683 import TrialSite as BankTrialSite
from platform_core.tests.test_cc_p683 import call_match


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


class TestBankMatchingEndpointAccess(unittest.TestCase):
	"""CC-P683: guests and accountants of another company cannot reconcile a bank transaction."""

	def assert_refused(self, caller: str) -> None:
		"""Call the endpoint as `caller`. It must raise 403, reconcile nothing and mutate no table."""
		site = BankTrialSite()
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(BankPermissionError) as refusal:
			call_match(site)
		self.assertEqual(refusal.exception.http_status_code, 403)
		self.assertNotIn("ACC-PAY-0001", str(refusal.exception))
		self.assertEqual((site.tables, site.reconcile_calls), (before, 0))

	def test_match_bank_transaction_guest_denied(self):
		self.assert_refused("Guest")

	def test_match_bank_transaction_foreign_data_denied(self):
		self.assert_refused(BANK_ACCOUNTANT_BETA)


# Hide the shared base class so unittest discovery does not run it twice here.
del AccountingTrialCase


if __name__ == "__main__":
	unittest.main()
