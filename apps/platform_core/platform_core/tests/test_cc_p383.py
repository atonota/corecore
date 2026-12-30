# SPDX-License-Identifier: MIT
"""CC-P383: supplier quotation request, order conversion and purchase invoicing through erpnext_bridge.

Expected behaviour from task CC-P383 and `contracts/erpnext_bridge.openapi.yaml`:

- Trial site `cc-p383` has ERPNext and `erpnext_bridge` installed and uses fake `.example.test` e-mail.
- CC-P383-A: a submitted Supplier Quotation converts to a Purchase Order through ERPNext's built-in
  `make_purchase_order`, opening a single draft Purchase Order with the same items.
- CC-P383-B: a Purchase Invoice opens from a submitted Purchase Order through ERPNext's built-in
  `make_purchase_invoice` with matching totals, `update_stock = 0`, no receipt and unchanged stock.
- CC-P383-C: a Request for Quotation that is not approved by a signed-in human sends no message to
  the supplier.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p383 -v)
"""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
CORE_APP = REPO / "apps" / "platform_core"
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

SITE_NAME = "cc-p383.example.test"
COMPANY_ALPHA = "Demo Sirket A"
COMPANY_BETA = "Demo Sirket B"
SUPPLIER_NAME = "Demo Tedarikci AS"
SUPPLIER_EMAIL = "teklif@tedarikci.example.test"
BUYER = "buyer@cc-p383.example.test"
OTHER_COMPANY_BUYER = "other@cc-p383.example.test"
CSRF_TOKEN = uuid.uuid4().hex

RFQ_ITEMS = [
	{"item_code": "PART-001", "qty": "4", "description": "Industrial sensor"},
	{"item_code": "PART-002", "qty": "2", "description": "Control cable"},
]
QUOTED_RATES = {"PART-001": "1250.50", "PART-002": "349.00"}

SERIES = {
	"Request for Quotation": "PUR-RFQ-2026-",
	"Supplier Quotation": "PUR-SQTN-2026-",
	"Purchase Order": "PUR-ORD-2026-",
	"Purchase Invoice": "ACC-PINV-2026-",
}


class DuplicateEntryError(Exception):
	pass


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


def fresh_key() -> str:
	return str(uuid.uuid4())


def _recalculate_totals(record: dict) -> None:
	lines = record.get("items") or []
	total = Decimal("0")
	for index, line in enumerate(lines, start=1):
		line.setdefault("name", f"ROW-{index:03d}")
		qty = Decimal(str(line.get("qty", 0)))
		rate = Decimal(str(line.get("rate", 0)))
		amount = qty * rate
		line["amount"] = float(amount)
		total += amount
	record["total"] = float(total)
	record["grand_total"] = float(total)


