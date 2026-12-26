# SPDX-License-Identifier: MIT
"""Guest and foreign data denial of each `platform_core.api.billing` endpoint (CC-P359, G-143).

The harness of tests/test_cc_p359.py stands in Frappe, Press and the key layer. A guest and a
member of another company are refused before Press is called, so no billing data leaves.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

from platform_core.tests.test_cc_p359 import (  # noqa: E402
	ADMIN,
	OUTSIDER,
	BillingHarness,
	_PermissionError,
)

ARGUMENTS = {
	"list_plans": {},
	"start_payment": {"amount": "250.00"},
	"list_invoices": {},
	"download_invoice_pdf": {"invoice": "INV-OWN-1"},
	"list_payment_methods": {},
	"get_credit": {},
}


class BillingEndpointAccessTests(BillingHarness):
	def _refused(self, caller: str, endpoint: str, **arguments) -> None:
		with self.assertRaises(_PermissionError) as refused:
			self._call(caller, endpoint, **(arguments or ARGUMENTS[endpoint]))
		self.assertEqual(self.press.calls, [])
		self.assertNotIn("filecontent", self.response)
		self.assertNotIn("INV-OWN", str(refused.exception))

	def test_list_plans_guest_denied(self) -> None:
		self._refused("Guest", "list_plans")

	def test_list_plans_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "list_plans")

	def test_start_payment_guest_denied(self) -> None:
		self._refused("Guest", "start_payment")
		self.assertEqual(self.layer.scopes, [])

	def test_start_payment_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "start_payment")
		self.assertEqual(self.layer.scopes, [])

	def test_list_invoices_guest_denied(self) -> None:
		self._refused("Guest", "list_invoices")

	def test_list_invoices_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "list_invoices")

	def test_download_invoice_pdf_guest_denied(self) -> None:
		self._refused("Guest", "download_invoice_pdf")

	def test_download_invoice_pdf_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "download_invoice_pdf")
		# An administrator of this site asks for another team's invoice. Press refuses it.
		with self.assertRaises(_PermissionError):
			self._call(ADMIN, "download_invoice_pdf", invoice="INV-FOREIGN-1")
		self.assertNotIn("filecontent", self.response)

	def test_list_payment_methods_guest_denied(self) -> None:
		self._refused("Guest", "list_payment_methods")

	def test_list_payment_methods_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "list_payment_methods")

	def test_get_credit_guest_denied(self) -> None:
		self._refused("Guest", "get_credit")

	def test_get_credit_foreign_data_denied(self) -> None:
		self._refused(OUTSIDER, "get_credit")


if __name__ == "__main__":
	unittest.main()
