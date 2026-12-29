# SPDX-License-Identifier: MIT
"""CC-P175: persist issued invoices and refund ledgers in the site database by default.

Acceptance criteria:
- CC-P175-A: save an invoice through the default `InvoiceBook`, then reopen a fresh `InvoiceBook`.
  The invoice is read back under the same invoice number with unchanged amounts.
- CC-P175-B: record the same refund twice (including across reopened ledgers). Only one refund
  record remains in the database, for both `RefundLedger` and `SubscriptionRefunds`.
- Immutability: the number and amount of a saved invoice cannot be modified afterwards.
- Default store is the database; in-memory stores are used only when explicitly passed in tests.

Invoice and refund examples use isolated identifiers and share no state.
"""

from __future__ import annotations

import copy
import datetime
import importlib
import importlib.util
import json
import sys
import types
import unittest
import uuid
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from platform_core.tax_invoice import DatabaseInvoiceStore, InvoiceBook, purchase
from platform_core.tax_refund import DatabaseRefundStore, IdempotencyKeyReusedError, RefundLedger, refund

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
DOCTYPE_ROOT = PACKAGE_ROOT / "access" / "doctype"

INVOICE_DOCTYPE = "PLT Tax Invoice"
TAX_REFUND_DOCTYPE = "PLT Tax Refund"
SUBSCRIPTION_REFUND_DOCTYPE = "PLT Subscription Refund"

FICTIONAL_RULES = {
	"ZZ": {
		"reduced": {
			"status": "calculated",
			"rate": "10",
			"reason": "TAX_REDUCED_RATE",
		},
		"standard": {
			"status": "calculated",
			"rate": "20",
			"reason": "TAX_STANDARD_RATE",
		},
	}
}


def _fictional_uuid4(seed: int) -> str:
	return str(uuid.UUID(int=seed, version=4))


KEY_INVOICE_A = _fictional_uuid4(0x175A01)
KEY_INVOICE_IMMUTABLE = _fictional_uuid4(0x175A02)
KEY_PURCHASE_B = _fictional_uuid4(0x175B01)
KEY_REFUND_B = _fictional_uuid4(0x175B02)
KEY_REFUND_CONFLICT = _fictional_uuid4(0x175B03)
KEY_SUB_REFUND_B = _fictional_uuid4(0x175B04)


def _has_active_frappe_site() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is None or getattr(loaded, "__file__", None) is None:
		return False
	local_ctx = getattr(loaded, "local", None)
	active_site = getattr(local_ctx, "site", None)
	database = getattr(loaded, "db", None)
	return bool(active_site and database is not None and callable(getattr(database, "get_value", None)))


def _load_subscription_module():
	if _has_active_frappe_site():
		return importlib.import_module("platform_core.subscription")
	installed_frappe = False
	try:
		installed_frappe = importlib.util.find_spec("frappe") is not None
	except ValueError:
		installed_frappe = False
	stand_ins: dict[str, types.ModuleType] = {}
	if not installed_frappe:
		fake_frappe = types.ModuleType("frappe")
		fake_frappe.whitelist = lambda *unused_a, **unused_kw: lambda fn: fn
		fake_frappe.PermissionError = type("PermissionError", (PermissionError,), {"http_status_code": 403})
		fake_frappe.ValidationError = type("ValidationError", (ValueError,), {"http_status_code": 400})
		fake_frappe._ = lambda message, **unused_kw: message
		stand_ins["frappe"] = fake_frappe
		fake_limiter = types.ModuleType("frappe.rate_limiter")
		fake_limiter.rate_limit = lambda *unused_a, **unused_kw: lambda fn: fn
		stand_ins["frappe.rate_limiter"] = fake_limiter
	installed_requests = False
	try:
		installed_requests = importlib.util.find_spec("requests") is not None
	except ValueError:
		installed_requests = False
	if not installed_requests:
		stand_ins["requests"] = types.ModuleType("requests")
	if not stand_ins:
		return importlib.import_module("platform_core.subscription")
	with patch.dict(sys.modules, stand_ins):
		sys.modules.pop("platform_core.subscription", None)
		loaded_module = importlib.import_module("platform_core.subscription")
	return loaded_module


