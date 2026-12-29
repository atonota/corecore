# SPDX-License-Identifier: AGPL-3.0
"""CC-P349 (SA-21, K-13): record customer credits as received advances and transfer usage to revenue.

Exercises the product endpoints and Press Balance Transaction hooks against an in-memory Press site:

- CC-P349-A: customer receives 1000.00 TRY credit -> advance receipt class and export row written.
- CC-P349-B: credit is applied to an invoice -> revenue transfer class and export row written.
- CC-P349-C: credit is refunded -> credit refund class and export row written, deducted from advance.

Accounting class names are read from ``Press Settings`` so the certified public accountant can
configure account codes. No external accounting software connection is opened. Only synthetic sample
identifiers are used.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p349.py' -v
"""

import ast
import copy
import csv
import importlib
import io
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from test_cc_p202 import (
	ADMIN_OPERATOR,
	APP_ROOT,
	BALANCE_TRANSACTION_DOCTYPE,
	BILLING_OPERATOR,
	CUSTOMER_USER,
	PACKAGE_ROOT,
	SAMPLE_BANK_PRIMARY,
	SERVICE_ACCOUNT,
	SUPPORT_OPERATOR,
	FakeDocument,
	FakePermissionError,
	FakePressBillingSite,
	FakeValidationError,
)

PRESS_SETTINGS_DOCTYPE = "Press Settings"
INVOICE_DOCTYPE = "Invoice"
HOOKS_PATH = PACKAGE_ROOT / "hooks.py"


def parse_hooks_declarations() -> dict:
	tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
	declarations = {}
	for statement in tree.body:
		if isinstance(statement, ast.Assign) and isinstance(statement.targets[0], ast.Name):
			try:
				declarations[statement.targets[0].id] = ast.literal_eval(statement.value)
			except ValueError:
				continue
	return declarations


