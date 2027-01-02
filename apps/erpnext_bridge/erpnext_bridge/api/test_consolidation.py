# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.consolidation` (CC-P677)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p677 import (
	FOREIGN_USER,
	GROUP_HOLDING,
	RESTRICTED_TOKENS,
	ConsolidationTrialCase,
	FakePermissionError,
	Org02TrialSite,
)


class TestConsolidationEndpointAccess(ConsolidationTrialCase):
	"""Verify guest denial and foreign company denial for `get_consolidated_financial_statement`."""

	def assert_refused(self, caller: str) -> None:
		site = Org02TrialSite(with_restricted_subsidiary=True)
		site.user = caller
		before_tables = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			self.call_consolidation(site, company=GROUP_HOLDING, from_date="2026-01-01", to_date="2026-03-31")
		self.assertEqual((refusal.exception.http_status_code, site.report_calls, site.tables), (403, [], before_tables))
		for secret_token in RESTRICTED_TOKENS:
			self.assertNotIn(secret_token, str(refusal.exception))

	def test_get_consolidated_financial_statement_guest_denied(self):
		self.assert_refused("Guest")

	def test_get_consolidated_financial_statement_foreign_data_denied(self):
		self.assert_refused(FOREIGN_USER)


del ConsolidationTrialCase

if __name__ == "__main__":
	unittest.main()