class TrialDocument(dict):
	"""In-memory Frappe/ERPNext document supporting insert, save, submit and permission checks."""

	def __init__(self, site: PurchasingTrialSite, database: TrialDatabase, fields: dict):
		super().__init__(fields)
		self._site = site
		self._database = database
		self.flags = types.SimpleNamespace(ignore_permissions=False)

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key, field_value):
		if key.startswith("_") or key == "flags":
			super().__setattr__(key, field_value)
		else:
			self[key] = field_value

	def check_permission(self, ptype="read"):
		self._site.has_permission(self["doctype"], ptype, doc=self, throw=True)

	def insert(self, ignore_permissions=False):
		doctype = self["doctype"]
		if not ignore_permissions and not self.flags.ignore_permissions:
			self._site.has_permission(doctype, "create", doc=self, throw=True)
		table = self._site.tables.setdefault(doctype, {})
		if doctype == "ERB Operation":
			doc_name = self["operation_key"]
		else:
			self._site.counter += 1
			doc_name = f"{SERIES.get(doctype, doctype.upper() + '-')}{self._site.counter:05d}"
		if doc_name in table:
			raise DuplicateEntryError(doctype, doc_name)
		self["name"] = doc_name
		self.setdefault("docstatus", 0)
		self.setdefault("modified", f"2026-12-28T10:00:{self._site.counter:02d}")
		if "items" in self:
			_recalculate_totals(self)
		table[doc_name] = copy.deepcopy(dict(self))
		self._database.written.append((doctype, doc_name))
		return self

	def save(self, ignore_permissions=False):
		doctype = self["doctype"]
		if not ignore_permissions and not self.flags.ignore_permissions:
			self._site.has_permission(doctype, "write", doc=self, throw=True)
		if "items" in self:
			_recalculate_totals(self)
		self["modified"] = f"{self.get('modified', '2026-12-28T10:00:00')}-saved"
		self._site.tables.setdefault(doctype, {})[self["name"]] = copy.deepcopy(dict(self))
		return self

	def submit(self):
		doctype = self["doctype"]
		self._site.has_permission(doctype, "submit", doc=self, throw=True)
		if self.get("docstatus") != 0:
			raise FakeValidationError(f"{doctype} {self['name']} is not a draft.")
		self["docstatus"] = 1
		self["status"] = "Submitted"
		if doctype == "Request for Quotation":
			# Matches ERPNext 16 RequestforQuotation.on_submit -> send_to_supplier().
			for supplier_row in self.get("suppliers") or []:
				if supplier_row.get("email_id") and int(supplier_row.get("send_email") or 0) == 1:
					self._site.sent_emails.append(
						{
							"rfq": self["name"],
							"supplier": supplier_row["supplier"],
							"recipient": supplier_row["email_id"],
							"message": self.get("message_for_supplier", ""),
						}
					)
					supplier_row["email_sent"] = 1
		if doctype == "Purchase Invoice" and int(self.get("update_stock") or 0) == 1:
			# Matches ERPNext PurchaseInvoice.update_stock_ledger when update_stock is enabled.
			for line in self.get("items") or []:
				code = line["item_code"]
				current_qty = self._site.stock_bins.get(code, Decimal("0"))
				self._site.stock_bins[code] = current_qty + Decimal(str(line["qty"]))
				self._site.tables.setdefault("Stock Ledger Entry", {})[f"SLE-{len(self._site.tables['Stock Ledger Entry']) + 1}"] = {
					"doctype": "Stock Ledger Entry",
					"voucher_type": "Purchase Invoice",
					"voucher_no": self["name"],
					"item_code": code,
					"actual_qty": line["qty"],
				}
		self._site.tables.setdefault(doctype, {})[self["name"]] = copy.deepcopy(dict(self))
		return self


class TrialDatabase:
	def __init__(self, site: PurchasingTrialSite):
		self._site = site
		self._savepoints: dict[str, int] = {}
		self.written: list[tuple[str, str]] = []

	def savepoint(self, savepoint_name: str):
		self._savepoints[savepoint_name] = len(self.written)

	def rollback(self, save_point: str | None = None):
		if save_point is None:
			return
		start = self._savepoints.pop(save_point)
		for doctype, doc_name in self.written[start:]:
			self._site.tables[doctype].pop(doc_name, None)
		del self.written[start:]

	def get_value(self, doctype, doc_name, fields, as_dict=False, for_update=False):
		if isinstance(doc_name, dict):
			for row in self._site.tables.get(doctype, {}).values():
				if all(row.get(k) == v for k, v in doc_name.items()):
					return row.get(fields) if isinstance(fields, str) else row
			return None
		row = self._site.tables.get(doctype, {}).get(doc_name)
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		return {field: row.get(field) for field in fields} if as_dict else [row.get(field) for field in fields]