class FakeCreditAccountingSite(FakePressBillingSite):
	"""In-memory Press site that dispatches Balance Transaction hooks and FIFO credit consumption."""

	def __init__(self):
		super().__init__()
		self.singles: dict[str, dict[str, object]] = {PRESS_SETTINGS_DOCTYPE: {}}
		self.records[INVOICE_DOCTYPE] = {}
		self.doctype_permissions[INVOICE_DOCTYPE] = {"Press Ops Billing": {"read", "write", "create", "submit"}}
		self.creation_step = 0
		self.doc_event_callbacks: dict[tuple[str, str], list] = {}

	def register_hook_callbacks(self, declarations: dict) -> None:
		doc_events = declarations.get("doc_events", {})
		for doctype_name, event_mapping in doc_events.items():
			if doctype_name not in (BALANCE_TRANSACTION_DOCTYPE, PRESS_SETTINGS_DOCTYPE):
				continue
			for event_name, raw_targets in event_mapping.items():
				target_paths = raw_targets if isinstance(raw_targets, list) else [raw_targets]
				callbacks = []
				for dotted_path in target_paths:
					module_path, attr_name = dotted_path.rsplit(".", 1)
					if module_path == "press_tr.lifecycle_periods":
						continue
					loaded_module = importlib.import_module(module_path)
					callbacks.append(getattr(loaded_module, attr_name))
				if callbacks:
					self.doc_event_callbacks[(doctype_name, event_name)] = callbacks

	def run_doc_event(self, document: FakeDocument, event_name: str) -> None:
		for callback in self.doc_event_callbacks.get((document.doctype, event_name), ()):
			callback(document, event_name)

	def get_single_value(self, doctype: str, fieldname: str):
		return self.singles.get(doctype, {}).get(fieldname)

	def get_singles_dict(self, doctype: str) -> dict:
		return dict(self.singles.get(doctype, {}))

	def set_single_values(self, doctype: str, fields: dict) -> None:
		target = self.singles.setdefault(doctype, {})
		target.update(fields)

	def insert_document(self, document: FakeDocument) -> None:
		self.run_doc_event(document, "validate")
		super().insert_document(document)
		self.creation_step += 1
		stored = self.records[document.doctype][document.name]
		stored.setdefault("creation", f"2026-12-26 10:{self.creation_step:02d}:00")
		document.creation = stored["creation"]

	def submit_document(self, document: FakeDocument) -> None:
		if document.doctype != BALANCE_TRANSACTION_DOCTYPE:
			raise AssertionError(f"Unexpected submit on {document.doctype}")
		self.run_doc_event(document, "before_submit")
		stored = self.records[BALANCE_TRANSACTION_DOCTYPE][document.name]
		stored["ptr_accounting_kind"] = getattr(document, "ptr_accounting_kind", "")
		stored["ptr_accounting_class"] = getattr(document, "ptr_accounting_class", "")

		if getattr(document, "type", "Adjustment") == "Partnership Fee":
			document.docstatus = 1
			stored["docstatus"] = 1
			return

		submitted_rows = [
			row
			for row in self.records[BALANCE_TRANSACTION_DOCTYPE].values()
			if row["team"] == document.team
			and row.get("docstatus") == 1
			and row.get("type") != "Partnership Fee"
		]
		previous_balance = (
			sum((Decimal(str(row["amount"])) for row in submitted_rows), Decimal("0.00"))
			if submitted_rows
			else Decimal("0.00")
		)
		delta = Decimal(str(document.amount)).quantize(Decimal("0.01"))
		ending_balance = (previous_balance + delta).quantize(Decimal("0.01"))

		if getattr(document, "type", "Adjustment") == "Adjustment":
			if delta < Decimal("0.00"):
				# Mirror Press BalanceTransaction.before_submit -> consume_unallocated_amount (FIFO).
				needed = abs(delta)
				positive_rows = [
					row
					for row in self.records[BALANCE_TRANSACTION_DOCTYPE].values()
					if row["team"] == document.team
					and row.get("docstatus") == 1
					and row.get("type") == "Adjustment"
					and Decimal(str(row.get("unallocated_amount", "0.00"))) > Decimal("0.00")
				]
				available = sum(
					(Decimal(str(row["unallocated_amount"])) for row in positive_rows),
					Decimal("0.00"),
				)
				if available < needed:
					self.throw("Insufficient unallocated credit balance.", FakeValidationError)
				remaining_to_consume = needed
				for positive_row in positive_rows:
					if remaining_to_consume <= Decimal("0.00"):
						break
					row_unallocated = Decimal(str(positive_row["unallocated_amount"]))
					taken = min(remaining_to_consume, row_unallocated)
					positive_row["unallocated_amount"] = (row_unallocated - taken).quantize(Decimal("0.01"))
					remaining_to_consume -= taken
				unallocated = Decimal("0.00")
			else:
				unallocated = delta
		else:
			unallocated = Decimal("0.00")

		document.docstatus = 1
		document.ending_balance = float(ending_balance)
		document.unallocated_amount = float(unallocated)
		stored["docstatus"] = 1
		stored["ending_balance"] = ending_balance
		stored["unallocated_amount"] = unallocated

	def apply_credit_to_invoice(self, *, team_name: str, invoice_name: str, invoice_total: Decimal) -> str:
		"""Mirror Press Invoice.apply_credit_balance (press/press/doctype/invoice/invoice.py:1083)."""
		positive_rows = [
			row
			for row in self.records[BALANCE_TRANSACTION_DOCTYPE].values()
			if row["team"] == team_name
			and row.get("docstatus") == 1
			and row.get("type") == "Adjustment"
			and Decimal(str(row.get("unallocated_amount", "0.00"))) > Decimal("0.00")
		]
		remaining_due = invoice_total.quantize(Decimal("0.01"))
		total_allocated = Decimal("0.00")
		allocations = []
		team_currency = self.records["Team"][team_name]["currency"]
		for positive_row in positive_rows:
			if remaining_due <= Decimal("0.00"):
				break
			row_unallocated = Decimal(str(positive_row["unallocated_amount"]))
			allocated = min(remaining_due, row_unallocated)
			positive_row["unallocated_amount"] = (row_unallocated - allocated).quantize(Decimal("0.01"))
			remaining_due -= allocated
			total_allocated += allocated
			allocations.append(
				{
					"transaction": positive_row["name"],
					"amount": float(allocated),
					"currency": team_currency,
					"source": positive_row.get("source") or "",
				}
			)

		if total_allocated <= Decimal("0.00"):
			raise AssertionError("Expected positive unallocated credit to apply to invoice")

		applied_transaction = FakeDocument(
			self,
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": team_name,
				"type": "Applied To Invoice",
				"currency": team_currency,
				"amount": float(-total_allocated),
				"invoice": invoice_name,
				"description": f"Applied credit to invoice {invoice_name}",
				"docstatus": 0,
			},
		)
		applied_transaction.insert(ignore_permissions=True)
		applied_transaction.submit()

		self.records[INVOICE_DOCTYPE][invoice_name] = {
			"name": invoice_name,
			"team": team_name,
			"currency": team_currency,
			"total": float(invoice_total),
			"applied_credits": float(total_allocated),
			"amount_due": float(remaining_due),
			"status": "Paid" if remaining_due == Decimal("0.00") else "Unpaid",
			"credit_allocations": allocations,
		}
		return applied_transaction.name

	def matches_filter(self, row_name: str, row: dict, filters) -> bool:
		if not filters:
			return True
		if isinstance(filters, str):
			return row_name == filters
		for field_name, expected in filters.items():
			actual = row_name if field_name == "name" else row.get(field_name)
			if isinstance(expected, (list, tuple)) and len(expected) == 2:
				operator, operand = expected
				if operator == "is" and operand == "set":
					if actual in (None, ""):
						return False
				elif operator == ">":
					if Decimal(str(actual or 0)) <= Decimal(str(operand)):
						return False
				elif operator == ">=":
					if str(actual or "") < str(operand):
						return False
				elif operator == "<=":
					if str(actual or "") > str(operand):
						return False
				elif operator == "<":
					if str(actual or "") >= str(operand):
						return False
				elif operator == "!=":
					if actual == operand:
						return False
				elif operator == "between":
					lower_bound, upper_bound = operand
					if not (str(lower_bound) <= str(actual or "") <= str(upper_bound)):
						return False
				else:
					raise AssertionError(f"Unsupported filter operator: {operator}")
			elif actual != expected:
				return False
		return True

	def get_all(
		self,
		doctype: str,
		filters=None,
		fields=None,
		order_by: str | None = None,
		limit: int | None = None,
		limit_page_length: int | None = None,
		pluck: str | None = None,
	):
		matched = []
		for row_name, row in self.records.get(doctype, {}).items():
			merged = {"name": row_name, **copy.deepcopy(row)}
			if self.matches_filter(row_name, merged, filters):
				matched.append(merged)
		if order_by:
			first_clause = order_by.split(",")[0].strip()
			sort_field, _separator, direction = first_clause.partition(" ")
			matched.sort(
				key=lambda entry: (str(entry.get(sort_field) or ""), entry["name"]),
				reverse=direction.strip().lower() == "desc",
			)
		effective_limit = limit if limit is not None else limit_page_length
		if effective_limit is not None:
			matched = matched[:effective_limit]
		if pluck:
			return [entry.get(pluck) for entry in matched]
		if fields:
			return [{field_key: entry.get(field_key) for field_key in fields} for entry in matched]
		return matched

	def build_frappe_module(self) -> ModuleType:
		framework = super().build_frappe_module()
		framework.get_all = self.get_all
		framework.db.get_all = self.get_all
		framework.db.get_single_value = self.get_single_value
		framework.db.get_singles_dict = self.get_singles_dict
		custom_field_module = ModuleType("frappe.custom.doctype.custom_field.custom_field")
		custom_field_module.create_custom_fields = Mock()
		custom_doctype_pkg = ModuleType("frappe.custom.doctype.custom_field")
		custom_doctype_pkg.custom_field = custom_field_module
		doctype_pkg = ModuleType("frappe.custom.doctype")
		doctype_pkg.custom_field = custom_doctype_pkg
		custom_pkg = ModuleType("frappe.custom")
		custom_pkg.doctype = doctype_pkg
		framework.custom = custom_pkg
		return framework


