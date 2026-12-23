"""Regression tests for exact budget comparisons on MariaDB."""

from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from platform_core.model_gateway import gateway, ledger


class TestLedger(IntegrationTestCase):
	def test_budget_preserves_all_stored_decimal_places(self):
		provider = frappe.get_doc(
			{
				"doctype": "PLT AI Provider",
				"provider_name": f"Ledger fixture {uuid4().hex}",
				"adapter": "openai",
			}
		).insert()
		account = frappe.get_doc(
			{
				"doctype": "PLT AI Account",
				"provider": provider.name,
				"account_name": "Exact budget fixture",
				"has_monthly_budget": 1,
				"currency": "USD",
			}
		).insert()
		frappe.db.set_value(
			"PLT AI Account", account.name, "monthly_budget", Decimal("100000000000.123456792")
		)
		api_name = str(uuid4())
		model_name = str(uuid4())
		for outcome, known, amount in (
			("success", 1, Decimal("100000000000.123456789")),
			("pending", 0, Decimal("0.000000001")),
		):
			name = uuid4().hex
			frappe.get_doc(
				{
					"doctype": "PLT AI Usage Log",
					"name": name,
					"attempted_at": now_datetime(),
					"user": frappe.session.user,
					"provider": provider.name,
					"account": account.name,
					"api": api_name,
					"model": model_name,
					"result": outcome,
					"currency": "USD",
				}
			).db_insert()
			frappe.db.set_value(
				"PLT AI Usage Log",
				name,
				{
					"cost_known": known,
					"cost": amount if known else 0,
					"reservation_known": int(not known),
					"reserved_cost": amount if not known else 0,
				},
			)
		locked = gateway.lock_row(
			"PLT AI Account",
			account.name,
			("name", "has_monthly_budget", "monthly_budget", "currency"),
		)
		with patch.object(ledger, "USAGE_PAGE_SIZE", 1):
			self.assertEqual(ledger.remaining(locked), Decimal("0.000000002"))