class PurchasingTrialSite:
	"""Isolated `cc-p383` trial site with ERPNext 16 built-in mappers, two companies and fake mail."""

	def __init__(self):
		self.name = SITE_NAME
		self.installed_apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		self.user = BUYER
		self.csrf_token = CSRF_TOKEN
		self.request_headers = {"X-Frappe-CSRF-Token": CSRF_TOKEN}
		self.request_method = "POST"
		self.yz_agent = False
		self.mcp_oauth = False
		self.invoice_mapper_sets_update_stock = True
		self.mapper_calls: list[tuple[str, str]] = []
		self.sent_emails: list[dict] = []
		self.stock_bins: dict[str, Decimal] = {"PART-001": Decimal("40"), "PART-002": Decimal("15")}
		self.counter = 0
		self.tables: dict[str, dict[str, dict]] = {
			"Company": {
				COMPANY_ALPHA: {"doctype": "Company", "name": COMPANY_ALPHA},
				COMPANY_BETA: {"doctype": "Company", "name": COMPANY_BETA},
			},
			"Supplier": {
				SUPPLIER_NAME: {"doctype": "Supplier", "name": SUPPLIER_NAME, "company": COMPANY_ALPHA}
			},
			"DocType": {"DefaultValue": {"doctype": "DocType", "name": "DefaultValue"}},
		}
		purchasing_types = (
			"Request for Quotation",
			"Supplier Quotation",
			"Purchase Order",
			"Purchase Invoice",
		)
		base_grants = {
			(doctype, right)
			for doctype in purchasing_types
			for right in ("read", "write", "create", "submit")
		} | {("Supplier", "read")}
		self.grants = {
			BUYER: base_grants | {("Company", "read")},
			OTHER_COMPANY_BUYER: base_grants | {("Company", "read")},
		}
		self.allowed_companies = {
			BUYER: {COMPANY_ALPHA},
			OTHER_COMPANY_BUYER: {COMPANY_BETA},
		}

	def records(self, doctype: str) -> list[dict]:
		return list(self.tables.get(doctype, {}).values())

	def has_permission(self, doctype, ptype="read", doc=None, user=None, throw=False) -> bool:
		actor = user or self.user
		allowed = (doctype, ptype) in self.grants.get(actor, set())
		if allowed and actor in self.allowed_companies:
			permitted_companies = self.allowed_companies[actor]
			if doctype == "Company" and doc is not None:
				company_name = doc["name"] if isinstance(doc, dict) else str(doc)
				allowed = company_name in permitted_companies
			elif isinstance(doc, dict) and doc.get("company"):
				allowed = doc["company"] in permitted_companies
		if not allowed and throw:
			raise FakePermissionError(f"No {ptype} permission on {doctype}")
		return allowed

	def hooks(self) -> dict[str, object]:
		tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		return {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}

	def make_supplier_quotation_from_rfq(self, source_name: str, target_doc=None, for_supplier=None):
		self.mapper_calls.append(("make_supplier_quotation_from_rfq", source_name))
		rfq = self.tables.get("Request for Quotation", {}).get(source_name)
		if rfq is None:
			raise FakeDoesNotExistError(source_name)
		if rfq.get("docstatus") != 1:
			raise FakeValidationError("Request for Quotation must be submitted first.")
		database = TrialDatabase(self)
		lines = [
			{
				"item_code": line["item_code"],
				"qty": line["qty"],
				"rate": 0.0,
				"schedule_date": line.get("schedule_date") or rfq.get("schedule_date"),
				"description": line.get("description", ""),
				"request_for_quotation": source_name,
				"request_for_quotation_item": line["name"],
			}
			for line in rfq["items"]
		]
		return TrialDocument(
			self,
			database,
			{
				"doctype": "Supplier Quotation",
				"company": rfq["company"],
				"supplier": for_supplier or rfq["suppliers"][0]["supplier"],
				"currency": rfq.get("currency", "TRY"),
				"items": lines,
			},
		)

	def make_purchase_order(self, source_name: str, target_doc=None, args=None):
		self.mapper_calls.append(("make_purchase_order", source_name))
		quotation = self.tables.get("Supplier Quotation", {}).get(source_name)
		if quotation is None:
			raise FakeDoesNotExistError(source_name)
		if quotation.get("docstatus") != 1:
			raise FakeValidationError("Supplier Quotation must be submitted before creating Purchase Order.")
		database = TrialDatabase(self)
		lines = [
			{
				"item_code": line["item_code"],
				"qty": line["qty"],
				"rate": line["rate"],
				"schedule_date": line.get("schedule_date"),
				"description": line.get("description", ""),
				"supplier_quotation": source_name,
				"supplier_quotation_item": line["name"],
			}
			for line in quotation["items"]
		]
		return TrialDocument(
			self,
			database,
			{
				"doctype": "Purchase Order",
				"company": quotation["company"],
				"supplier": quotation["supplier"],
				"currency": quotation.get("currency", "TRY"),
				"schedule_date": quotation.get("schedule_date") or lines[0].get("schedule_date"),
				"items": lines,
			},
		)

	def make_purchase_invoice(self, source_name: str, target_doc=None, args=None):
		self.mapper_calls.append(("make_purchase_invoice", source_name))
		order = self.tables.get("Purchase Order", {}).get(source_name)
		if order is None:
			raise FakeDoesNotExistError(source_name)
		if order.get("docstatus") != 1:
			raise FakeValidationError("Purchase Order must be submitted before creating Purchase Invoice.")
		database = TrialDatabase(self)
		lines = [
			{
				"item_code": line["item_code"],
				"qty": line["qty"],
				"rate": line["rate"],
				"description": line.get("description", ""),
				"purchase_order": source_name,
				"po_detail": line["name"],
			}
			for line in order["items"]
		]
		return TrialDocument(
			self,
			database,
			{
				"doctype": "Purchase Invoice",
				"company": order["company"],
				"supplier": order["supplier"],
				"currency": order.get("currency", "TRY"),
				"update_stock": 1 if self.invoice_mapper_sets_update_stock else 0,
				"items": lines,
			},
		)

	def get_attr(self, dotted_path: str):
		erpnext_mappers = {
			"erpnext.buying.doctype.request_for_quotation.request_for_quotation.make_supplier_quotation_from_rfq": (
				self.make_supplier_quotation_from_rfq
			),
			"erpnext.buying.doctype.supplier_quotation.supplier_quotation.make_purchase_order": (
				self.make_purchase_order
			),
			"erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_invoice": (
				self.make_purchase_invoice
			),
		}
		if dotted_path in erpnext_mappers:
			if "erpnext" not in self.installed_apps:
				raise ImportError(dotted_path)
			return erpnext_mappers[dotted_path]
		app = dotted_path.split(".", 1)[0]
		if app not in self.installed_apps:
			raise ImportError(dotted_path)
		module_path, attribute = dotted_path.rsplit(".", 1)
		return getattr(importlib.import_module(module_path), attribute)

	def frappe_module(self) -> types.ModuleType:
		return TrialFrappe(self)


