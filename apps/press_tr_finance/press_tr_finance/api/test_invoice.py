# SPDX-License-Identifier: MIT
"""Authorization checks of create-fc-invoice on a site with the app installed.

These tests need a site, so the bench test runner runs them. The bench-free CC-P210 tests are
in apps/press_tr_finance/tests/test_cc_p210.py.
"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from press_tr_finance.api.invoice import create_fc_invoice

TEAM = json.dumps({"name": "team-sample", "billing_name": "Sample Team"})
INVOICE = json.dumps(
	{
		"name": "INV-SAMPLE-1",
		"team": "team-sample",
		"type": "Subscription",
		"status": "Paid",
		"currency": "TRY",
	}
)


class CreateFcInvoiceAuthorizationTest(unittest.TestCase):
	def test_create_fc_invoice_guest_denied(self):
		with (
			patch.object(frappe, "session", SimpleNamespace(user="Guest")),
			patch("press_tr_finance.api.invoice.PressInvoiceReceiver") as receiver,
			self.assertRaises(frappe.PermissionError),
		):
			create_fc_invoice(team=TEAM, address='""', invoice=INVOICE)
		receiver.assert_not_called()

	def test_create_fc_invoice_foreign_data_denied(self):
		# A signed-in user without the receiver right cannot read or write another team's
		# invoice link, and no document is opened for it.
		with (
			patch.object(frappe, "session", SimpleNamespace(user="restricted@example.test")),
			patch.object(frappe, "has_permission", return_value=False),
			patch("press_tr_finance.api.invoice.PressInvoiceReceiver") as receiver,
			self.assertRaises(frappe.PermissionError),
		):
			create_fc_invoice(team=TEAM, address='""', invoice=INVOICE)
		receiver.assert_not_called()