class _DuplicateEntryError(Exception):
	"""Simulated primary-key or unique-column conflict in the fake site database."""


class _ValidationError(ValueError):
	"""Simulated Frappe ValidationError for stand-in runtime checks."""


class _FakeDocument:
	"""Simulated Frappe Document writing into `_FakeSiteDatabase`."""

	def __init__(self, database: _FakeSiteDatabase, fields: Mapping[str, object]) -> None:
		self._database = database
		self._fields = dict(fields)
		self.doctype = str(fields["doctype"])
		self.name = str(fields["name"])
		for field_key, field_val in fields.items():
			setattr(self, field_key, field_val)

	def db_insert(self, *, ignore_if_duplicate: bool = False) -> None:
		self._database.insert_row(self.doctype, dict(self._fields), ignore_if_duplicate=ignore_if_duplicate)


class _FakeSiteDatabase:
	"""In-process relational table simulator representing a persistent Frappe site database."""

	def __init__(self) -> None:
		self.tables: dict[str, dict[str, dict[str, object]]] = {
			INVOICE_DOCTYPE: {},
			TAX_REFUND_DOCTYPE: {},
			SUBSCRIPTION_REFUND_DOCTYPE: {},
		}
		self.commits = 0
		self._sequence = 0

	def insert_row(
		self,
		doctype: str,
		row_fields: dict[str, object],
		*,
		ignore_if_duplicate: bool = False,
	) -> None:
		table = self.tables.setdefault(doctype, {})
		primary_key = str(row_fields["name"])
		if primary_key in table:
			if ignore_if_duplicate:
				return
			raise _DuplicateEntryError(f"Duplicate primary key {primary_key} in {doctype}")
		for unique_col in ("invoice_number", "idempotency_key", "refund_key"):
			candidate = row_fields.get(unique_col)
			if candidate is not None and any(existing.get(unique_col) == candidate for existing in table.values()):
				if ignore_if_duplicate:
					return
				raise _DuplicateEntryError(f"Duplicate {unique_col}={candidate!r} in {doctype}")
		self._sequence += 1
		stored_row = copy.deepcopy(row_fields)
		stored_row.setdefault("creation", f"2026-12-26 00:00:{self._sequence:02d}")
		table[primary_key] = stored_row

	@staticmethod
	def _matches(row: Mapping[str, object], filters: object) -> bool:
		if filters is None:
			return True
		if isinstance(filters, str):
			return row.get("name") == filters
		if isinstance(filters, Mapping):
			return all(row.get(col) == expected for col, expected in filters.items())
		return False

	def exists(self, doctype: str, name_or_filters: object) -> str | None:
		for primary_key, row in self.tables.get(doctype, {}).items():
			if self._matches(row, name_or_filters):
				return primary_key
		return None

	def count(self, doctype: str, filters: object = None) -> int:
		return sum(1 for row in self.tables.get(doctype, {}).values() if self._matches(row, filters))

	def get_value(
		self,
		doctype: str,
		filters: object,
		fieldname: object = "name",
		*,
		as_dict: bool = False,
		for_update: bool = False,
		order_by: str | None = None,
	) -> object:
		del for_update
		matched = [
			row for row in self.tables.get(doctype, {}).values() if self._matches(row, filters)
		]
		if order_by and "desc" in order_by.lower():
			matched = list(reversed(matched))
		if not matched:
			return None
		first_row = matched[0]
		if isinstance(fieldname, (list, tuple)):
			if as_dict:
				return {col: copy.deepcopy(first_row.get(col)) for col in fieldname}
			return tuple(copy.deepcopy(first_row.get(col)) for col in fieldname)
		if as_dict:
			return {str(fieldname): copy.deepcopy(first_row.get(str(fieldname)))}
		return copy.deepcopy(first_row.get(str(fieldname)))

	def get_all(
		self,
		doctype: str,
		*,
		filters: object = None,
		fields: list[str] | tuple[str, ...] | None = None,
		order_by: str | None = None,
		for_update: bool = False,
	) -> list[dict[str, object]]:
		del for_update
		rows = [
			row for row in self.tables.get(doctype, {}).values() if self._matches(row, filters)
		]
		if order_by and "creation asc" in order_by.lower():
			rows.sort(key=lambda entry: (str(entry.get("creation", "")), str(entry.get("name", ""))))
		selected: list[dict[str, object]] = []
		for row in rows:
			if not fields or fields == ["*"]:
				selected.append(copy.deepcopy(row))
			else:
				selected.append({col: copy.deepcopy(row.get(col)) for col in fields})
		return selected

	def delete(self, doctype: str, filters: object = None) -> None:
		table = self.tables.get(doctype, {})
		to_remove = [key for key, row in table.items() if self._matches(row, filters)]
		for key in to_remove:
			table.pop(key, None)

	@staticmethod
	def is_duplicate_entry(error: BaseException) -> bool:
		return isinstance(error, _DuplicateEntryError)

	def commit(self) -> None:
		self.commits += 1

	def rollback(self) -> None:
		return None