class TrialFrappe(types.ModuleType):
	DuplicateEntryError = DuplicateEntryError
	PermissionError = FakePermissionError
	ValidationError = FakeValidationError
	DoesNotExistError = FakeDoesNotExistError

	def __init__(self, site: PurchasingTrialSite):
		super().__init__("frappe")
		self._site = site
		self.db = TrialDatabase(site)
		self.conf = {}
		self.session = types.SimpleNamespace(user=site.user, data={"csrf_token": site.csrf_token})
		self.request = types.SimpleNamespace(
			method=site.request_method,
			headers=dict(site.request_headers),
			path="/api/method/erpnext_bridge.api.purchasing",
		)
		self.local = types.SimpleNamespace(
			site=site.name,
			request=self.request,
			response={},
			response_headers={},
			form_dict={},
			yz_agent=site.yz_agent,
			mcp_oauth=site.mcp_oauth,
		)
		self.flags = types.SimpleNamespace(in_install=False, in_migrate=False, in_patch=False)
		self.get_attr = site.get_attr
		self.has_permission = site.has_permission
		vars(self)["_"] = lambda text, context=None: str(text)

	def whitelist(self, allow_guest=False, methods=None):
		def decorate(fn):
			fn.whitelisted = True
			fn.allowed_methods = list(methods or ["GET", "POST"])
			return fn

		return decorate

	def throw(self, message, exc=FakeValidationError):
		raise exc(message)

	def parse_json(self, raw):
		import json

		return json.loads(raw) if isinstance(raw, str) else raw

	def get_request_header(self, header_name: str, default=None):
		for key, header_value in self.request.headers.items():
			if key.lower() == header_name.lower():
				return header_value
		return default

	def get_installed_apps(self, _ensure_on_bench=False):
		return list(self._site.installed_apps)

	def get_hooks(self, hook_name: str, app_name: str | None = None):
		declared = self._site.hooks()
		if app_name and app_name != "erpnext_bridge":
			return {} if hook_name == "app_module_actions" else []
		if hook_name not in declared:
			return {} if hook_name == "app_module_actions" else []
		entry = declared[hook_name]
		if isinstance(entry, dict):
			return dict(entry)
		return list(entry) if isinstance(entry, list) else [entry]

	def new_doc(self, doctype: str):
		return TrialDocument(self._site, self.db, {"doctype": doctype})

	def get_doc(self, arg1, arg2=None, for_update=False):
		if isinstance(arg1, dict):
			return TrialDocument(self._site, self.db, copy.deepcopy(arg1))
		stored = self._site.tables.get(arg1, {}).get(arg2)
		if stored is None:
			raise FakeDoesNotExistError(f"{arg1} {arg2} not found")
		return TrialDocument(self._site, self.db, copy.deepcopy(stored))


