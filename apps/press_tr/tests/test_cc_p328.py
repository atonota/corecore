# SPDX-License-Identifier: AGPL-3.0
"""CC-P328: a billing operator closes a short-paid invoice with a withholding tax certificate.

Exercises ``press_tr.api.ops.settle_withholding`` from the endpoint. The bank transfer is first
recorded with ``press_tr.api.ops.record_bank_transfer`` (CC-P202), so the test follows the real
operator path. The in-memory site of CC-P202 gives operator registration, identity links and role
permissions. This file adds invoices, uploaded files and the certificate record. No bank and no
real site is reached. Only synthetic sample data is used.
"""

import ast
import importlib
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from test_cc_p202 import (  # noqa: E402
	APP_ROOT,
	BALANCE_TRANSACTION_DOCTYPE,
	BILLING_OPERATOR,
	CUSTOMER_USER,
	PACKAGE_ROOT,
	SAMPLE_BANK_PRIMARY,
	SERVICE_ACCOUNT,
	SUPPORT_OPERATOR,
	FakeDuplicateEntryError,
	FakePermissionError,
	FakePressBillingSite,
	FakeValidationError,
)

INVOICE_DOCTYPE = "Invoice"
FILE_DOCTYPE = "File"
CERTIFICATE_DOCTYPE = "PTR Withholding Certificate"
TODAY = "2026-12-26"
CERTIFICATE_FILE = "/private/files/sample-withholding-0001.pdf"
SECOND_FILE = "/private/files/sample-withholding-0002.pdf"


class FakeWithholdingSite(FakePressBillingSite):
	"""The CC-P202 site with invoices, uploaded files and withholding certificates."""

	def __init__(self):
		super().__init__()
		self.records[INVOICE_DOCTYPE] = {
			"INV-0012": {
				"team": "team-alpha",
				"status": "Unpaid",
				"docstatus": 0,
				"currency": "TRY",
				"amount_due_with_tax": 1000.0,
				"amount_paid": 0,
			},
			"INV-00120": {
				"team": "team-alpha",
				"status": "Unpaid",
				"docstatus": 0,
				"currency": "TRY",
				"amount_due_with_tax": 300.0,
				"amount_paid": 0,
			},
			"INV-0013": {
				"team": "team-alpha",
				"status": "Paid",
				"docstatus": 1,
				"currency": "TRY",
				"amount_due_with_tax": 1000.0,
				"amount_paid": 1000.0,
			},
			"INV-0099": {
				"team": "team-beta",
				"status": "Unpaid",
				"docstatus": 0,
				"currency": "TRY",
				"amount_due_with_tax": 1000.0,
				"amount_paid": 0,
			},
		}
		self.records[FILE_DOCTYPE] = {
			"file-0001": {
				"file_url": CERTIFICATE_FILE,
				"is_private": 1,
				"owner": BILLING_OPERATOR,
				"attached_to_doctype": None,
				"attached_to_name": None,
			},
			"file-0002": {
				"file_url": SECOND_FILE,
				"is_private": 1,
				"owner": BILLING_OPERATOR,
				"attached_to_doctype": None,
				"attached_to_name": None,
			},
			"file-public": {
				"file_url": "/files/sample-public.pdf",
				"is_private": 0,
				"owner": BILLING_OPERATOR,
				"attached_to_doctype": None,
				"attached_to_name": None,
			},
		}
		self.records[CERTIFICATE_DOCTYPE] = {}
		self.doctype_permissions[INVOICE_DOCTYPE] = {"Press Ops Billing": {"read", "write"}}
		self.doctype_permissions[CERTIFICATE_DOCTYPE] = {"Press Ops Billing": {"read", "create", "write"}}

	def insert_document(self, document) -> None:
		payload = document.snapshot()
		if payload["doctype"] == CERTIFICATE_DOCTYPE:
			# The real DocType declares bank_transfer and invoice unique, and team with number unique.
			for existing in self.records[CERTIFICATE_DOCTYPE].values():
				if (
					existing["bank_transfer"] == payload["bank_transfer"]
					or existing["invoice"] == payload["invoice"]
					or (existing["team"], existing["certificate_number"])
					== (payload["team"], payload["certificate_number"])
				):
					raise FakeDuplicateEntryError(payload["certificate_number"])
			if not payload.get("name"):
				self.counter += 1
				document.name = f"ptr-wh-{self.counter:04d}"
		super().insert_document(document)

	def get_all(self, doctype, filters=None, fields=None, pluck=None, limit=None, **_kwargs):
		rows = [
			{"name": row_name, **row}
			for row_name, row in self.records.get(doctype, {}).items()
			if self._matches(row_name, row, filters)
		]
		if limit:
			rows = rows[:limit]
		if pluck:
			return [row[pluck] for row in rows]
		if fields:
			return [{field: row.get(field) for field in fields} for row in rows]
		return rows

	def build_frappe_module(self) -> ModuleType:
		framework = super().build_frappe_module()
		framework.get_all = self.get_all
		framework.utils = SimpleNamespace(today=lambda: TODAY)
		return framework