class _FakeFrappeRuntime:
	"""Stand-in Frappe runtime backed by `_FakeSiteDatabase` when no bench is active."""

	DuplicateEntryError = _DuplicateEntryError
	ValidationError = _ValidationError

	def __init__(self) -> None:
		self.db = _FakeSiteDatabase()
		self.local = types.SimpleNamespace(site="test-cc-p175.localhost")
		self.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
		self._ = lambda message, **unused_kw: message

	def get_doc(self, doc_or_doctype: object, name: str | None = None) -> _FakeDocument:
		if isinstance(doc_or_doctype, Mapping):
			return _FakeDocument(self.db, doc_or_doctype)
		raise LookupError(f"Unexpected get_doc({doc_or_doctype!r}, {name!r})")

	@classmethod
	def throw(cls, message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)


class PersistentBillingDocTypeSchemaTest(unittest.TestCase):
	"""Verify that the three DocType definitions exist on disk with immutable fields."""

	def test_doctypes_exist_for_invoices_tax_refunds_and_subscription_refunds(self) -> None:
		expected = {
			"plt_tax_invoice": (
				INVOICE_DOCTYPE,
				{"invoice_number", "issued_on", "currency", "gross_amount", "snapshot_json"},
			),
			"plt_tax_refund": (
				TAX_REFUND_DOCTYPE,
				{
					"idempotency_key",
					"request_digest",
					"invoice_number",
					"refund_number",
					"issued_on",
					"currency",
					"net_amount",
					"tax_amount",
					"gross_amount",
					"line_ids_json",
					"snapshot_json",
				},
			),
			"plt_subscription_refund": (
				SUBSCRIPTION_REFUND_DOCTYPE,
				{"refund_key", "payment_number", "refund_amount", "remaining_amount"},
			),
		}
		for folder_name, (doctype_name, required_fields) in expected.items():
			json_path = DOCTYPE_ROOT / folder_name / f"{folder_name}.json"
			self.assertTrue(json_path.is_file(), f"Missing DocType JSON: {json_path}")
			definition = json.loads(json_path.read_text(encoding="utf-8"))
			self.assertEqual(definition["name"], doctype_name)
			self.assertTrue(definition.get("description"))
			defined_fields = {field["fieldname"]: field for field in definition["fields"]}
			self.assertTrue(required_fields <= defined_fields.keys())
			for field_name in required_fields:
				self.assertEqual(defined_fields[field_name].get("read_only"), 1)
				self.assertTrue(defined_fields[field_name].get("description"))

	def test_default_stores_are_database_backed_and_never_silently_use_memory(self) -> None:
		subscription_mod = _load_subscription_module()
		self.assertIsInstance(InvoiceBook()._store, DatabaseInvoiceStore)
		self.assertIsInstance(RefundLedger()._store, DatabaseRefundStore)
		sub_refunds = subscription_mod.SubscriptionRefunds({"PAY-DEFAULT-CHECK": "50.00"})
		self.assertIsInstance(sub_refunds._store, subscription_mod.DatabaseSubscriptionRefundStore)

		if not _has_active_frappe_site():
			disconnected_frappe = types.ModuleType("frappe")
			with patch.dict(sys.modules, {"frappe": disconnected_frappe}):
				with self.assertRaises(RuntimeError):
					InvoiceBook().issue({"invoice_number": "INV-NO-DB", "gross": "10.00"})
				with self.assertRaises(RuntimeError):
					RefundLedger().refunded_line_ids("INV-NO-DB")
				with self.assertRaises(RuntimeError):
					sub_refunds.refund("PAY-DEFAULT-CHECK", "10.00")