class PurchasingTrialCase(unittest.TestCase):
	"""Invoke `erpnext_bridge` through its declared module actions and whitelisted HTTP endpoints."""

	def call_bridge(self, site: PurchasingTrialSite, action: str, **params):
		saved = {
			mod_name: mod for mod_name, mod in sys.modules.items() if mod_name.startswith("erpnext_bridge")
		}
		for mod_name in saved:
			del sys.modules[mod_name]
		fake_frappe = site.frappe_module()
		try:
			with patch.dict(sys.modules, {"frappe": fake_frappe}):
				declared_actions = fake_frappe.get_hooks("app_module_actions", app_name="erpnext_bridge")
				self.assertIn(action, declared_actions)
				allowed_methods = fake_frappe.get_hooks("website_user_allowed_methods")
				target_path = declared_actions[action]
				self.assertIn(target_path, allowed_methods)
				endpoint = fake_frappe.get_attr(target_path)
				self.assertTrue(getattr(endpoint, "whitelisted", False))
				self.assertEqual(getattr(endpoint, "allowed_methods", None), ["POST"])
				return endpoint(**copy.deepcopy(params))
		finally:
			for mod_name in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				del sys.modules[mod_name]
			sys.modules.update(saved)

	def seed_submitted_quotation(self, site: PurchasingTrialSite) -> str:
		rfq_reply = self.call_bridge(
			site,
			"create_request_for_quotation",
			company=COMPANY_ALPHA,
			supplier=SUPPLIER_NAME,
			supplier_email=SUPPLIER_EMAIL,
			schedule_date="2027-01-20",
			items=RFQ_ITEMS,
			operation_key=fresh_key(),
		)
		self.call_bridge(
			site,
			"decide_request_for_quotation",
			request_for_quotation=rfq_reply["name"],
			approved=True,
		)
		sq_reply = self.call_bridge(
			site,
			"create_supplier_quotation_from_rfq",
			request_for_quotation=rfq_reply["name"],
			supplier=SUPPLIER_NAME,
			rates=QUOTED_RATES,
			operation_key=fresh_key(),
		)
		self.call_bridge(
			site,
			"submit_purchasing_document",
			doctype="Supplier Quotation",
			name=sq_reply["name"],
		)
		return sq_reply["name"]


class SupplierQuotationToPurchaseOrderTest(PurchasingTrialCase):
	"""CC-P383-A: converting a Supplier Quotation opens one draft Purchase Order with the same items."""

	def test_supplier_quotation_converts_to_one_purchase_order_draft_with_same_items(self):
		site = PurchasingTrialSite()
		quotation_name = self.seed_submitted_quotation(site)
		order_key = fresh_key()

		first = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			schedule_date="2027-01-25",
			operation_key=order_key,
		)
		second = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			schedule_date="2027-01-25",
			operation_key=order_key,
		)

		orders = site.records("Purchase Order")
		self.assertEqual(len(orders), 1)
		order = orders[0]
		self.assertEqual(first["name"], order["name"])
		self.assertFalse(first["replayed"])
		self.assertEqual(second["name"], order["name"])
		self.assertTrue(second["replayed"])
		self.assertEqual(order["docstatus"], 0)
		self.assertEqual(order["company"], COMPANY_ALPHA)
		self.assertEqual(order["supplier"], SUPPLIER_NAME)
		self.assertIn(("make_purchase_order", quotation_name), site.mapper_calls)

		quotation = site.tables["Supplier Quotation"][quotation_name]
		self.assertEqual(
			[(row["item_code"], row["qty"], row["rate"]) for row in order["items"]],
			[(row["item_code"], row["qty"], row["rate"]) for row in quotation["items"]],
		)
		self.assertEqual(order["grand_total"], quotation["grand_total"])

	def test_unsubmitted_or_other_company_quotation_opens_no_purchase_order(self):
		site = PurchasingTrialSite()
		rfq_reply = self.call_bridge(
			site,
			"create_request_for_quotation",
			company=COMPANY_ALPHA,
			supplier=SUPPLIER_NAME,
			supplier_email=SUPPLIER_EMAIL,
			schedule_date="2027-01-20",
			items=RFQ_ITEMS,
			operation_key=fresh_key(),
		)
		self.call_bridge(
			site,
			"decide_request_for_quotation",
			request_for_quotation=rfq_reply["name"],
			approved=True,
		)
		draft_sq = self.call_bridge(
			site,
			"create_supplier_quotation_from_rfq",
			request_for_quotation=rfq_reply["name"],
			supplier=SUPPLIER_NAME,
			rates=QUOTED_RATES,
			operation_key=fresh_key(),
		)

		from platform_core.sdk.business_documents import BusinessDocumentRequestError

		with self.assertRaises(BusinessDocumentRequestError):
			self.call_bridge(
				site,
				"create_purchase_order_from_quotation",
				supplier_quotation=draft_sq["name"],
				operation_key=fresh_key(),
			)
		self.assertEqual(site.records("Purchase Order"), [])

		self.call_bridge(
			site,
			"submit_purchasing_document",
			doctype="Supplier Quotation",
			name=draft_sq["name"],
		)
		site.user = OTHER_COMPANY_BUYER
		with self.assertRaises(FakePermissionError):
			self.call_bridge(
				site,
				"create_purchase_order_from_quotation",
				supplier_quotation=draft_sq["name"],
				operation_key=fresh_key(),
			)
		self.assertEqual(site.records("Purchase Order"), [])