class WithholdingSettlementTests(unittest.TestCase):
	def load_modules(self, site: FakeWithholdingSite):
		framework = site.build_frappe_module()
		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(PACKAGE_ROOT / "api")]
		module_overrides = {
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"press_tr.api": api_package,
			# press_tr.api.ops also loads the iyzico refund client. These tests never call it.
			"requests": ModuleType("requests"),
		}
		cleared = (
			"press_tr",
			"press_tr.press_billing",
			"press_tr.press_identity",
			"press_tr.press_identity.operators",
			"press_tr.press_billing.ops",
			"press_tr.press_billing.refunds",
			"press_tr.press_billing.withholding",
			"press_tr.iyzico",
			"press_tr.api.ops",
		)
		for patcher in (
			patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
			patch.dict(sys.modules, module_overrides),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for name in cleared:
			sys.modules.pop(name, None)
			self.addCleanup(sys.modules.pop, name, None)
		return importlib.import_module("press_tr.api.ops")

	def record_transfer(self, ops_endpoint, amount="800.00", reference="TRF-WH-0001", team="team-alpha"):
		return ops_endpoint.record_bank_transfer(
			team=team,
			amount=amount,
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference=reference,
			reason="Sample wire receipt",
		)

	def settle(self, ops_endpoint, transfer, **overrides):
		arguments = {
			"bank_transfer": transfer["name"],
			"bank_description": "FATURA INV-0012 ODEME",
			"certificate_number": "STP-2026-0001",
			"certificate_amount": "200.00",
			"certificate_file": CERTIFICATE_FILE,
			"reason": "Customer sent the withholding certificate",
		}
		arguments.update(overrides)
		return ops_endpoint.settle_withholding(**arguments)

	def test_cc_p328_a_transfer_and_certificate_mark_the_invoice_paid(self):
		"""CC-P328-A: invoice 1000 TRY, transfer 800 TRY, certificate 200 TRY. The invoice is paid."""
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)
		self.assertEqual(site.team_balance("team-alpha"), Decimal("800.00"))

		reply = self.settle(ops_endpoint, transfer, invoice="INV-0012")

		invoice = site.records[INVOICE_DOCTYPE]["INV-0012"]
		self.assertEqual(invoice["status"], "Paid")
		self.assertEqual(Decimal(str(invoice["amount_paid"])), Decimal("1000.00"))
		self.assertEqual(invoice["payment_date"], TODAY)
		self.assertEqual(reply["invoice"], "INV-0012")
		self.assertEqual(reply["status"], "Paid")
		self.assertEqual(reply["paid_amount"], "800.00")
		self.assertEqual(reply["certificate_amount"], "200.00")
		self.assertEqual(reply["invoice_amount"], "1000.00")
		self.assertEqual(reply["currency"], "TRY")

		certificate = site.records[CERTIFICATE_DOCTYPE][reply["name"]]
		self.assertEqual(certificate["certificate_number"], "STP-2026-0001")
		self.assertEqual(Decimal(str(certificate["certificate_amount"])), Decimal("200.00"))
		self.assertEqual(certificate["certificate_file"], CERTIFICATE_FILE)
		self.assertEqual(certificate["bank_transfer"], transfer["name"])
		self.assertEqual(certificate["invoice"], "INV-0012")
		self.assertEqual(certificate["team"], "team-alpha")
		self.assertEqual(Decimal(str(certificate["paid_amount"])), Decimal("800.00"))
		self.assertEqual(certificate["bank_description"], "FATURA INV-0012 ODEME")

		uploaded = site.records[FILE_DOCTYPE]["file-0001"]
		self.assertEqual(uploaded["attached_to_doctype"], CERTIFICATE_DOCTYPE)
		self.assertEqual(uploaded["attached_to_name"], reply["name"])

		# The 800 TRY credit of the transfer now pays the invoice, so it cannot pay another one.
		self.assertEqual(site.team_balance("team-alpha"), Decimal("0.00"))
		applied = site.records[BALANCE_TRANSACTION_DOCTYPE][reply["balance_transaction"]]
		self.assertEqual(Decimal(str(applied["amount"])), Decimal("-800.00"))
		self.assertEqual(applied["docstatus"], 1)

		comments = site.comments_for(INVOICE_DOCTYPE, "INV-0012")
		self.assertEqual(len(comments), 1)
		self.assertIn(BILLING_OPERATOR, comments[0]["content"])
		self.assertIn("STP-2026-0001", comments[0]["content"])

		# The same request again returns the first answer and changes nothing.
		site.response_headers.clear()
		again = self.settle(ops_endpoint, transfer, invoice="INV-0012")
		self.assertEqual(again, reply)
		self.assertEqual(site.response_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("0.00"))
		self.assertEqual(len(site.records[CERTIFICATE_DOCTYPE]), 1)

	def test_cc_p328_b_total_that_misses_the_invoice_is_refused_with_the_difference(self):
		"""CC-P328-B: transfer and certificate do not reach the invoice. The request is refused."""
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)

		with self.assertRaises(FakeValidationError) as raised:
			self.settle(ops_endpoint, transfer, certificate_amount="150.00")
		self.assertEqual(type(raised.exception).__name__, "WithholdingTotalMismatchError")
		self.assertIn("50.00", str(raised.exception))
		self.assertIn("TRY", str(raised.exception))

		with self.assertRaises(FakeValidationError) as raised:
			self.settle(ops_endpoint, transfer, certificate_amount="250.00")
		self.assertEqual(type(raised.exception).__name__, "WithholdingTotalMismatchError")
		self.assertIn("-50.00", str(raised.exception))

		self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-0012"]["status"], "Unpaid")
		self.assertEqual(site.records[CERTIFICATE_DOCTYPE], {})
		self.assertEqual(site.team_balance("team-alpha"), Decimal("800.00"))
		self.assertIsNone(site.records[FILE_DOCTYPE]["file-0001"]["attached_to_name"])

	def test_cc_p328_c_bank_description_matches_invoice_number(self):
		"""CC-P328-C: the description "FATURA INV-0012 ODEME" finds the invoice INV-0012."""
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)

		# No invoice is given. INV-00120 of the same team must not match.
		reply = self.settle(ops_endpoint, transfer)
		self.assertEqual(reply["invoice"], "INV-0012")
		self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-0012"]["status"], "Paid")
		self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-00120"]["status"], "Unpaid")

	def test_cc_p328_description_folding_ignores_letters_spaces_and_broken_encoding(self):
		site = FakeWithholdingSite()
		self.load_modules(site)
		withholding = importlib.import_module("press_tr.press_billing.withholding")
		matches = withholding.description_matches_invoice
		for description in (
			"FATURA INV-0012 ODEME",
			"fatura inv 0012 ödeme",
			"FATURA İNV-0012 ÖDEME ŞİRKET",
			"FATURA I N V - 0 0 1 2",
			"Ã–DEME INV-0012 ÅžIRKET",
			"FATURA:INV0012/ODEME",
		):
			with self.subTest(description=description):
				self.assertTrue(matches(description, "INV-0012"))
		for description in ("FATURA INV-00120 ODEME", "FATURA INV-1012", "ODEME", "", None):
			with self.subTest(description=description):
				self.assertFalse(matches(description, "INV-0012"))
		self.assertTrue(matches("ŞUBAT FATURASI", "SUBAT"))

	def test_cc_p328_description_must_match_one_open_invoice_of_the_team(self):
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)

		cases = (
			({"bank_description": "HAVALE ODEME"}, "InvoiceReferenceNotFoundError"),
			({"invoice": "INV-0012", "bank_description": "FATURA INV-00120"}, "InvoiceReferenceNotFoundError"),
			({"invoice": "INV-0013", "bank_description": "FATURA INV-0013"}, "InvoiceNotOpenError"),
			({"invoice": "INV-0099", "bank_description": "FATURA INV-0099"}, "InvoiceNotOpenError"),
			({"bank_description": "FATURA INV-0099"}, "InvoiceReferenceNotFoundError"),
		)
		for overrides, error_name in cases:
			with self.subTest(overrides=overrides):
				with self.assertRaises(FakeValidationError) as raised:
					self.settle(ops_endpoint, transfer, **overrides)
				self.assertEqual(type(raised.exception).__name__, error_name)
		self.assertEqual(site.records[CERTIFICATE_DOCTYPE], {})
		self.assertEqual(site.team_balance("team-alpha"), Decimal("800.00"))

	def test_cc_p328_certificate_fields_and_file_are_validated(self):
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)

		for overrides in (
			{"certificate_number": "   "},
			{"certificate_amount": "0"},
			{"certificate_amount": "12.345"},
			{"certificate_file": None},
			{"certificate_file": "/private/files/missing.pdf"},
			{"certificate_file": "/files/sample-public.pdf"},
			{"reason": " "},
			{"bank_transfer": "ptr-bt-9999"},
		):
			with self.subTest(overrides=overrides):
				with self.assertRaises(Exception) as raised:
					self.settle(ops_endpoint, transfer, **overrides)
				self.assertNotIsInstance(raised.exception, AssertionError)
		self.assertEqual(site.records[CERTIFICATE_DOCTYPE], {})
		self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-0012"]["status"], "Unpaid")

	def test_cc_p328_one_transfer_settles_one_invoice(self):
		site = FakeWithholdingSite()
		ops_endpoint = self.load_modules(site)
		transfer = self.record_transfer(ops_endpoint)
		self.settle(ops_endpoint, transfer)

		with self.assertRaises(FakeValidationError) as raised:
			self.settle(
				ops_endpoint,
				transfer,
				bank_description="FATURA INV-00120",
				certificate_number="STP-2026-0002",
				certificate_file=SECOND_FILE,
			)
		self.assertEqual(type(raised.exception).__name__, "WithholdingConflictError")
		self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-00120"]["status"], "Unpaid")

	def test_cc_p328_only_a_billing_operator_may_settle(self):
		for caller in (SUPPORT_OPERATOR, CUSTOMER_USER, SERVICE_ACCOUNT, "Administrator", "Guest"):
			with self.subTest(caller=caller):
				site = FakeWithholdingSite()
				ops_endpoint = self.load_modules(site)
				transfer = self.record_transfer(ops_endpoint)
				site.user = caller
				ops_endpoint = self.load_modules(site)
				with self.assertRaises(FakePermissionError):
					self.settle(ops_endpoint, transfer)
				self.assertEqual(site.records[INVOICE_DOCTYPE]["INV-0012"]["status"], "Unpaid")
				self.assertEqual(site.records[CERTIFICATE_DOCTYPE], {})

	def test_cc_p328_hand_started_command_calls_the_endpoint(self):
		source = (PACKAGE_ROOT / "commands.py").read_text(encoding="utf-8")
		tree = ast.parse(source)
		command_names = [
			decorator.args[0].value
			for node in ast.walk(tree)
			if isinstance(node, ast.FunctionDef)
			for decorator in node.decorator_list
			if isinstance(decorator, ast.Call)
			and getattr(decorator.func, "attr", None) == "command"
			and decorator.args
		]
		self.assertIn("settle-withholding", command_names)
		self.assertIn("settle_withholding(", source)
		self.assertIn("set_user(", source)
		exported = next(
			node
			for node in tree.body
			if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "commands" for t in node.targets)
		)
		self.assertIn("settle_withholding", ast.unparse(exported.value))
		hooks_text = (PACKAGE_ROOT / "hooks.py").read_text(encoding="utf-8")
		self.assertNotIn("settle_withholding", hooks_text.split("scheduler_events", 1)[1].split("\n", 1)[0])

	def test_cc_p328_certificate_doctype_declares_unique_keys_and_closed_ai_writes(self):
		doctype_path = (
			PACKAGE_ROOT / "press_billing/doctype/ptr_withholding_certificate/ptr_withholding_certificate.json"
		)
		definition = json.loads(doctype_path.read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in definition["fields"]}
		for required in ("certificate_number", "certificate_amount", "certificate_file", "bank_transfer", "invoice"):
			self.assertEqual(fields[required].get("reqd"), 1, required)
		self.assertEqual(fields["bank_transfer"].get("unique"), 1)
		self.assertEqual(fields["invoice"].get("unique"), 1)
		self.assertEqual(fields["certificate_file"]["fieldtype"], "Attach")
		self.assertTrue(all(field.get("description") for field in definition["fields"]))
		controller = (doctype_path.parent / "ptr_withholding_certificate.py").read_text(encoding="utf-8")
		self.assertIn('["team", "certificate_number"]', controller)
		hooks_text = (PACKAGE_ROOT / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"PTR Withholding Certificate"', hooks_text)


if __name__ == "__main__":
	unittest.main()
