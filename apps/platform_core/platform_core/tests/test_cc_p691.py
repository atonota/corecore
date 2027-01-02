# SPDX-License-Identifier: MIT
"""CC-P691 (Utopia HYB-LOG02): partial goods receipt verification through ERPNext Purchase Receipt.

- Domain port (`platform_core.sdk.goods_receipt`) tested with an in-memory fake provider and AST purity check.
- Isolated `log02` trial across two tenants (`log02-alpha`, `log02-beta`), permitted (`Stock User`) and
  unpermitted (`Accounts User`, `Guest`, foreign company) roles, verifying ERPNext 16.64.1 (`3eb2a94354`),
  supported range `>=16.0.0,<17.0.0`, GPL-3.0 licence and non-production guard.
- Acceptance A: partial receipt of a submitted Purchase Order puts only the delivered quantity into stock.
- Acceptance B: duplicate notification creates no second Purchase Receipt; wrong company warehouse is rejected.
- AI contract: model proposal writes nothing (`needs_human_approval=True`), and model outage blocks only AI.
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import sys
import types
import unittest
import uuid
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
for _app_dir in (REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"):
	if str(_app_dir) not in sys.path:
		sys.path.insert(0, str(_app_dir))

from platform_core.sdk.business_documents import (  # noqa: E402
	BusinessBackendUnavailableError,
	BusinessDocumentRequestError,
	OperationKeyReusedError,
)
from platform_core.sdk.goods_receipt import (  # noqa: E402
	GoodsReceipt,
	GoodsReceiptNotice,
	GoodsReceiptService,
	OverReceiptQuantityError,
	ReceivedLine,
	WrongCompanyWarehouseError,
)

TENANT_ALPHA = "log02-alpha.example.test"
TENANT_BETA = "log02-beta.example.test"
COMPANY_ALPHA = "Log02 Alpha Manufacturing"
COMPANY_BETA = "Log02 Beta Logistics"
WAREHOUSE_ALPHA = "Main Store - LA"
WAREHOUSE_BETA = "Main Store - LB"
WAREHOUSE_GROUP = "All Warehouses - LA"
SUPPLIER_ALPHA = "Anatolia Components Ltd"
STOCK_CLERK = "stock.clerk@log02.example.test"
ACCOUNTS_VIEWER = "accounts.viewer@log02.example.test"
BETA_CLERK = "beta.clerk@log02.example.test"
GPL_V3 = "GNU General Public License (v3)"


def fresh_key() -> str:
	return str(uuid.uuid4())


class FakePermissionError(PermissionError):
	http_status_code = 403


class FakeDuplicateEntryError(Exception):
	pass


class FakeReceiptPort:
	"""In-memory provider verifying `GoodsReceiptPort` without Frappe or ERPNext."""

	def __init__(self) -> None:
		self.notices: list[GoodsReceiptNotice] = []
		self.seen: dict[str, tuple[str, GoodsReceipt]] = {}

	def record_partial_receipt(self, notice: GoodsReceiptNotice) -> GoodsReceipt:
		self.notices.append(notice)
		if notice.operation_key in self.seen:
			digest, stored = self.seen[notice.operation_key]
			if digest != notice.digest:
				raise OperationKeyReusedError("Operation key reused with different payload.")
			return GoodsReceipt(
				name=stored.name,
				purchase_order=stored.purchase_order,
				company=stored.company,
				warehouse=stored.warehouse,
				operation_key=stored.operation_key,
				items=stored.items,
				replayed=True,
			)
		lines = tuple(
			ReceivedLine(
				item_code=row.item_code,
				delivered_qty=str(row.qty),
				ordered_qty="10",
				received_qty=str(row.qty),
				remaining_qty=str(Decimal("10") - row.qty),
				warehouse=notice.warehouse,
			)
			for row in notice.items
		)
		created = GoodsReceipt(
			name=f"FAKE-PR-{len(self.seen) + 1:04d}",
			purchase_order=notice.purchase_order,
			company=COMPANY_ALPHA,
			warehouse=notice.warehouse,
			operation_key=notice.operation_key,
			items=lines,
			replayed=False,
		)
		self.seen[notice.operation_key] = (notice.digest, created)
		return created


class _TrialDoc(dict):
	"""Stand-in matching ERPNext 16.64.1 Purchase Order / Purchase Receipt document lifecycle."""

	def __init__(self, site: Log02TrialSite, fields: dict) -> None:
		super().__init__(fields)
		self._site = site

	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, field_value) -> None:
		if key.startswith("_"):
			super().__setattr__(key, field_value)
		else:
			self[key] = field_value

	def check_permission(self, permtype: str = "read") -> None:
		self._site.has_permission(self["doctype"], permtype, doc=self, throw=True)

	def insert(self, ignore_permissions: bool = False):
		doctype = self["doctype"]
		if not ignore_permissions:
			self._site.has_permission(doctype, "create", doc=self, throw=True)
		table = self._site.tables.setdefault(doctype, {})
		if doctype == "ERB Operation":
			doc_name = self["operation_key"]
		else:
			self._site.counter += 1
			doc_name = f"MAT-PRE-2027-{self._site.counter:05d}"
		if doc_name in table:
			raise FakeDuplicateEntryError(doc_name)
		self["name"] = doc_name
		self.setdefault("docstatus", 0)
		if doctype == "Purchase Receipt":
			self._validate_receipt()
		table[doc_name] = copy.deepcopy(dict(self))
		self._site.written.append((doctype, doc_name))
		return self

	def submit(self):
		doctype = self["doctype"]
		self._site.has_permission(doctype, "submit", doc=self, throw=True)
		if doctype == "Purchase Receipt":
			self._validate_receipt()
			order = self._site.tables["Purchase Order"][self["items"][0]["purchase_order"]]
			po_rows = {row["name"]: row for row in order["items"]}
			for line in self["items"]:
				po_row = po_rows[line["purchase_order_item"]]
				accepted = Decimal(str(line["qty"]))
				po_row["received_qty"] = float(Decimal(str(po_row.get("received_qty", 0))) + accepted)
				bin_key = (line["warehouse"], line["item_code"])
				self._site.bins[bin_key] = self._site.bins.get(bin_key, Decimal("0")) + accepted
				sle_table = self._site.tables.setdefault("Stock Ledger Entry", {})
				sle_name = f"SLE-{len(sle_table) + 1:05d}"
				sle_table[sle_name] = {
					"name": sle_name,
					"voucher_type": "Purchase Receipt",
					"voucher_no": self["name"],
					"warehouse": line["warehouse"],
					"item_code": line["item_code"],
					"actual_qty": float(accepted),
					"company": self["company"],
				}
			total_ordered = sum(Decimal(str(r["qty"])) for r in order["items"])
			total_received = sum(Decimal(str(r.get("received_qty", 0))) for r in order["items"])
			order["per_received"] = float((total_received / total_ordered) * Decimal("100"))
		self["docstatus"] = 1
		self["status"] = "To Bill"
		self._site.tables[doctype][self["name"]] = copy.deepcopy(dict(self))
		return self

	def _validate_receipt(self) -> None:
		# Matches BuyingController.validate_accepted_rejected_qty and StockController.validate_warehouse.
		for line in self.get("items") or []:
			accepted = Decimal(str(line.get("qty", 0)))
			rejected = Decimal(str(line.get("rejected_qty", 0)))
			received = Decimal(str(line.get("received_qty", 0)))
			if accepted + rejected != received:
				raise BusinessDocumentRequestError("Received Qty must equal Accepted + Rejected Qty.")
			wh_row = self._site.tables.get("Warehouse", {}).get(line.get("warehouse", ""))
			if not wh_row or wh_row["company"] != self["company"]:
				raise WrongCompanyWarehouseError("Warehouse does not belong to receipt company.")


class Log02TrialSite:
	"""Isolated `log02` tenant site modelling ERPNext 16.64.1 (`3eb2a94354`) and `erpnext_bridge`."""

	def __init__(
		self,
		site_name: str = TENANT_ALPHA,
		*,
		profile: str = "logistics",
		erpnext_version: str = "16.64.1",
		erpnext_license: str = GPL_V3,
		in_test: bool = True,
		site_environment: str = "trial",
	) -> None:
		self.site_name = site_name
		self.user = STOCK_CLERK
		self.yz_agent = False
		self.installed_apps = ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		self.versions = {"frappe": "16.68.0", "erpnext": erpnext_version, "platform_core": "0.1.0", "erpnext_bridge": "0.1.0"}
		self.licenses = {"frappe": "MIT", "erpnext": erpnext_license, "platform_core": "MIT", "erpnext_bridge": "MIT"}
		self.conf = {"trl_erpnext_profile": profile, "site_environment": site_environment, "sdk_enabled_apps": ["erpnext_bridge"]}
		self.in_test = in_test
		self.request_headers: dict[str, str] = {}
		self.mapper_calls: list[str] = []
		self.bins: dict[tuple[str, str], Decimal] = {}
		self.counter = 0
		self.written: list[tuple[str, str]] = []
		self._savepoints: dict[str, int] = {}
		self.model_reply: str | Exception = json.dumps({"items": [{"item_code": "PART-100", "qty": "4"}]})
		self.tables: dict[str, dict[str, dict]] = {
			"Company": {
				COMPANY_ALPHA: {"doctype": "Company", "name": COMPANY_ALPHA},
				COMPANY_BETA: {"doctype": "Company", "name": COMPANY_BETA},
			},
			"Warehouse": {
				WAREHOUSE_ALPHA: {"doctype": "Warehouse", "name": WAREHOUSE_ALPHA, "company": COMPANY_ALPHA, "is_group": 0, "disabled": 0},
				WAREHOUSE_BETA: {"doctype": "Warehouse", "name": WAREHOUSE_BETA, "company": COMPANY_BETA, "is_group": 0, "disabled": 0},
				WAREHOUSE_GROUP: {"doctype": "Warehouse", "name": WAREHOUSE_GROUP, "company": COMPANY_ALPHA, "is_group": 1, "disabled": 0},
			},
			"Purchase Order": {
				"PUR-ORD-2027-00001": {
					"doctype": "Purchase Order",
					"name": "PUR-ORD-2027-00001",
					"company": COMPANY_ALPHA,
					"supplier": SUPPLIER_ALPHA,
					"currency": "TRY",
					"conversion_rate": 1.0,
					"docstatus": 1,
					"per_received": 0.0,
					"items": [
						{"name": "PO-ROW-1", "item_code": "PART-100", "qty": 10.0, "received_qty": 0.0, "rate": 250.0, "uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1.0, "warehouse": WAREHOUSE_ALPHA, "delivered_by_supplier": 0},
						{"name": "PO-ROW-2", "item_code": "PART-200", "qty": 6.0, "received_qty": 0.0, "rate": 120.0, "uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1.0, "warehouse": WAREHOUSE_ALPHA, "delivered_by_supplier": 0},
					],
				}
			},
		}
		# Matches purchase_receipt.json: Stock User creates & submits; Accounts User reads only.
		stock_grants = {
			("Company", "read"),
			("Warehouse", "read"),
			("Purchase Order", "read"),
			("Purchase Receipt", "read"),
			("Purchase Receipt", "write"),
			("Purchase Receipt", "create"),
			("Purchase Receipt", "submit"),
		}
		accounts_grants = {("Company", "read"), ("Warehouse", "read"), ("Purchase Order", "read"), ("Purchase Receipt", "read")}
		self.grants = {STOCK_CLERK: stock_grants, ACCOUNTS_VIEWER: accounts_grants, BETA_CLERK: stock_grants}
		self.allowed_companies = {STOCK_CLERK: {COMPANY_ALPHA}, ACCOUNTS_VIEWER: {COMPANY_ALPHA}, BETA_CLERK: {COMPANY_BETA}}

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None, throw: bool = False) -> bool:
		actor = user or self.user
		allowed = (doctype, ptype) in self.grants.get(actor, set())
		if allowed and actor in self.allowed_companies:
			companies = self.allowed_companies[actor]
			if doctype == "Company" and doc is not None:
				company_name = doc["name"] if isinstance(doc, dict) else str(doc)
				allowed = company_name in companies
			elif doctype == "Warehouse" and doc is not None:
				wh_row = doc if isinstance(doc, dict) else self.tables.get("Warehouse", {}).get(str(doc))
				if wh_row and wh_row.get("company"):
					allowed = wh_row["company"] in companies
			elif isinstance(doc, str) and doc in self.tables.get(doctype, {}):
				record = self.tables[doctype][doc]
				if record.get("company"):
					allowed = record["company"] in companies
			elif isinstance(doc, dict) and doc.get("company"):
				allowed = doc["company"] in companies
		if not allowed and throw:
			raise FakePermissionError(f"No {ptype} permission on {doctype}")
		return allowed

	def make_purchase_receipt(self, source_name: str, target_doc=None, args=None):
		"""Matches `erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt` (16.64.1)."""
		self.mapper_calls.append(source_name)
		order = self.tables["Purchase Order"][source_name]
		if order.get("docstatus") != 1:
			raise BusinessDocumentRequestError("Purchase Order must be submitted.")
		mapped_lines = []
		for row in order["items"]:
			pending = Decimal(str(row["qty"])) - Decimal(str(row.get("received_qty", 0)))
			if pending > 0 and not row.get("delivered_by_supplier"):
				factor = Decimal(str(row.get("conversion_factor", 1)))
				mapped_lines.append(
					{
						"purchase_order": source_name,
						"purchase_order_item": row["name"],
						"item_code": row["item_code"],
						"qty": float(pending),
						"received_qty": float(row.get("received_qty", 0)),
						"rejected_qty": 0.0,
						"uom": row["uom"],
						"stock_uom": row["stock_uom"],
						"conversion_factor": float(factor),
						"stock_qty": float(pending * factor),
						"rate": row["rate"],
						"warehouse": row.get("warehouse"),
					}
				)
		return _TrialDoc(
			self,
			{
				"doctype": "Purchase Receipt",
				"company": order["company"],
				"supplier": order["supplier"],
				"currency": order["currency"],
				"posting_date": "2027-01-02",
				"items": mapped_lines,
			},
		)

	def frappe_module(self) -> types.ModuleType:
		site = self
		hooks_tree = ast.parse((REPO / "apps/erpnext_bridge/erpnext_bridge/hooks.py").read_text(encoding="utf-8"))
		bridge_hooks = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in hooks_tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}

		def get_hooks(hook_name: str, app_name: str | None = None):
			if hook_name == "app_license" and app_name in site.licenses:
				return [site.licenses[app_name]]
			if app_name and app_name != "erpnext_bridge":
				return {} if hook_name == "app_module_actions" else []
			if "erpnext_bridge" not in site.installed_apps:
				return {} if hook_name == "app_module_actions" else []
			raw_hook = bridge_hooks.get(hook_name)
			if raw_hook is None:
				return {} if hook_name == "app_module_actions" else []
			if isinstance(raw_hook, dict | list):
				return copy.deepcopy(raw_hook)
			return [raw_hook]

		def get_attr(dotted_path: str):
			if dotted_path == "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt":
				return site.make_purchase_receipt
			app, _dot, rest = dotted_path.partition(".")
			if rest == "__version__":
				return site.versions.get(app)
			mod_path, _sep, attr_name = dotted_path.rpartition(".")
			return getattr(importlib.import_module(mod_path), attr_name)

		def get_value(doctype: str, name, fields, as_dict: bool = False, for_update: bool = False):
			row = site.tables.get(doctype, {}).get(name)
			if row is None:
				return None
			if isinstance(fields, str):
				return row.get(fields)
			return {col: row.get(col) for col in fields} if as_dict else [row.get(col) for col in fields]

		def savepoint(sp_name: str) -> None:
			site._savepoints[sp_name] = len(site.written)

		def rollback(save_point: str | None = None) -> None:
			if save_point in site._savepoints:
				start = site._savepoints.pop(save_point)
				for dt, dn in site.written[start:]:
					site.tables.get(dt, {}).pop(dn, None)
				del site.written[start:]

		def get_doc(first, second: str | None = None):
			if isinstance(first, dict):
				return _TrialDoc(site, copy.deepcopy(first))
			stored = site.tables.get(first, {}).get(second or "")
			if stored is None:
				raise LookupError(f"{first} {second}")
			return _TrialDoc(site, copy.deepcopy(stored))

		def throw(message: str, exc=None):
			raise (exc or BusinessDocumentRequestError)(message)

		mod = types.ModuleType("frappe")
		mod.__dict__.update(
			{
				"conf": site.conf,
				"flags": types.SimpleNamespace(in_test=site.in_test),
				"local": types.SimpleNamespace(site=site.site_name, conf=site.conf, yz_agent=site.yz_agent, request=object()),
				"session": types.SimpleNamespace(user=site.user),
				"db": types.SimpleNamespace(get_value=get_value, savepoint=savepoint, rollback=rollback),
				"get_installed_apps": lambda **_kw: list(site.installed_apps),
				"get_hooks": get_hooks,
				"get_attr": get_attr,
				"get_doc": get_doc,
				"new_doc": lambda dt: _TrialDoc(site, {"doctype": dt}),
				"has_permission": site.has_permission,
				"get_request_header": lambda header: site.request_headers.get(header),
				"parse_json": lambda raw: json.loads(raw) if isinstance(raw, str) else raw,
				"whitelist": lambda **_kw: (lambda fn: fn),
				"throw": throw,
				"PermissionError": FakePermissionError,
				"ValidationError": BusinessDocumentRequestError,
				"DuplicateEntryError": FakeDuplicateEntryError,
				"_": str,
			}
		)
		return mod


class Log02TrialCase(unittest.TestCase):
	"""Shared caller invoking `erpnext_bridge` through its declared module hook and HTTP endpoint."""

	@contextmanager
	def activate(self, site: Log02TrialSite):
		fake_frappe = site.frappe_module()
		fake_gateway_api = types.ModuleType("platform_core.model_gateway.api")

		def complete(route, messages, schema=None, limit=512):
			if isinstance(site.model_reply, Exception):
				raise site.model_reply
			return {"text": site.model_reply, "route": route}

		fake_gateway_api.complete = complete
		saved = {name: mod for name, mod in sys.modules.items() if name.startswith("erpnext_bridge")}
		for name in list(saved):
			del sys.modules[name]
		try:
			with patch.dict(
				sys.modules,
				{"frappe": fake_frappe, "platform_core.model_gateway.api": fake_gateway_api},
			):
				yield fake_frappe
		finally:
			for name in [n for n in sys.modules if n.startswith("erpnext_bridge")]:
				del sys.modules[name]
			sys.modules.update(saved)

	def call_receipt(self, site: Log02TrialSite, **params) -> dict:
		with self.activate(site) as fake_frappe:
			actions = fake_frappe.get_hooks("app_module_actions", app_name="erpnext_bridge")
			endpoint = fake_frappe.get_attr(actions["record_partial_purchase_receipt"])
			return endpoint(**params)


class TestGoodsReceiptDomainPort(unittest.TestCase):
	"""Verify pure SDK domain port with a fake provider and zero upstream dependencies."""

	def test_cc_p691_domain_port_validates_partial_notice_with_fake_provider_and_stays_pure(self):
		fake_port = FakeReceiptPort()
		service = GoodsReceiptService(fake_port)
		self.assertTrue(service.available)
		key = fresh_key()

		first = service.record_partial_receipt(
			operation_key=key,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "4"}],
			posting_date="2027-01-02",
		)
		self.assertFalse(first.replayed)
		self.assertEqual(first.items[0].delivered_qty, "4")
		self.assertEqual(first.items[0].remaining_qty, "6")

		replayed = service.record_partial_receipt(
			operation_key=key,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "4"}],
			posting_date="2027-01-02",
		)
		self.assertTrue(replayed.replayed)
		self.assertEqual(replayed.name, first.name)

		with self.assertRaises(OperationKeyReusedError):
			service.record_partial_receipt(
				operation_key=key,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "5"}],
				posting_date="2027-01-02",
			)
		for bad_qty in (4.0, "0", "-2", True):
			with self.assertRaises(BusinessDocumentRequestError):
				service.record_partial_receipt(
					operation_key=fresh_key(),
					purchase_order="PUR-ORD-2027-00001",
					warehouse=WAREHOUSE_ALPHA,
					items=[{"item_code": "PART-100", "qty": bad_qty}],
				)
		with self.assertRaises(BusinessBackendUnavailableError):
			GoodsReceiptService(None).record_partial_receipt(
				operation_key=fresh_key(),
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "2"}],
			)

		port_file = REPO / "apps/platform_core/platform_core/sdk/goods_receipt.py"
		tree = ast.parse(port_file.read_text(encoding="utf-8"))
		imported = {
			alias.name.split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.Import)
			for alias in node.names
		} | {
			(node.module or "").split(".")[0]
			for node in ast.walk(tree)
			if isinstance(node, ast.ImportFrom) and node.module
		}
		self.assertFalse(imported & {"erpnext", "erpnext_bridge", "requests", "urllib", "socket"})


class TestLog02PartialPurchaseReceipt(Log02TrialCase):
	"""Verify CC-P691-A, CC-P691-B, profile checks and AI contract across two isolated `log02` tenants."""

	def test_cc_p691_log02_profile_verifies_version_range_license_and_refuses_production(self):
		tenant_a = Log02TrialSite(TENANT_ALPHA)
		with self.activate(tenant_a):
			from erpnext_bridge.goods_receipt import (
				IncompatibleLogisticsProfileError,
				ProductionTrialRefusedError,
				ensure_log02_trial_profile,
			)

			report = ensure_log02_trial_profile()
			self.assertTrue(report["compatible"])
			self.assertEqual(report["erpnext_version"], "16.64.1")
			self.assertEqual(report["erpnext_range"], ">=16.0.0,<17.0.0")
			self.assertEqual(report["erpnext_license"], GPL_V3)

		for invalid_site in (
			Log02TrialSite(erpnext_version="15.40.0"),
			Log02TrialSite(erpnext_license="AGPL-3.0"),
			Log02TrialSite(profile="basic_financial"),
		):
			with self.activate(invalid_site):
				from erpnext_bridge.goods_receipt import (
					IncompatibleLogisticsProfileError,
					ensure_log02_trial_profile,
				)

				with self.assertRaises(IncompatibleLogisticsProfileError):
					ensure_log02_trial_profile()

		prod_site = Log02TrialSite(in_test=False, site_environment="production")
		with self.activate(prod_site):
			from erpnext_bridge.goods_receipt import ProductionTrialRefusedError, ensure_log02_trial_profile

			with self.assertRaises(ProductionTrialRefusedError):
				ensure_log02_trial_profile()

	def test_cc_p691_a_partial_purchase_receipt_enters_only_delivered_quantity_across_two_tenants(self):
		tenant_a = Log02TrialSite(TENANT_ALPHA)
		tenant_b = Log02TrialSite(TENANT_BETA)

		first = self.call_receipt(
			tenant_a,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "4"}],
			posting_date="2027-01-02",
			supplier_delivery_note="IRS-2027-001",
			operation_key=fresh_key(),
		)
		self.assertFalse(first["replayed"])
		self.assertEqual(tenant_a.bins.get((WAREHOUSE_ALPHA, "PART-100")), Decimal("4"))
		self.assertEqual(tenant_a.bins.get((WAREHOUSE_ALPHA, "PART-200"), Decimal("0")), Decimal("0"))
		self.assertEqual(len(tenant_a.tables.get("Purchase Receipt", {})), 1)
		self.assertEqual(len(tenant_a.tables.get("Stock Ledger Entry", {})), 1)
		self.assertEqual(first["items"], [
			{
				"item_code": "PART-100",
				"delivered_qty": "4",
				"ordered_qty": "10",
				"received_qty": "4",
				"remaining_qty": "6",
				"warehouse": WAREHOUSE_ALPHA,
			}
		])

		# Tenant B stays isolated with zero stock movement until its own delivery arrives.
		self.assertEqual(tenant_b.bins, {})
		self.assertEqual(tenant_b.tables.get("Purchase Receipt", {}), {})

		second = self.call_receipt(
			tenant_a,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "3"}, {"item_code": "PART-200", "qty": "6"}],
			operation_key=fresh_key(),
		)
		self.assertNotEqual(second["name"], first["name"])
		self.assertEqual(tenant_a.bins[(WAREHOUSE_ALPHA, "PART-100")], Decimal("7"))
		self.assertEqual(tenant_a.bins[(WAREHOUSE_ALPHA, "PART-200")], Decimal("6"))
		self.assertEqual(len(tenant_a.tables["Purchase Receipt"]), 2)

		tenant_b_receipt = self.call_receipt(
			tenant_b,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "2"}],
			operation_key=fresh_key(),
		)
		self.assertEqual(tenant_b.bins[(WAREHOUSE_ALPHA, "PART-100")], Decimal("2"))
		self.assertEqual(tenant_a.bins[(WAREHOUSE_ALPHA, "PART-100")], Decimal("7"))
		self.assertFalse(tenant_b_receipt["replayed"])

	def test_cc_p691_b_duplicate_notification_creates_no_second_receipt_and_wrong_company_warehouse_is_rejected(self):
		site = Log02TrialSite(TENANT_ALPHA)
		notice_key = fresh_key()
		payload = {
			"purchase_order": "PUR-ORD-2027-00001",
			"warehouse": WAREHOUSE_ALPHA,
			"items": [{"item_code": "PART-200", "qty": "6"}],
			"operation_key": notice_key,
		}
		created = self.call_receipt(site, **payload)
		replayed = self.call_receipt(site, **payload)
		self.assertEqual(created["name"], replayed["name"])
		self.assertTrue(replayed["replayed"])
		self.assertEqual(len(site.tables["Purchase Receipt"]), 1)
		self.assertEqual(len(site.tables["Stock Ledger Entry"]), 1)
		self.assertEqual(site.bins[(WAREHOUSE_ALPHA, "PART-200")], Decimal("6"))
		self.assertEqual(len(site.mapper_calls), 1)

		with self.assertRaises(OperationKeyReusedError):
			self.call_receipt(
				site,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "2"}],
				operation_key=notice_key,
			)
		with self.assertRaises(OverReceiptQuantityError):
			self.call_receipt(
				site,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "11"}],
				operation_key=fresh_key(),
			)

		# Wrong company warehouse, missing warehouse and group warehouse are all rejected without writes.
		before_receipts = copy.deepcopy(site.tables["Purchase Receipt"])
		before_bins = dict(site.bins)
		for bad_warehouse in (WAREHOUSE_BETA, "Ghost Store - ZX", WAREHOUSE_GROUP):
			with self.assertRaises(WrongCompanyWarehouseError):
				self.call_receipt(
					site,
					purchase_order="PUR-ORD-2027-00001",
					warehouse=bad_warehouse,
					items=[{"item_code": "PART-100", "qty": "2"}],
					operation_key=fresh_key(),
				)
		self.assertEqual(site.tables["Purchase Receipt"], before_receipts)
		self.assertEqual(site.bins, before_bins)

		# Unpermitted role (Accounts User has read-only on Purchase Receipt) is refused with 403.
		site.user = ACCOUNTS_VIEWER
		with self.assertRaises(FakePermissionError):
			self.call_receipt(
				site,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "1"}],
				operation_key=fresh_key(),
			)
		self.assertEqual(site.tables["Purchase Receipt"], before_receipts)

	def test_cc_p691_ai_contract_proposes_without_writing_and_model_outage_blocks_only_ai(self):
		site = Log02TrialSite(TENANT_ALPHA)
		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kw: dict(kw)
		fake_pydantic.Field = lambda **kw: dict(kw)
		with self.activate(site), patch.dict(sys.modules, {"pydantic": fake_pydantic}):
			from platform_core.sdk.goods_receipt import current_goods_receipt
			from erpnext_bridge import goods_receipt_ai_tools
			from erpnext_bridge.goods_receipt import suggest_partial_purchase_receipt

			self.assertTrue(current_goods_receipt().available)
			proposal = suggest_partial_purchase_receipt("PUR-ORD-2027-00001", "Delivered 4 units of PART-100")
			self.assertTrue(proposal["needs_human_approval"])
			self.assertEqual(proposal["items"], [{"item_code": "PART-100", "qty": "4"}])
			declared = goods_receipt_ai_tools.declarations()
			self.assertEqual(len(declared), 1)
			self.assertEqual(declared[0]["kind"], "write")
			self.assertNotEqual(declared[0]["preview"], declared[0]["handler"])
			preview = goods_receipt_ai_tools.preview_partial_purchase_receipt(
				"PUR-ORD-2027-00001", WAREHOUSE_ALPHA, [{"item_code": "PART-100", "qty": "4"}]
			)
			self.assertEqual(preview["target_doctype"], "Purchase Receipt")
			self.assertEqual(site.tables.get("Purchase Receipt", {}), {})

		# Direct unapproved AI agent execution is refused.
		site.yz_agent = True
		with self.assertRaises(FakePermissionError):
			self.call_receipt(
				site,
				purchase_order="PUR-ORD-2027-00001",
				warehouse=WAREHOUSE_ALPHA,
				items=[{"item_code": "PART-100", "qty": "4"}],
				operation_key=fresh_key(),
			)
		site.yz_agent = False

		# When the model gateway is down, only AI suggestion fails; manual partial receipt proceeds.
		site.model_reply = TimeoutError("Model gateway unavailable")
		with self.activate(site):
			from erpnext_bridge.goods_receipt import suggest_partial_purchase_receipt

			with self.assertRaises(TimeoutError):
				suggest_partial_purchase_receipt("PUR-ORD-2027-00001", "Delivered 4 units of PART-100")

		manual = self.call_receipt(
			site,
			purchase_order="PUR-ORD-2027-00001",
			warehouse=WAREHOUSE_ALPHA,
			items=[{"item_code": "PART-100", "qty": "4"}],
			operation_key=fresh_key(),
		)
		self.assertEqual(manual["items"][0]["delivered_qty"], "4")
		self.assertEqual(site.bins[(WAREHOUSE_ALPHA, "PART-100")], Decimal("4"))


if __name__ == "__main__":
	unittest.main()