class PurchaseOrderToPurchaseInvoiceTest(PurchasingTrialCase):
	"""CC-P383-B: Purchase Invoice opens from Purchase Order with equal total and unchanged stock."""

	def test_purchase_invoice_opens_from_order_with_matching_total_and_unchanged_stock(self):
		site = PurchasingTrialSite()
		stock_before = dict(site.stock_bins)
		quotation_name = self.seed_submitted_quotation(site)
		order_reply = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			schedule_date="2027-01-25",
			operation_key=fresh_key(),
		)
		self.call_bridge(
			site,
			"submit_purchasing_document",
			doctype="Purchase Order",
			name=order_reply["name"],
		)

		invoice_key = fresh_key()
		invoice_reply = self.call_bridge(
			site,
			"create_purchase_invoice_from_order",
			purchase_order=order_reply["name"],
			bill_no="TED-2026-044",
			posting_date="2026-12-28",
			due_date="2027-01-28",
			operation_key=invoice_key,
		)
		replayed_invoice = self.call_bridge(
			site,
			"create_purchase_invoice_from_order",
			purchase_order=order_reply["name"],
			bill_no="TED-2026-044",
			posting_date="2026-12-28",
			due_date="2027-01-28",
			operation_key=invoice_key,
		)

		invoices = site.records("Purchase Invoice")
		self.assertEqual(len(invoices), 1)
		self.assertTrue(replayed_invoice["replayed"])
		invoice = invoices[0]
		order = site.tables["Purchase Order"][order_reply["name"]]
		self.assertIn(("make_purchase_invoice", order["name"]), site.mapper_calls)
		self.assertEqual(invoice["docstatus"], 0)
		self.assertEqual(invoice["update_stock"], 0)
		self.assertEqual(invoice["total"], order["total"])
		self.assertEqual(invoice["grand_total"], order["grand_total"])
		self.assertEqual(Decimal(str(invoice["grand_total"])), Decimal("5700.0"))

		# Processing (submitting) the Purchase Invoice still leaves stock untouched and opens no receipt.
		submitted = self.call_bridge(
			site,
			"submit_purchasing_document",
			doctype="Purchase Invoice",
			name=invoice_reply["name"],
		)
		self.assertEqual(submitted["docstatus"], 1)
		self.assertEqual(site.stock_bins, stock_before)
		self.assertEqual(site.records("Stock Ledger Entry"), [])
		self.assertEqual(site.records("Purchase Receipt"), [])
		self.assertEqual(site.records("Stock Entry"), [])