class PersistentInvoiceAndRefundTest(unittest.TestCase):
	"""Test CC-P175-A and CC-P175-B through `InvoiceBook`, `RefundLedger` and `SubscriptionRefunds`."""

	def setUp(self) -> None:
		self.subscription = _load_subscription_module()
		self._created_invoices: list[str] = []
		self._created_tax_refunds: list[str] = []
		self._created_sub_refund_payments: list[str] = []
		self._patcher = None

		if _has_active_frappe_site():
			import frappe

			self.live_frappe = frappe
			self.active_runtime = frappe
		else:
			self.live_frappe = None
			self.active_runtime = _FakeFrappeRuntime()
			self._patcher = patch.dict(sys.modules, {"frappe": self.active_runtime})
			self._patcher.start()

	def tearDown(self) -> None:
		try:
			for invoice_number in self._created_invoices:
				self.active_runtime.db.delete(INVOICE_DOCTYPE, {"invoice_number": invoice_number})
			for refund_key in self._created_tax_refunds:
				self.active_runtime.db.delete(TAX_REFUND_DOCTYPE, {"idempotency_key": refund_key})
			for payment_number in self._created_sub_refund_payments:
				self.active_runtime.db.delete(
					SUBSCRIPTION_REFUND_DOCTYPE, {"payment_number": payment_number}
				)
			if self.live_frappe is not None:
				self.live_frappe.db.commit()
		finally:
			if self._patcher is not None:
				self._patcher.stop()

	def _reopen_site_connection_if_live(self) -> None:
		"""Simulate an application restart by tearing down and reopening the Frappe connection."""
		if self.live_frappe is None:
			return
		site_name = self.live_frappe.local.site
		sites_path = getattr(self.live_frappe.local, "sites_path", None)
		current_user = getattr(getattr(self.live_frappe, "session", None), "user", None) or "Administrator"
		self.live_frappe.db.commit()
		self.live_frappe.destroy()
		if sites_path:
			self.live_frappe.init(site=site_name, sites_path=sites_path)
		else:
			self.live_frappe.init(site=site_name)
		self.live_frappe.connect()
		self.live_frappe.set_user(current_user)

	def test_cc_p175_a_saved_invoice_is_read_with_same_number_after_reopening_book(self) -> None:
		"""CC-P175-A: save an invoice in the default database store, reopen `InvoiceBook`, read it back."""
		invoice_number = f"INV-CCP175-A-{uuid.uuid4().hex[:8].upper()}"
		self._created_invoices.append(invoice_number)

		writer_book = InvoiceBook()
		purchased = purchase(
			[
				{"line_id": "L-1", "description": "Core Seat", "net": "100.00", "tax_class": "reduced"},
				{"line_id": "L-2", "description": "Add-on Pack", "net": "50.00", "tax_class": "standard"},
			],
			billing_country="ZZ",
			currency="TRY",
			discount="15.00",
			rules=FICTIONAL_RULES,
			idempotency_key=KEY_INVOICE_A,
			invoice_number=invoice_number,
			issued_on=datetime.date(2026, 12, 26),
			book=writer_book,
		)
		self.assertEqual(purchased["invoice"]["invoice_number"], invoice_number)
		self.assertEqual(purchased["invoice"]["totals"]["gross"]["value"], "153.00")
		self.assertEqual(self.active_runtime.db.count(INVOICE_DOCTYPE, {"invoice_number": invoice_number}), 1)

		del writer_book
		self._reopen_site_connection_if_live()

		reopened_book = InvoiceBook()
		reopened_invoice = reopened_book.open(invoice_number)
		self.assertEqual(reopened_invoice["invoice_number"], invoice_number)
		self.assertEqual(reopened_invoice["issued_on"], "2026-12-26")
		self.assertEqual(reopened_invoice["currency"], "TRY")
		self.assertEqual(reopened_invoice["totals"]["net"]["value"], "135.00")
		self.assertEqual(reopened_invoice["totals"]["tax"]["value"], "18.00")
		self.assertEqual(reopened_invoice["totals"]["gross"]["value"], "153.00")

	def test_saved_invoice_number_and_amount_cannot_be_changed_later(self) -> None:
		"""Saved invoice number and gross amount remain immutable across re-issuance and ORM edits."""
		invoice_number = f"INV-CCP175-IMM-{uuid.uuid4().hex[:8].upper()}"
		self._created_invoices.append(invoice_number)

		first_book = InvoiceBook()
		purchase(
			[{"line_id": "L-1", "description": "Annual Plan", "net": "200.00", "tax_class": "standard"}],
			billing_country="ZZ",
			currency="TRY",
			discount="0",
			rules=FICTIONAL_RULES,
			idempotency_key=KEY_INVOICE_IMMUTABLE,
			invoice_number=invoice_number,
			issued_on=datetime.date(2026, 12, 26),
			book=first_book,
		)

		reopened_book = InvoiceBook()
		altered_rules = copy.deepcopy(FICTIONAL_RULES)
		altered_rules["ZZ"]["standard"]["rate"] = "35"
		with self.assertRaises(ValueError):
			purchase(
				[{"line_id": "L-1", "description": "Annual Plan", "net": "200.00", "tax_class": "standard"}],
				billing_country="ZZ",
				currency="TRY",
				discount="0",
				rules=altered_rules,
				idempotency_key=KEY_INVOICE_IMMUTABLE,
				invoice_number=invoice_number,
				issued_on=datetime.date(2026, 12, 26),
				book=reopened_book,
			)

		if self.live_frappe is not None:
			row_name = self.live_frappe.db.get_value(
				INVOICE_DOCTYPE, {"invoice_number": invoice_number}, "name"
			)
			stored_doc = self.live_frappe.get_doc(INVOICE_DOCTYPE, row_name)
			stored_doc.gross_amount = "999.00"
			with self.assertRaises(self.live_frappe.ValidationError):
				stored_doc.save(ignore_permissions=True)
			with self.assertRaises(self.live_frappe.ValidationError):
				stored_doc.db_set("invoice_number", "INV-TAMPERED")
			with self.assertRaises(self.live_frappe.ValidationError):
				self.live_frappe.rename_doc(INVOICE_DOCTYPE, row_name, f"{row_name}-renamed", force=True)

		verified = InvoiceBook().open(invoice_number)
		self.assertEqual(verified["invoice_number"], invoice_number)
		self.assertEqual(verified["totals"]["gross"]["value"], "240.00")

	def test_cc_p175_b_recording_same_refund_twice_keeps_only_one_record(self) -> None:
		"""CC-P175-B: repeating the same refund keeps exactly one persisted record in both ledgers."""
		invoice_number = f"INV-CCP175-B-{uuid.uuid4().hex[:8].upper()}"
		refund_key = str(uuid.uuid4())
		conflict_key = str(uuid.uuid4())
		payment_number = f"PAY-CCP175-B-{uuid.uuid4().hex[:8].upper()}"
		sub_refund_key = str(uuid.uuid4())

		self._created_invoices.append(invoice_number)
		self._created_tax_refunds.extend([refund_key, conflict_key])
		self._created_sub_refund_payments.append(payment_number)

		purchased = purchase(
			[
				{"line_id": "A", "description": "Seat", "net": "100.00", "tax_class": "reduced"},
				{"line_id": "B", "description": "Storage", "net": "50.00", "tax_class": "standard"},
			],
			billing_country="ZZ",
			currency="TRY",
			discount="15.00",
			rules=FICTIONAL_RULES,
			idempotency_key=KEY_PURCHASE_B,
			invoice_number=invoice_number,
			issued_on=datetime.date(2026, 12, 26),
			book=InvoiceBook(),
		)

		first_ledger = RefundLedger()
		first_refund = refund(
			purchased,
			["B"],
			idempotency_key=refund_key,
			ledger=first_ledger,
			refund_number="CRN-CCP175-001",
			issued_on="2026-12-26",
		)

		self._reopen_site_connection_if_live()

		reopened_ledger = RefundLedger()
		second_refund = refund(
			purchased,
			["B"],
			idempotency_key=refund_key,
			ledger=reopened_ledger,
			refund_number="CRN-CCP175-002",
			issued_on="2026-12-27",
		)

		self.assertEqual(second_refund, first_refund)
		self.assertEqual(second_refund["invoice"]["invoice_number"], "CRN-CCP175-001")
		self.assertEqual(
			self.active_runtime.db.count(TAX_REFUND_DOCTYPE, {"invoice_number": invoice_number}),
			1,
		)
		self.assertEqual(len(reopened_ledger.entries), self.active_runtime.db.count(TAX_REFUND_DOCTYPE))
		self.assertEqual(reopened_ledger.refunded_gross(invoice_number), "54.00")
		self.assertEqual(reopened_ledger.remaining_gross(purchased), "99.00")

		with self.assertRaises(IdempotencyKeyReusedError):
			refund(
				purchased,
				["A"],
				idempotency_key=refund_key,
				ledger=RefundLedger(),
				refund_number="CRN-CCP175-003",
				issued_on="2026-12-27",
			)
		with self.assertRaises(ValueError):
			refund(
				purchased,
				["B"],
				idempotency_key=conflict_key,
				ledger=RefundLedger(),
				refund_number="CRN-CCP175-004",
				issued_on="2026-12-27",
			)
		self.assertEqual(
			self.active_runtime.db.count(TAX_REFUND_DOCTYPE, {"invoice_number": invoice_number}),
			1,
		)

		first_sub_refunds = self.subscription.SubscriptionRefunds({payment_number: "100.00"})
		first_receipt = first_sub_refunds.refund(
			payment_number,
			"25.00",
			idempotency_key=sub_refund_key,
		)

		self._reopen_site_connection_if_live()

		reopened_sub_refunds = self.subscription.SubscriptionRefunds({payment_number: "100.00"})
		second_receipt = reopened_sub_refunds.refund(
			payment_number,
			"25.00",
			idempotency_key=sub_refund_key,
		)
		self.assertEqual(second_receipt, first_receipt)
		self.assertEqual(second_receipt["remaining"], "75.00")
		self.assertEqual(reopened_sub_refunds.remaining(payment_number), Decimal("75.00"))
		self.assertEqual(
			self.active_runtime.db.count(
				SUBSCRIPTION_REFUND_DOCTYPE, {"payment_number": payment_number}
			),
			1,
		)


if __name__ == "__main__":
	unittest.main()
