# SPDX-License-Identifier: AGPL-3.0
"""Run on a disposable Press site. The invoice client never reaches a network."""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase
from press.press.doctype.invoice import invoice as press_invoice


class TestBillingAddress(IntegrationTestCase):
	def test_save_and_export_billing_identity(self):
		address = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": "CC-P213",
				"address_type": "Billing",
				"address_line1": "Test 213",
				"city": "Ankara",
				"country": "Türkiye",
				"tax_id": "9876543217",
				"tax_office": "Test",
			}
		).insert()
		address.reload()
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"name": "cc-p213.example.test",
				"country": address.country,
				"billing_address": address.name,
				"is_efatura_taxpayer": 1,
				"kep_address": "kep@example.test",
			}
		)
		invoice = frappe.get_doc(
			{"doctype": "Invoice", "team": team.name, "status": "Paid", "amount_paid": 100}
		)
		client = Mock(url="https://ops.example.test")
		client.session.post.return_value.json.return_value = {"message": None}
		with (
			patch.object(press_invoice, "is_frappe_auth_disabled", return_value=False),
			patch.object(invoice, "get_frappeio_connection", return_value=client),
			patch.object(frappe, "get_doc", side_effect=[team, address]),
		):
			invoice.create_invoice_on_frappeio()
		client.session.post.assert_called_once()
		payload = client.session.post.call_args.kwargs["data"]
		self.assertEqual(json.loads(payload["address"])["tax_id"], "9876543217")
		self.assertEqual(json.loads(payload["address"])["tax_office"], "Test")
		self.assertEqual(json.loads(payload["team"])["is_efatura_taxpayer"], 1)
		self.assertEqual(json.loads(payload["team"])["kep_address"], "kep@example.test")

		address.tax_id = "10000000147"
		with self.assertRaises(frappe.ValidationError):
			address.save()