class RequestForQuotationHumanApprovalTest(PurchasingTrialCase):
	"""CC-P383-C: when a Request for Quotation is not approved by a human, no message goes to the supplier."""

	def test_unapproved_or_rejected_request_sends_no_message_to_supplier(self):
		site = PurchasingTrialSite()
		rfq_reply = self.call_bridge(
			site,
			"create_request_for_quotation",
			company=COMPANY_ALPHA,
			supplier=SUPPLIER_NAME,
			supplier_email=SUPPLIER_EMAIL,
			schedule_date="2027-01-20",
			items=RFQ_ITEMS,
			operation_key=fresh_key(),
		)
		self.assertEqual(rfq_reply["status"], "pending_approval")
		self.assertFalse(rfq_reply["email_sent"])
		self.assertEqual(site.sent_emails, [])

		decision = self.call_bridge(
			site,
			"decide_request_for_quotation",
			request_for_quotation=rfq_reply["name"],
			approved=False,
		)
		self.assertFalse(decision["approved"])
		self.assertFalse(decision["email_sent"])
		self.assertEqual(decision["status"], "not_approved")
		self.assertEqual(site.sent_emails, [])
		stored_rfq = site.tables["Request for Quotation"][rfq_reply["name"]]
		self.assertEqual(stored_rfq["docstatus"], 0)
		self.assertEqual(stored_rfq["suppliers"][0]["send_email"], 0)

		from platform_core.sdk.business_documents import BusinessDocumentRequestError

		with self.assertRaises(BusinessDocumentRequestError):
			self.call_bridge(
				site,
				"create_supplier_quotation_from_rfq",
				request_for_quotation=rfq_reply["name"],
				supplier=SUPPLIER_NAME,
				rates=QUOTED_RATES,
				operation_key=fresh_key(),
			)
		self.assertEqual(site.records("Supplier Quotation"), [])

	def test_non_human_or_unauthorized_caller_cannot_approve_or_bypass_rfq(self):
		site = PurchasingTrialSite()
		rfq_reply = self.call_bridge(
			site,
			"create_request_for_quotation",
			company=COMPANY_ALPHA,
			supplier=SUPPLIER_NAME,
			supplier_email=SUPPLIER_EMAIL,
			schedule_date="2027-01-20",
			items=RFQ_ITEMS,
			operation_key=fresh_key(),
		)

		# AI agent session cannot approve sending an RFQ.
		site.yz_agent = True
		with self.assertRaises(FakePermissionError):
			self.call_bridge(
				site,
				"decide_request_for_quotation",
				request_for_quotation=rfq_reply["name"],
				approved=True,
			)
		site.yz_agent = False

		# Bearer / API token header cannot approve sending an RFQ.
		site.request_headers["Authorization"] = f"token {uuid.uuid4().hex}"
		with self.assertRaises(FakePermissionError):
			self.call_bridge(
				site,
				"decide_request_for_quotation",
				request_for_quotation=rfq_reply["name"],
				approved=True,
			)
		site.request_headers.pop("Authorization")

		# Another company's user on the same tenant site cannot approve Company Alpha's RFQ.
		site.user = OTHER_COMPANY_BUYER
		with self.assertRaises(FakePermissionError):
			self.call_bridge(
				site,
				"decide_request_for_quotation",
				request_for_quotation=rfq_reply["name"],
				approved=True,
			)
		site.user = BUYER

		# submit_purchasing_document refuses Request for Quotation so human approval cannot be bypassed.
		from platform_core.sdk.business_documents import BusinessDocumentRequestError

		with self.assertRaises(BusinessDocumentRequestError):
			self.call_bridge(
				site,
				"submit_purchasing_document",
				doctype="Request for Quotation",
				name=rfq_reply["name"],
			)

		self.assertEqual(site.sent_emails, [])
		self.assertEqual(site.tables["Request for Quotation"][rfq_reply["name"]]["docstatus"], 0)

		# When the signed-in human approves, exactly one fake supplier message is recorded.
		approved = self.call_bridge(
			site,
			"decide_request_for_quotation",
			request_for_quotation=rfq_reply["name"],
			approved=True,
		)
		self.assertTrue(approved["approved"])
		self.assertTrue(approved["email_sent"])
		self.assertEqual(len(site.sent_emails), 1)
		self.assertEqual(site.sent_emails[0]["recipient"], SUPPLIER_EMAIL)

		# Replaying human approval does not send a second message.
		approved_again = self.call_bridge(
			site,
			"decide_request_for_quotation",
			request_for_quotation=rfq_reply["name"],
			approved=True,
		)
		self.assertTrue(approved_again["replayed"])
		self.assertEqual(len(site.sent_emails), 1)


