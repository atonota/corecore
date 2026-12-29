# SPDX-License-Identifier: MIT
"""Authorization regression tests for `erpnext_bridge.api.purchasing` endpoints (CC-P383)."""

from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[4]
CORE_ROOT = REPO_ROOT / "apps" / "platform_core"
BRIDGE_ROOT = REPO_ROOT / "apps" / "erpnext_bridge"
for app_root in (CORE_ROOT, BRIDGE_ROOT):
	if str(app_root) not in sys.path:
		sys.path.insert(0, str(app_root))

FOREIGN_COMPANY = "Foreign Company Alpha"
CALLER_COMPANY = "Caller Company Beta"
FOREIGN_SUPPLIER = "Foreign Supplier Alpha"
FOREIGN_EMAIL = "quotes@alpha-supplier.example.test"
RESTRICTED_CALLER = "buyer@beta.example.test"
CSRF_TOKEN = uuid.uuid4().hex
SAMPLE_LINES = [{"item_code": "PART-001", "qty": "2", "description": "Sensor module"}]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 417


class _DuplicateEntryError(RuntimeError):
	pass


class _StoredDocument(dict):
	"""In-memory document used to verify that denied calls never mutate foreign records."""

	def __init__(self, fields: dict[str, object], writes: list[tuple[str, str]]):
		super().__init__(fields)
		self._writes = writes

	def __getattr__(self, key: str) -> object:
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def insert(self, ignore_permissions: bool = False):
		self._writes.append(("insert", str(self.get("doctype"))))
		return self

	def save(self, ignore_permissions: bool = False):
		self._writes.append(("save", str(self.get("name"))))
		return self

	def submit(self):
		self._writes.append(("submit", str(self.get("name"))))
		return self


def _load_purchasing_api():
	if REAL_FRAPPE:
		return importlib.import_module("erpnext_bridge.api.purchasing")

	def whitelist(*_args: object, **_kwargs: object):
		return lambda fn: fn

	def throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
		raise exc(message)

	stand_in = types.ModuleType("frappe")
	stand_in.__dict__.update(
		{
			"whitelist": whitelist,
			"_": lambda text, context=None: str(text),
			"throw": throw,
			"PermissionError": _PermissionError,
			"ValidationError": _ValidationError,
			"DuplicateEntryError": _DuplicateEntryError,
			"session": SimpleNamespace(**{"user": "Guest", "data": {}}),
			"local": SimpleNamespace(site="cc-p383.example.test"),
		}
	)
	with patch.dict(sys.modules, {"frappe": stand_in}):
		return importlib.import_module("erpnext_bridge.api.purchasing")