class CreditAccountingTests(unittest.TestCase):
	def load_modules(self, site: FakeCreditAccountingSite):
		framework = site.build_frappe_module()
		api_package = ModuleType("press_tr.api")
		api_package.__path__ = [str(PACKAGE_ROOT / "api")]
		module_overrides = {
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"frappe.custom": framework.custom,
			"frappe.custom.doctype": framework.custom.doctype,
			"frappe.custom.doctype.custom_field": framework.custom.doctype.custom_field,
			"frappe.custom.doctype.custom_field.custom_field": (
				framework.custom.doctype.custom_field.custom_field
			),
			"press_tr.api": api_package,
			"requests": ModuleType("requests"),
		}
		cleared = (
			"press_tr.press_identity.operators",
			"press_tr.press_billing.credit_accounting",
			"press_tr.press_billing.ops",
			"press_tr.press_billing.refunds",
			"press_tr.iyzico",
			"press_tr.api.ops",
		)
		for patcher in (
			patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
			patch.dict(sys.modules, module_overrides),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		for module_name in cleared:
			sys.modules.pop(module_name, None)
			self.addCleanup(sys.modules.pop, module_name, None)

		credit_accounting = importlib.import_module("press_tr.press_billing.credit_accounting")
		ops_endpoint = importlib.import_module("press_tr.api.ops")
		site.register_hook_callbacks(parse_hooks_declarations())
		return framework, credit_accounting, ops_endpoint

	@staticmethod
	def parse_csv_rows(csv_text: str, delimiter: str = ",") -> list[dict[str, str]]:
		reader = csv.DictReader(io.StringIO(csv_text), delimiter=delimiter)
		return list(reader)

	def test_cc_p349_a_customer_1000_try_credit_writes_advance_receipt_row(self):
		"""CC-P349-A: customer receives 1000 TL credit -> advance receipt class and export row written."""
		site = FakeCreditAccountingSite()
		_framework, _accounting, ops_endpoint = self.load_modules(site)

		transfer_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="1000.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="ADV-2026-1000",
			reason="Customer 1000 TRY credit wire receipt",
		)

		stored_bt = site.records[BALANCE_TRANSACTION_DOCTYPE][transfer_reply["balance_transaction"]]
		self.assertEqual(stored_bt["ptr_accounting_kind"], "advance_receipt")
		self.assertEqual(stored_bt["ptr_accounting_class"], "Advance Receipt")

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual(len(exported["rows"]), 1)
		advance_row = exported["rows"][0]
		self.assertEqual(advance_row["transaction"], transfer_reply["balance_transaction"])
		self.assertEqual(advance_row["team"], "team-alpha")
		self.assertEqual(advance_row["movement_kind"], "advance_receipt")
		self.assertEqual(advance_row["accounting_class"], "Advance Receipt")
		self.assertEqual(advance_row["amount"], "1000.00")
		self.assertEqual(advance_row["signed_amount"], "1000.00")
		self.assertEqual(advance_row["currency"], "TRY")
		self.assertEqual(advance_row["invoice"], "")

		csv_rows = self.parse_csv_rows(exported["csv"])
		self.assertEqual(len(csv_rows), 1)
		self.assertEqual(csv_rows[0]["movement_kind"], "advance_receipt")
		self.assertEqual(csv_rows[0]["accounting_class"], "Advance Receipt")
		self.assertEqual(csv_rows[0]["amount"], "1000.00")
		self.assertEqual(csv_rows[0]["signed_amount"], "1000.00")

	def test_cc_p349_b_credit_applied_to_invoice_writes_revenue_transfer_row(self):
		"""CC-P349-B: credit is applied to an invoice -> revenue transfer class and export row written."""
		site = FakeCreditAccountingSite()
		_framework, _accounting, ops_endpoint = self.load_modules(site)

		ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="1000.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="ADV-2026-1001",
			reason="Customer 1000 TRY advance deposit",
		)
		applied_bt_name = site.apply_credit_to_invoice(
			team_name="team-alpha",
			invoice_name="INV-2026-0349",
			invoice_total=Decimal("400.00"),
		)

		stored_applied = site.records[BALANCE_TRANSACTION_DOCTYPE][applied_bt_name]
		self.assertEqual(stored_applied["ptr_accounting_kind"], "revenue_transfer")
		self.assertEqual(stored_applied["ptr_accounting_class"], "Revenue Transfer")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("600.00"))

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual(
			[row["movement_kind"] for row in exported["rows"]],
			["advance_receipt", "revenue_transfer"],
		)
		revenue_row = exported["rows"][1]
		self.assertEqual(revenue_row["transaction"], applied_bt_name)
		self.assertEqual(revenue_row["movement_kind"], "revenue_transfer")
		self.assertEqual(revenue_row["accounting_class"], "Revenue Transfer")
		self.assertEqual(revenue_row["amount"], "400.00")
		self.assertEqual(revenue_row["signed_amount"], "-400.00")
		self.assertEqual(revenue_row["currency"], "TRY")
		self.assertEqual(revenue_row["invoice"], "INV-2026-0349")

		csv_rows = self.parse_csv_rows(exported["csv"])
		self.assertEqual(len(csv_rows), 2)
		self.assertEqual(csv_rows[1]["movement_kind"], "revenue_transfer")
		self.assertEqual(csv_rows[1]["accounting_class"], "Revenue Transfer")
		self.assertEqual(csv_rows[1]["amount"], "400.00")
		self.assertEqual(csv_rows[1]["signed_amount"], "-400.00")
		self.assertEqual(csv_rows[1]["invoice"], "INV-2026-0349")

	def test_revenue_transfer_row_shows_the_vat_part_of_the_credit(self):
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)
		ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="1200.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="ADV-2026-1200",
			reason="Customer 1200 TRY advance deposit",
		)
		movement = site.apply_credit_to_invoice(
			team_name="team-alpha", invoice_name="INV-VAT", invoice_total=Decimal("1200.00")
		)
		# press_tr.invoice_tax writes this value when the credit pays the invoice.
		site.records[BALANCE_TRANSACTION_DOCTYPE][movement]["ptr_vat_amount"] = 200.0

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")

		self.assertEqual([row["vat_amount"] for row in exported["rows"]], ["0.00", "200.00"])
		self.assertEqual([row["vat_amount"] for row in self.parse_csv_rows(exported["csv"])], ["0.00", "200.00"])
		fields = [field["fieldname"] for field in credit_accounting.BALANCE_TRANSACTION_CUSTOM_FIELDS]
		self.assertIn("ptr_vat_amount", fields)

	def test_gift_credit_is_not_exported_as_an_advance(self):
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)
		kinds = {
			"Free Credits": "gift_credit",
			"Discount": "gift_credit",
			"Prepaid Credits": "advance_receipt",
			"Transferred Credits": "advance_receipt",
			"Referral Bonus": "advance_receipt",
		}
		for source in kinds:
			ops_endpoint.allocate_credit(team="team-alpha", amount="120.00", source=source, reason="Sample")

		stored = site.records[BALANCE_TRANSACTION_DOCTYPE].values()
		self.assertEqual({row["source"]: row["ptr_accounting_kind"] for row in stored}, kinds)
		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual({row["source"]: row["movement_kind"] for row in exported["rows"]}, kinds)
		self.assertEqual(exported["rows"][0]["accounting_class"], "Gift Credit")
		kind_field = next(
			field
			for field in credit_accounting.BALANCE_TRANSACTION_CUSTOM_FIELDS
			if field["fieldname"] == "ptr_accounting_kind"
		)
		self.assertIn("gift_credit", kind_field["options"].split("\n"))

	def test_gift_credit_class_is_read_from_press_settings(self):
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)
		settings = FakeDocument(site, {"doctype": PRESS_SETTINGS_DOCTYPE, "ptr_gift_credit_class": " Sample 1 "})
		site.run_doc_event(settings, "validate")
		self.assertEqual(settings.ptr_gift_credit_class, "Sample 1")
		site.set_single_values(PRESS_SETTINGS_DOCTYPE, {"ptr_gift_credit_class": "Sample 1"})
		ops_endpoint.allocate_credit(
			team="team-alpha", amount="120.00", source="Free Credits", reason="Sample"
		)
		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual(exported["rows"][0]["accounting_class"], "Sample 1")
		self.assertEqual(exported["classes"]["gift_credit"], "Sample 1")
		fields = [field["fieldname"] for field in credit_accounting.SETTINGS_CUSTOM_FIELDS]
		self.assertIn("ptr_gift_credit_class", fields)

	def test_an_earlier_gift_row_is_exported_as_a_gift_and_its_record_stays(self):
		site = FakeCreditAccountingSite()
		_framework, _accounting, ops_endpoint = self.load_modules(site)
		reply = ops_endpoint.allocate_credit(
			team="team-alpha", amount="120.00", source="Free Credits", reason="Sample"
		)
		record = site.records[BALANCE_TRANSACTION_DOCTYPE][reply["name"]]
		record.update(ptr_accounting_kind="advance_receipt", ptr_accounting_class="Advance Receipt")
		before = copy.deepcopy(record)

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")

		self.assertEqual(exported["rows"][0]["movement_kind"], "gift_credit")
		self.assertEqual(exported["rows"][0]["accounting_class"], "Gift Credit")
		self.assertEqual(record, before)

	def test_discount_and_cancelled_vat_are_exported(self):
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)
		ops_endpoint.allocate_credit(
			team="team-alpha", amount="120.00", source="Free Credits", reason="Sample"
		)
		ops_endpoint.allocate_credit(
			team="team-alpha", amount="1080.00", source="Prepaid Credits", reason="Sample"
		)
		movement = site.apply_credit_to_invoice(
			team_name="team-alpha", invoice_name="INV-GIFT", invoice_total=Decimal("1200.00")
		)
		# press_tr.invoice_tax writes these values when credit pays the invoice and when it is cancelled.
		records = site.records[BALANCE_TRANSACTION_DOCTYPE]
		records[movement].update(ptr_vat_amount=180.0, ptr_discount_amount=120.0)
		for source, amount, vat, discount in (
			("Free Credits", "120.00", 0, -120.0),
			("Prepaid Credits", "1080.00", -180.0, 0),
		):
			reply = ops_endpoint.allocate_credit(
				team="team-alpha", amount=amount, source=source, reason="Sample return"
			)
			records[reply["name"]].update(ptr_vat_amount=vat, ptr_discount_amount=discount)

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")

		expected = [
			("gift_credit", "0.00", "0.00"),
			("advance_receipt", "0.00", "0.00"),
			("revenue_transfer", "180.00", "120.00"),
			("gift_credit", "0.00", "-120.00"),
			("advance_receipt", "-180.00", "0.00"),
		]
		for rows in (exported["rows"], self.parse_csv_rows(exported["csv"])):
			self.assertEqual(
				[(row["movement_kind"], row["vat_amount"], row["discount_amount"]) for row in rows], expected
			)
		fields = [field["fieldname"] for field in credit_accounting.BALANCE_TRANSACTION_CUSTOM_FIELDS]
		self.assertIn("ptr_discount_amount", fields)

	def test_cc_p349_c_credit_refund_deducts_from_advance_and_writes_refund_row(self):
		"""CC-P349-C: credit is refunded -> credit refund class and separate export row written."""
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)

		advance_reply = ops_endpoint.record_bank_transfer(
			team="team-alpha",
			amount="1000.00",
			bank_account=SAMPLE_BANK_PRIMARY,
			bank_reference="ADV-2026-1002",
			reason="Customer 1000 TRY advance deposit",
		)
		site.apply_credit_to_invoice(
			team_name="team-alpha",
			invoice_name="INV-2026-0350",
			invoice_total=Decimal("400.00"),
		)

		refund_reply = ops_endpoint.refund_credit(
			team="team-alpha",
			amount="250.00",
			reason="Customer requested refund of unused advance credit",
		)

		self.assertEqual(refund_reply["team"], "team-alpha")
		self.assertEqual(refund_reply["amount"], "250.00")
		self.assertEqual(refund_reply["signed_amount"], "-250.00")
		self.assertEqual(refund_reply["currency"], "TRY")
		self.assertEqual(refund_reply["movement_kind"], "credit_refund")
		self.assertEqual(refund_reply["accounting_class"], "Credit Refund")
		self.assertEqual(refund_reply["ending_balance"], "350.00")
		self.assertEqual(site.team_balance("team-alpha"), Decimal("350.00"))

		advance_bt = site.records[BALANCE_TRANSACTION_DOCTYPE][advance_reply["balance_transaction"]]
		self.assertEqual(advance_bt["unallocated_amount"], Decimal("350.00"))
		refund_bt = site.records[BALANCE_TRANSACTION_DOCTYPE][refund_reply["name"]]
		self.assertEqual(refund_bt["ptr_accounting_kind"], "credit_refund")
		self.assertEqual(refund_bt["ptr_accounting_class"], "Credit Refund")
		comments = site.comments_for(BALANCE_TRANSACTION_DOCTYPE, refund_reply["name"])
		self.assertEqual(len(comments), 1)
		self.assertIn(BILLING_OPERATOR, comments[0]["content"])
		self.assertIn("Customer requested refund of unused advance credit", comments[0]["content"])

		with self.assertRaises(credit_accounting.CreditRefundExceedsBalanceError) as over_refund:
			ops_endpoint.refund_credit(
				team="team-alpha",
				amount="350.01",
				reason="Refund larger than remaining advance",
			)
		self.assertEqual(over_refund.exception.http_status_code, 422)
		self.assertEqual(site.team_balance("team-alpha"), Decimal("350.00"))

		exported = ops_endpoint.export_credit_accounting(team="team-alpha", file_format="csv_semicolon")
		self.assertEqual(
			[(row["movement_kind"], row["accounting_class"], row["signed_amount"]) for row in exported["rows"]],
			[
				("advance_receipt", "Advance Receipt", "1000.00"),
				("revenue_transfer", "Revenue Transfer", "-400.00"),
				("credit_refund", "Credit Refund", "-250.00"),
			],
		)
		semicolon_rows = self.parse_csv_rows(exported["csv"], delimiter=";")
		self.assertEqual(
			[(row["movement_kind"], row["amount"], row["signed_amount"]) for row in semicolon_rows],
			[
				("advance_receipt", "1000,00", "1000,00"),
				("revenue_transfer", "400,00", "-400,00"),
				("credit_refund", "250,00", "-250,00"),
			],
		)

	def test_cc_p349_accountant_configures_account_codes_in_press_settings(self):
		"""Accountant changes class names in Press Settings and export uses the configured codes."""
		site = FakeCreditAccountingSite()
		_framework, credit_accounting, ops_endpoint = self.load_modules(site)

		# Record a movement before the accountant sets account codes.
		first_advance = ops_endpoint.allocate_credit(
			team="team-alpha",
			amount="1000.00",
			source="Prepaid Credits",
			reason="Initial advance before chart-of-accounts mapping",
		)
		self.assertEqual(
			site.records[BALANCE_TRANSACTION_DOCTYPE][first_advance["name"]]["ptr_accounting_class"],
			"Advance Receipt",
		)

		# Certified public accountant updates Press Settings with account codes.
		settings_doc = FakeDocument(
			site,
			{
				"doctype": PRESS_SETTINGS_DOCTYPE,
				"ptr_advance_receipt_class": "  340.01 Received Advances  ",
				"ptr_revenue_transfer_class": "  600.01 Subscription Revenue  ",
				"ptr_credit_refund_class": "  340.02 Advance Refunds  ",
			},
		)
		site.run_doc_event(settings_doc, "validate")
		site.set_single_values(
			PRESS_SETTINGS_DOCTYPE,
			{
				"ptr_advance_receipt_class": settings_doc.ptr_advance_receipt_class,
				"ptr_revenue_transfer_class": settings_doc.ptr_revenue_transfer_class,
				"ptr_credit_refund_class": settings_doc.ptr_credit_refund_class,
			},
		)
		self.assertEqual(settings_doc.ptr_advance_receipt_class, "340.01 Received Advances")

		applied_bt_name = site.apply_credit_to_invoice(
			team_name="team-alpha",
			invoice_name="INV-2026-0351",
			invoice_total=Decimal("600.00"),
		)
		refund_reply = ops_endpoint.refund_credit(
			team="team-alpha",
			amount="150.00",
			reason="Partial advance refund after accountant mapping",
		)

		self.assertEqual(
			site.records[BALANCE_TRANSACTION_DOCTYPE][applied_bt_name]["ptr_accounting_class"],
			"600.01 Subscription Revenue",
		)
		self.assertEqual(refund_reply["accounting_class"], "340.02 Advance Refunds")

		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual(
			exported["classes"],
			{
				"advance_receipt": "340.01 Received Advances",
				"revenue_transfer": "600.01 Subscription Revenue",
				"credit_refund": "340.02 Advance Refunds",
				"gift_credit": "Gift Credit",
			},
		)
		self.assertEqual(
			[(row["movement_kind"], row["accounting_class"]) for row in exported["rows"]],
			[
				("advance_receipt", "340.01 Received Advances"),
				("revenue_transfer", "600.01 Subscription Revenue"),
				("credit_refund", "340.02 Advance Refunds"),
			],
		)

		bad_settings = FakeDocument(
			site,
			{
				"doctype": PRESS_SETTINGS_DOCTYPE,
				"ptr_advance_receipt_class": "340.01\nInjected",
			},
		)
		with self.assertRaises(FakeValidationError):
			credit_accounting.validate_credit_accounting_settings(bad_settings)

	def test_cc_p349_denies_unauthorized_callers_and_missing_doctype_permissions(self):
		"""Non-operator callers and operators missing Balance Transaction permissions get HTTP 403."""
		denied_callers = (
			"Guest",
			CUSTOMER_USER,
			SUPPORT_OPERATOR,
			ADMIN_OPERATOR,
			SERVICE_ACCOUNT,
			"Administrator",
		)
		for caller in denied_callers:
			with self.subTest(caller=caller):
				site = FakeCreditAccountingSite()
				site.user = caller
				_framework, _accounting, ops_endpoint = self.load_modules(site)
				with self.assertRaises(FakePermissionError):
					ops_endpoint.refund_credit(
						team="team-alpha",
						amount="50.00",
						reason="Unauthorized refund attempt",
					)
				with self.assertRaises(FakePermissionError):
					ops_endpoint.export_credit_accounting(team="team-alpha")

		restricted_site = FakeCreditAccountingSite()
		restricted_site.doctype_permissions[BALANCE_TRANSACTION_DOCTYPE] = {"Press Ops Billing": set()}
		_framework, _accounting, restricted_endpoint = self.load_modules(restricted_site)
		with self.assertRaises(FakePermissionError):
			restricted_endpoint.export_credit_accounting(team="team-alpha")
		with self.assertRaises(FakePermissionError):
			restricted_endpoint.refund_credit(
				team="team-alpha",
				amount="50.00",
				reason="Missing Balance Transaction permissions",
			)

	def test_cc_p349_schema_hooks_partnership_fee_exclusion_and_csv_formula_guard(self):
		"""Custom fields carry descriptions, Partnership Fee is skipped, and CSV neutralizes formulas."""
		site = FakeCreditAccountingSite()
		framework, credit_accounting, ops_endpoint = self.load_modules(site)

		declarations = parse_hooks_declarations()
		self.assertIn(
			"press_tr.press_billing.credit_accounting.sync_credit_accounting_fields",
			declarations["after_install"],
		)
		self.assertIn(
			"press_tr.press_billing.credit_accounting.sync_credit_accounting_fields",
			declarations["after_migrate"],
		)

		credit_accounting.sync_credit_accounting_fields()
		create_mock = framework.custom.doctype.custom_field.custom_field.create_custom_fields
		create_mock.assert_called_once()
		installed_fields = create_mock.call_args.args[0]
		for doctype_name in (PRESS_SETTINGS_DOCTYPE, BALANCE_TRANSACTION_DOCTYPE):
			for field_spec in installed_fields[doctype_name]:
				if field_spec["fieldtype"] != "Section Break":
					self.assertTrue(field_spec.get("description"), field_spec["fieldname"])

		# Non-credit Partnership Fee rows must not appear in credit accounting exports.
		partnership_fee = FakeDocument(
			site,
			{
				"doctype": BALANCE_TRANSACTION_DOCTYPE,
				"team": "team-alpha",
				"type": "Partnership Fee",
				"currency": "TRY",
				"amount": 120.0,
				"description": "Partner payout",
				"docstatus": 0,
			},
		)
		partnership_fee.insert(ignore_permissions=True)
		partnership_fee.submit()
		self.assertEqual(getattr(partnership_fee, "ptr_accounting_kind", ""), "")

		ops_endpoint.allocate_credit(
			team="team-alpha",
			amount="500.00",
			source="Prepaid Credits",
			reason="=SUM(1,2) formula-prefixed note",
		)
		exported = ops_endpoint.export_credit_accounting(team="team-alpha")
		self.assertEqual(len(exported["rows"]), 1)
		csv_rows = self.parse_csv_rows(exported["csv"])
		self.assertEqual(csv_rows[0]["description"], "'=SUM(1,2) formula-prefixed note")

		with self.assertRaises(credit_accounting.MissingServiceError):
			credit_accounting.CreditMovementClassifier(None)
		with self.assertRaises(credit_accounting.MissingServiceError):
			credit_accounting.CreditAccountingService(settings_store=None, ledger=None)


if __name__ == "__main__":
	unittest.main()
