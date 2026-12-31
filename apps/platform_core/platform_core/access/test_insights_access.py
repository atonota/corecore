# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for the whitelisted Insights document guards (CC-P434)."""

from __future__ import annotations

import sys
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p434 import ALERT, IMPORT_JOB, OUTSIDER, TABLE, Harness


class TestInsightsAccessEndpoints(unittest.TestCase):
	def setUp(self) -> None:
		self.harness = Harness()
		patcher = patch.dict(sys.modules, self.harness.modules())
		patcher.start()
		self.addCleanup(patcher.stop)
		sys.modules.pop("platform_core.access.insights_access", None)

	def _assert_denied(self, doctype: str, method: str, user: str) -> None:
		with self.assertRaises(self.harness.frappe.PermissionError):
			self.harness.run_doc_method(doctype, method, user, {"name": "rec-1"})
		self.assertEqual(self.harness.ran, [])

	def test_GuardedInsightsTable_import_to_warehouse_guest_denied(self) -> None:  # noqa: N802
		self._assert_denied(TABLE, "import_to_warehouse", "Guest")

	def test_GuardedInsightsTable_import_to_warehouse_foreign_data_denied(self) -> None:  # noqa: N802
		self._assert_denied(TABLE, "import_to_warehouse", OUTSIDER)

	def test_GuardedInsightsImportJob_enqueue_guest_denied(self) -> None:  # noqa: N802
		self._assert_denied(IMPORT_JOB, "enqueue", "Guest")

	def test_GuardedInsightsImportJob_enqueue_foreign_data_denied(self) -> None:  # noqa: N802
		self._assert_denied(IMPORT_JOB, "enqueue", OUTSIDER)

	def test_GuardedInsightsImportJob_bulk_enqueue_guest_denied(self) -> None:  # noqa: N802
		self._assert_denied(IMPORT_JOB, "bulk_enqueue", "Guest")

	def test_GuardedInsightsImportJob_bulk_enqueue_foreign_data_denied(self) -> None:  # noqa: N802
		self._assert_denied(IMPORT_JOB, "bulk_enqueue", OUTSIDER)

	def test_GuardedInsightsAlert_send_alert_guest_denied(self) -> None:  # noqa: N802
		self._assert_denied(ALERT, "send_alert", "Guest")

	def test_GuardedInsightsAlert_send_alert_foreign_data_denied(self) -> None:  # noqa: N802
		self._assert_denied(ALERT, "send_alert", OUTSIDER)

	def test_GuardedInsightsAlert_test_alert_guest_denied(self) -> None:  # noqa: N802
		self._assert_denied(ALERT, "test_alert", "Guest")

	def test_GuardedInsightsAlert_test_alert_foreign_data_denied(self) -> None:  # noqa: N802
		self._assert_denied(ALERT, "test_alert", OUTSIDER)


if __name__ == "__main__":
	unittest.main()