class PurchasingEndpointAuthorizationTest(unittest.TestCase):
	"""Verify guest and cross-company denials across all six purchasing endpoints."""

	def setUp(self) -> None:
		self.purchasing_api = _load_purchasing_api()
		self.writes: list[tuple[str, str]] = []
		self.records: dict[tuple[str, str], dict[str, object]] = {
			("Request for Quotation", "PUR-RFQ-FOREIGN-001"): {
				"doctype": "Request for Quotation",
				"name": "PUR-RFQ-FOREIGN-001",
				"company": FOREIGN_COMPANY,
				"docstatus": 0,
				"suppliers": [
					{
						"supplier": FOREIGN_SUPPLIER,
						"email_id": FOREIGN_EMAIL,
						"send_email": 0,
					}
				],
				"items": [{"name": "ROW-1", "item_code": "PART-001", "qty": 2.0}],
			},
			("Request for Quotation", "PUR-RFQ-FOREIGN-002"): {
				"doctype": "Request for Quotation",
				"name": "PUR-RFQ-FOREIGN-002",
				"company": FOREIGN_COMPANY,
				"docstatus": 1,
				"suppliers": [
					{
						"supplier": FOREIGN_SUPPLIER,
						"email_id": FOREIGN_EMAIL,
						"send_email": 1,
					}
				],
				"items": [{"name": "ROW-1", "item_code": "PART-001", "qty": 2.0}],
			},
			("Supplier Quotation", "PUR-SQTN-FOREIGN-001"): {
				"doctype": "Supplier Quotation",
				"name": "PUR-SQTN-FOREIGN-001",
				"company": FOREIGN_COMPANY,
				"supplier": FOREIGN_SUPPLIER,
				"docstatus": 1,
				"items": [{"name": "ROW-1", "item_code": "PART-001", "qty": 2.0, "rate": 500.0}],
			},
			("Purchase Order", "PUR-ORD-FOREIGN-001"): {
				"doctype": "Purchase Order",
				"name": "PUR-ORD-FOREIGN-001",
				"company": FOREIGN_COMPANY,
				"supplier": FOREIGN_SUPPLIER,
				"docstatus": 1,
				"items": [{"name": "ROW-1", "item_code": "PART-001", "qty": 2.0, "rate": 500.0}],
			},
			("Purchase Invoice", "ACC-PINV-FOREIGN-001"): {
				"doctype": "Purchase Invoice",
				"name": "ACC-PINV-FOREIGN-001",
				"company": FOREIGN_COMPANY,
				"supplier": FOREIGN_SUPPLIER,
				"docstatus": 0,
				"update_stock": 0,
				"items": [{"name": "ROW-1", "item_code": "PART-001", "qty": 2.0, "rate": 500.0}],
			},
		}

	def _fake_frappe(self, caller: str) -> SimpleNamespace:
		records = self.records
		writes = self.writes

		def throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
			raise exc(message)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user=None, throw: bool = False) -> bool:
			actor = user or caller
			if actor in ("", "Guest"):
				allowed = False
			elif doctype == "Company" and doc is not None:
				company_name = doc["name"] if isinstance(doc, dict) else str(doc)
				allowed = company_name == CALLER_COMPANY
			elif isinstance(doc, dict) and doc.get("company"):
				allowed = doc["company"] == CALLER_COMPANY
			else:
				allowed = True
			if not allowed and throw:
				raise _PermissionError("Access denied.")
			return allowed

		def get_doc(arg1, arg2=None, for_update: bool = False):
			if isinstance(arg1, dict):
				return _StoredDocument(copy.deepcopy(arg1), writes)
			stored = records[(str(arg1), str(arg2))]
			return _StoredDocument(copy.deepcopy(stored), writes)

		def unexpected_mapper(*_args: object, **_kwargs: object):
			raise AssertionError("ERPNext mapper must not run on an unauthorized call.")

		headers = {"X-Frappe-CSRF-Token": CSRF_TOKEN}
		request_state = SimpleNamespace(method="POST", headers=headers)
		session_state = SimpleNamespace(**{"user": caller, "data": {"csrf_token": CSRF_TOKEN}})
		db_state = SimpleNamespace(
			get_value=lambda *_args, **_kwargs: None,
			savepoint=lambda _name: writes.append(("savepoint", _name)),
			rollback=lambda **_kwargs: None,
		)
		return SimpleNamespace(
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
			DuplicateEntryError=_DuplicateEntryError,
			session=session_state,
			local=SimpleNamespace(
				site="cc-p383.example.test",
				request=request_state,
				yz_agent=False,
				mcp_oauth=False,
			),
			db=db_state,
			_=lambda text, context=None: str(text),
			throw=throw,
			parse_json=lambda raw: json.loads(raw) if isinstance(raw, str) else raw,
			get_installed_apps=lambda: ["frappe", "erpnext", "platform_core", "erpnext_bridge"],
			get_request_header=lambda header_name, default=None: headers.get(header_name, default),
			has_permission=has_permission,
			get_doc=get_doc,
			new_doc=lambda doctype: _StoredDocument({"doctype": doctype}, writes),
			get_attr=lambda _dotted_path: unexpected_mapper,
		)

	def test_create_request_for_quotation_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.create_request_for_quotation(
				company=FOREIGN_COMPANY,
				supplier=FOREIGN_SUPPLIER,
				supplier_email=FOREIGN_EMAIL,
				schedule_date="2027-01-20",
				items=SAMPLE_LINES,
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])

	def test_create_request_for_quotation_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.create_request_for_quotation(
				company=FOREIGN_COMPANY,
				supplier=FOREIGN_SUPPLIER,
				supplier_email=FOREIGN_EMAIL,
				schedule_date="2027-01-20",
				items=SAMPLE_LINES,
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_COMPANY, str(denied.exception))

	def test_decide_request_for_quotation_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.decide_request_for_quotation(
				request_for_quotation="PUR-RFQ-FOREIGN-001",
				approved=True,
			)
		self.assertEqual(self.writes, [])

	def test_decide_request_for_quotation_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.decide_request_for_quotation(
				request_for_quotation="PUR-RFQ-FOREIGN-001",
				approved=True,
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_EMAIL, str(denied.exception))

	def test_create_supplier_quotation_from_rfq_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.create_supplier_quotation_from_rfq(
				request_for_quotation="PUR-RFQ-FOREIGN-002",
				supplier=FOREIGN_SUPPLIER,
				rates={"PART-001": "500.00"},
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])

	def test_create_supplier_quotation_from_rfq_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.create_supplier_quotation_from_rfq(
				request_for_quotation="PUR-RFQ-FOREIGN-002",
				supplier=FOREIGN_SUPPLIER,
				rates={"PART-001": "500.00"},
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_COMPANY, str(denied.exception))

	def test_create_purchase_order_from_quotation_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.create_purchase_order_from_quotation(
				supplier_quotation="PUR-SQTN-FOREIGN-001",
				schedule_date="2027-01-25",
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])

	def test_create_purchase_order_from_quotation_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.create_purchase_order_from_quotation(
				supplier_quotation="PUR-SQTN-FOREIGN-001",
				schedule_date="2027-01-25",
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_COMPANY, str(denied.exception))

	def test_create_purchase_invoice_from_order_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.create_purchase_invoice_from_order(
				purchase_order="PUR-ORD-FOREIGN-001",
				bill_no="TED-001",
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])

	def test_create_purchase_invoice_from_order_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.create_purchase_invoice_from_order(
				purchase_order="PUR-ORD-FOREIGN-001",
				bill_no="TED-001",
				operation_key=str(uuid.uuid4()),
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_COMPANY, str(denied.exception))

	def test_submit_purchasing_document_guest_denied(self) -> None:
		fake_frappe = self._fake_frappe("Guest")
		with patch.object(self.purchasing_api, "frappe", fake_frappe), self.assertRaises(_PermissionError):
			self.purchasing_api.submit_purchasing_document(
				doctype="Purchase Invoice",
				name="ACC-PINV-FOREIGN-001",
			)
		self.assertEqual(self.writes, [])

	def test_submit_purchasing_document_foreign_data_denied(self) -> None:
		fake_frappe = self._fake_frappe(RESTRICTED_CALLER)
		with (
			patch.object(self.purchasing_api, "frappe", fake_frappe),
			self.assertRaises(_PermissionError) as denied,
		):
			self.purchasing_api.submit_purchasing_document(
				doctype="Purchase Invoice",
				name="ACC-PINV-FOREIGN-001",
			)
		self.assertEqual(self.writes, [])
		self.assertNotIn(FOREIGN_COMPANY, str(denied.exception))


if __name__ == "__main__":
	unittest.main()
