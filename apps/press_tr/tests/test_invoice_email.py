"""An issued invoice sends the `ptr_invoice` e-mail once (G-17).

A small stand-in replaces `frappe`, so the test runs without a site. Values are synthetic.
"""
# ruff: noqa: RUF001  # Expected Turkish text contains the dotless i on purpose.

import csv
import importlib
import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

MODULE = "press_tr.outbound_email.invoice"


class Invoice(types.SimpleNamespace):
	def get(self, field, default=None):
		return getattr(self, field, default)

	def get_doc_before_save(self):
		return self.before

	def get_formatted(self, field):
		return f"{getattr(self, field):.2f} {self.currency}"


def invoice(status, before_status=None, **values):
	before = None if before_status is None else Invoice(status=before_status)
	fields = {
		"name": "INV-TEST",
		"status": status,
		"before": before,
		"total": 25.0,
		"currency": "USD",
		"try_total": None,
		"billing_email": "billing@customer.example.test",
		"customer_email": "owner@customer.example.test",
	}
	return Invoice(**{**fields, **values})


class InvoiceEmailTest(unittest.TestCase):
	def load(self, host="https://panel.example.test"):
		with (APP_ROOT / "press_tr/translations/tr.csv").open(newline="") as source:
			translations = {(row[0], row[2]): row[1] for row in csv.reader(source)}
		frappe = types.ModuleType("frappe")
		frappe._ = lambda message, context=None: translations[(message, context)]
		frappe.sendmail = Mock()
		frappe.log_error = Mock()
		frappe.utils = types.SimpleNamespace(
			get_url=lambda path: host + path,
			fmt_money=lambda amount, currency: f"{float(amount):.2f} {currency}",
		)
		self.enterContext(patch.dict(sys.modules, {"frappe": frappe}))
		sys.modules.pop(MODULE, None)
		self.addCleanup(sys.modules.pop, MODULE, None)
		return frappe, importlib.import_module(MODULE)

	def test_issued_invoice_sends_the_invoice_template(self):
		frappe, module = self.load()
		module.send_invoice_email(invoice("Unpaid", "Draft"), "on_update")
		frappe.sendmail.assert_called_once_with(
			recipients=["billing@customer.example.test"],
			subject="Faturanız hazır",
			template="ptr_invoice",
			args={
				"invoice_name": "INV-TEST",
				"amount": "25.00 USD",
				"billing_link": "https://panel.example.test/dashboard/billing",
			},
			reference_doctype="Invoice",
			reference_name="INV-TEST",
		)
		frappe.log_error.assert_not_called()

	def test_invoice_created_as_paid_sends_too(self):
		frappe, module = self.load()
		module.send_invoice_email(invoice("Paid"))
		self.assertEqual(frappe.sendmail.call_args.kwargs["template"], "ptr_invoice")

	def test_lira_total_is_shown_when_the_invoice_has_one(self):
		frappe, module = self.load()
		module.send_invoice_email(invoice("Paid", "Draft", try_total="1062.50"))
		self.assertEqual(frappe.sendmail.call_args.kwargs["args"]["amount"], "1062.50 TRY")

	def test_amount_of_a_turkish_invoice_includes_vat(self):
		frappe, module = self.load()
		frappe.utils.flt = lambda amount: float(amount or 0)
		tax = {"vat_base": 1000.0, "vat_amount": 200.0}
		for values, expected in (
			({"currency": "TRY", **tax}, "1200.00 TRY"),
			({**tax, "vat_base_try": "40000.00", "vat_amount_try": "8000.00"}, "48000.00 TRY"),
		):
			with self.subTest(expected=expected):
				module.send_invoice_email(invoice("Unpaid", "Draft", **values))
				self.assertEqual(frappe.sendmail.call_args.kwargs["args"]["amount"], expected)

	def test_owner_gets_the_email_when_there_is_no_billing_address(self):
		frappe, module = self.load()
		module.send_invoice_email(invoice("Unpaid", "Draft", billing_email=None))
		self.assertEqual(frappe.sendmail.call_args.kwargs["recipients"], ["owner@customer.example.test"])

	def test_draft_empty_and_already_issued_invoices_send_nothing(self):
		frappe, module = self.load()
		cases = [
			("Draft", None),
			("Draft", "Draft"),
			("Empty", "Draft"),
			("Invoice Created", "Draft"),
			("Paid", "Unpaid"),
			("Unpaid", "Paid"),
			("Paid", "Paid"),
			("Refunded", "Paid"),
		]
		for status, before in cases:
			with self.subTest(status=status, before=before):
				module.send_invoice_email(invoice(status, before))
				frappe.sendmail.assert_not_called()
		module.send_invoice_email(invoice("Unpaid", "Draft", billing_email=None, customer_email=None))
		frappe.sendmail.assert_not_called()

	def test_unencrypted_billing_link_stops_the_email_but_not_the_invoice(self):
		frappe, module = self.load(host="http://panel.example.test")
		module.send_invoice_email(invoice("Unpaid", "Draft"))
		frappe.sendmail.assert_not_called()
		frappe.log_error.assert_called_once()
		self.assertEqual(frappe.log_error.call_args.kwargs["message"], "INV-TEST")

	def test_failed_queueing_does_not_stop_the_invoice(self):
		frappe, module = self.load()
		frappe.sendmail.side_effect = RuntimeError("no outgoing account")
		module.send_invoice_email(invoice("Unpaid", "Draft"))
		frappe.log_error.assert_called_once()

	def test_invoice_event_is_registered(self):
		hooks = runpy.run_path(str(APP_ROOT / "press_tr/hooks.py"))
		self.assertEqual(
			hooks["doc_events"]["Invoice"]["on_update"], "press_tr.outbound_email.invoice.send_invoice_email"
		)
		self.assertEqual(
			hooks["doc_events"]["Invoice"]["validate"][0], "press_tr.exchange_rates.set_invoice_rate"
		)


if __name__ == "__main__":
	unittest.main()