class PurchasingArchitectureAndAiContractTest(PurchasingTrialCase):
	"""Core stays clean, AI tools require human proposal approval and flows work without a model."""

	def test_core_imports_no_erpnext_and_bridge_declares_ai_contract(self):
		for path in (CORE_APP / "platform_core" / "sdk").rglob("*.py"):
			tree = ast.parse(path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if isinstance(node, ast.Import):
					for alias in node.names:
						self.assertNotIn(alias.name.split(".")[0], {"erpnext", "erpnext_bridge"})
				elif isinstance(node, ast.ImportFrom) and node.module:
					self.assertNotIn(node.module.split(".")[0], {"erpnext", "erpnext_bridge"})

		hooks_tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		assigned = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in hooks_tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}
		self.assertIn("erpnext_bridge.ai_tools.declarations", assigned["ai_tools"])
		self.assertLessEqual(
			{
				"create_request_for_quotation",
				"decide_request_for_quotation",
				"create_supplier_quotation_from_rfq",
				"create_purchase_order_from_quotation",
				"create_purchase_invoice_from_order",
				"submit_purchasing_document",
			},
			set(assigned["app_module_actions"]),
		)

	def test_idempotency_header_key_reuse_and_missing_erpnext(self):
		from platform_core.sdk.business_documents import (
			BusinessBackendUnavailableError,
			OperationKeyReusedError,
		)

		site = PurchasingTrialSite()
		quotation_name = self.seed_submitted_quotation(site)
		header_key = fresh_key()
		site.request_headers["Idempotency-Key"] = header_key

		first = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			schedule_date="2027-01-25",
		)
		replayed = self.call_bridge(
			site,
			"create_purchase_order_from_quotation",
			supplier_quotation=quotation_name,
			schedule_date="2027-01-25",
		)
		self.assertEqual(first["name"], replayed["name"])
		self.assertTrue(replayed["replayed"])

		with self.assertRaises(OperationKeyReusedError) as conflict:
			self.call_bridge(
				site,
				"create_purchase_order_from_quotation",
				supplier_quotation=quotation_name,
				schedule_date="2027-02-01",
			)
		self.assertEqual(conflict.exception.reason, "operation_key_reused")
		self.assertEqual(conflict.exception.http_status_code, 422)
		self.assertEqual(len(site.records("Purchase Order")), 1)

		site.installed_apps.remove("erpnext")
		site.request_headers["Idempotency-Key"] = fresh_key()
		with self.assertRaises(BusinessBackendUnavailableError) as unavailable:
			self.call_bridge(
				site,
				"create_purchase_order_from_quotation",
				supplier_quotation=quotation_name,
			)
		self.assertEqual(unavailable.exception.reason, "backend_not_installed")
		self.assertEqual(unavailable.exception.http_status_code, 503)

	def test_ai_tool_previews_write_nothing_and_send_no_supplier_email(self):
		site = PurchasingTrialSite()
		rfq_reply = self.call_bridge(
			site,
			"create_request_for_quotation",
			company=COMPANY_ALPHA,
			supplier=SUPPLIER_NAME,
			supplier_email=SUPPLIER_EMAIL,
			schedule_date="2027-01-20",
			items=RFQ_ITEMS,
			operation_key=fresh_key(),
		)
		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kwargs: dict(kwargs)
		fake_pydantic.Field = lambda **kwargs: dict(kwargs)
		with patch.dict(sys.modules, {"frappe": site.frappe_module(), "pydantic": fake_pydantic}):
			ai_tools = importlib.import_module("erpnext_bridge.ai_tools")
			importlib.reload(ai_tools)
			declared = ai_tools.declarations()
			self.assertEqual(len(declared), 4)
			for entry in declared:
				self.assertEqual(entry["kind"], "write")
				self.assertNotEqual(entry["preview"], entry["handler"])
			preview = ai_tools.preview_send_request_for_quotation(rfq_reply["name"])
			self.assertEqual(preview["action"], "submit")
			self.assertEqual(preview["target_name"], rfq_reply["name"])
		self.assertEqual(site.sent_emails, [])
		self.assertEqual(site.tables["Request for Quotation"][rfq_reply["name"]]["docstatus"], 0)


if __name__ == "__main__":
	unittest.main()
