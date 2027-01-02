# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.pick_list` (CC-P698)."""

from __future__ import annotations

import copy
import unittest

from platform_core.tests.test_cc_p698 import FakePermissionError, Log03TrialSite, call_endpoint


class TestPickListEndpointAccess(unittest.TestCase):
	"""Verify guest denial and foreign company denial for `erpnext_bridge.api.pick_list`."""

	def _assert_denied(self, endpoint: str, caller: str, *, method: str = "GET", **kwargs) -> None:
		site = Log03TrialSite("log03-guard.example.test", "Log03 Guard Co")
		site.user = caller
		before = copy.deepcopy(site.tables)
		with self.assertRaises(FakePermissionError) as refusal:
			call_endpoint(site, endpoint, method=method, **kwargs)
		self.assertEqual((refusal.exception.http_status_code, site.tables), (403, before))

	def test_get_pick_list_trace_guest_denied(self) -> None:
		self._assert_denied("get_pick_list_trace", "Guest", pick_list="STO-PICK-0001")

	def test_get_pick_list_trace_foreign_data_denied(self) -> None:
		site = Log03TrialSite("log03-guard.example.test", "Log03 Guard Co")
		self._assert_denied("get_pick_list_trace", site.other_company_user, pick_list="STO-PICK-0001")

	def test_complete_pick_list_guest_denied(self) -> None:
		self._assert_denied(
			"complete_pick_list", "Guest", method="POST", pick_list="STO-PICK-0001", expected_version="1"
		)

	def test_complete_pick_list_foreign_data_denied(self) -> None:
		site = Log03TrialSite("log03-guard.example.test", "Log03 Guard Co")
		self._assert_denied(
			"complete_pick_list", site.other_company_user, method="POST", pick_list="STO-PICK-0001", expected_version="1"
		)


if __name__ == "__main__":
	unittest.main()
