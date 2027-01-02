# SPDX-License-Identifier: MIT
"""CC-P698 (Utopia HYB-LOG03): present Pick List with real warehouse, batch and serial traces.

Expected behaviour from task CC-P698:
- Trial `log03` verifies installed Frappe, ERPNext, SDK and bridge versions, supported ranges and
  open-source licences across two isolated tenants with permitted and unpermitted roles, and refuses
  installation on production sites.
- CC-P698-A: map real `Warehouse`, `Batch` and `Serial No` sources for each `Pick List` row,
  covering both direct serial/batch fields and `Serial and Batch Bundle` rows.
- CC-P698-B: refuse Pick List completion when any serial number or bundle belongs to another
  warehouse (including the upstream `Serial and Batch Bundle` gap in `pick_list.py` lines 269, 539).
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
CORE_APP, BRIDGE_APP = REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

from platform_core.sdk.business_documents import BusinessDocumentRequestError  # noqa: E402

from erpnext_bridge import pick_list_port  # noqa: E402
from erpnext_bridge.pick_list import (  # noqa: E402
	IncompatibleLogisticsProfileError,
	ProductionTrialRefusedError,
	ensure_log03_trial_ready,
	verify_log03_profile,
)
from erpnext_bridge.pick_list_port import (  # noqa: E402
	BatchTrace,
	PickLineRecord,
	PickListRecord,
	SerialTrace,
	SerialWarehouseMismatchError,
	StalePickListVersionError,
	WarehouseTrace,
	complete_pick_list as domain_complete,
	trace_pick_list as domain_trace,
)

GPL = "GNU General Public License (v3)"
CSRF_TOKEN = uuid.uuid4().hex
STOCK_DOCTYPES = ("Company", "Item", "Warehouse", "Batch", "Serial No", "Serial and Batch Bundle", "Pick List")


class FakePermissionError(PermissionError):
	http_status_code = 403


class FakeValidationError(ValueError):
	http_status_code = 417


class FakeDoesNotExistError(LookupError):
	http_status_code = 404


class FakeTimestampMismatchError(RuntimeError):
	http_status_code = 409


class FakePickListPort:
	"""In-memory fake provider exercising the pure domain port without Frappe or ERPNext."""

	def __init__(self, record: PickListRecord, warehouses: dict, batches: dict, serials: dict) -> None:
		self.record = record
		self.warehouses = dict(warehouses)
		self.batches = dict(batches)
		self.serials = dict(serials)
		self.submitted: list[tuple[str, str]] = []

	def load_pick_list(self, name: str) -> PickListRecord:
		if name != self.record.name:
			raise KeyError(name)
		return self.record

	def load_warehouses(self, names: tuple[str, ...]) -> dict[str, WarehouseTrace]:
		return {name: self.warehouses[name] for name in names if name in self.warehouses}

	def load_batches(self, names: tuple[str, ...]) -> dict[str, BatchTrace]:
		return {name: self.batches[name] for name in names if name in self.batches}

	def load_serials(self, names: tuple[str, ...]) -> dict[str, SerialTrace]:
		return {name: self.serials[name] for name in names if name in self.serials}

	def submit_pick_list(self, name: str, expected_version: str) -> PickListRecord:
		self.submitted.append((name, expected_version))
		self.record = dataclasses_replace_submitted(self.record)
		return self.record


def dataclasses_replace_submitted(record: PickListRecord) -> PickListRecord:
	return PickListRecord(
		name=record.name,
		company=record.company,
		purpose=record.purpose,
		status="Open",
		docstatus=1,
		version=str(int(record.version) + 1),
		scan_mode=record.scan_mode,
		lines=record.lines,
	)


class TrialDoc:
	"""In-memory Frappe document stand-in mimicking ERPNext Pick List submission rules."""

	def __init__(self, site: Log03TrialSite, doctype: str, fields: dict) -> None:
		self._site = site
		self.doctype = doctype
		self._fields = fields

	def get(self, key: str, default: object = None) -> object:
		if key == "locations" and isinstance(self._fields.get("locations"), list):
			return [TrialDoc(self._site, "Pick List Item", row) for row in self._fields["locations"]]
		if key == "entries" and isinstance(self._fields.get("entries"), list):
			return [TrialDoc(self._site, "Serial and Batch Entry", row) for row in self._fields["entries"]]
		return self._fields.get(key, default)

	def __getattr__(self, key: str):
		if key.startswith("_") or key not in self._fields:
			raise AttributeError(key)
		return self.get(key)

	def check_permission(self, ptype: str = "read") -> None:
		self._site.has_permission(self.doctype, ptype, doc=self, throw=True)

	def submit(self) -> None:
		self.check_permission("submit")
		# Reproduce ERPNext PickList.on_submit (pick_list.py:269,539): direct serial_no checks row
		# warehouse, whereas Serial and Batch Bundle only checks bundle.warehouse unless guarded.
		for row in self._fields.get("locations", ()):
			bundle_id = row.get("serial_and_batch_bundle")
			if bundle_id:
				bundle = self._site.tables["Serial and Batch Bundle"][bundle_id]
				bundle["docstatus"] = 1
		self._fields["docstatus"] = 1
		self._fields["status"] = "Open"
		self._fields["modified"] = str(int(str(self._fields.get("modified", "1"))) + 1)


class Log03TrialSite:
	"""One isolated tenant site on the `log03` logistics trial profile."""

	def __init__(
		self,
		host: str,
		company: str,
		*,
		profile: str = "logistics",
		frappe_version: str = "16.68.0",
		erpnext_version: str = "16.6.0",
		erpnext_license: str = GPL,
		site_environment: str = "trial",
		in_test: bool = True,
	) -> None:
		self.host = host
		self.company = company
		self.other_company = f"{company} Sister"
		self.frappe_version = frappe_version
		self.versions = {"frappe": frappe_version, "erpnext": erpnext_version, "platform_core": "0.1.0", "erpnext_bridge": "0.1.0"}
		self.licenses = {"frappe": "MIT", "erpnext": erpnext_license, "platform_core": "MIT", "erpnext_bridge": "MIT"}
		self.conf: dict[str, object] = {
			"site_environment": site_environment,
			"trl_erpnext_profile": profile,
			"sdk_enabled_apps": ["erpnext_bridge"],
		}
		self.in_test = in_test
		self.stock_user = f"stock.user@{host}"
		self.unpermitted_user = f"accounts.user@{host}"
		self.other_company_user = f"sister.stock@{host}"
		self.user = self.stock_user
		self.method = "GET"
		self.csrf_token = CSRF_TOKEN
		self.auth_header: str | None = None
		self.yz_agent = False
		self.roles = {
			self.stock_user: {"Stock User"},
			self.unpermitted_user: {"Accounts User"},
			self.other_company_user: {"Stock User"},
			"Guest": set(),
		}
		self.allowed_companies = {
			self.stock_user: {company},
			self.unpermitted_user: {company},
			self.other_company_user: {self.other_company},
		}
		wh_north, wh_south = f"WH-NORTH - {host}", f"WH-SOUTH - {host}"
		self.wh_north, self.wh_south = wh_north, wh_south
		self.tables: dict[str, dict[str, dict]] = {
			"Company": {
				company: {"name": company, "company_name": company},
				self.other_company: {"name": self.other_company, "company_name": self.other_company},
			},
			"Item": {
				"ITEM-SER-01": {"name": "ITEM-SER-01", "item_code": "ITEM-SER-01", "has_serial_no": 1, "has_batch_no": 1},
				"ITEM-BND-02": {"name": "ITEM-BND-02", "item_code": "ITEM-BND-02", "has_serial_no": 1, "has_batch_no": 1},
			},
			"Warehouse": {
				wh_north: {"name": wh_north, "warehouse_name": "North Hub", "company": company, "is_group": 0, "is_rejected_warehouse": 0},
				wh_south: {"name": wh_south, "warehouse_name": "South Hub", "company": company, "is_group": 0, "is_rejected_warehouse": 0},
			},
			"Batch": {
				"BATCH-N1": {"name": "BATCH-N1", "batch_id": "BATCH-N1", "item": "ITEM-SER-01", "expiry_date": "2028-06-30", "disabled": 0},
				"BATCH-N2": {"name": "BATCH-N2", "batch_id": "BATCH-N2", "item": "ITEM-BND-02", "expiry_date": "2028-09-30", "disabled": 0},
			},
			"Serial No": {
				"SN-N1": {"name": "SN-N1", "serial_no": "SN-N1", "item_code": "ITEM-SER-01", "warehouse": wh_north, "company": company, "batch_no": "BATCH-N1", "status": "Active"},
				"SN-N2": {"name": "SN-N2", "serial_no": "SN-N2", "item_code": "ITEM-BND-02", "warehouse": wh_north, "company": company, "batch_no": "BATCH-N2", "status": "Active"},
				"SN-S9": {"name": "SN-S9", "serial_no": "SN-S9", "item_code": "ITEM-BND-02", "warehouse": wh_south, "company": company, "batch_no": "BATCH-N2", "status": "Active"},
				"SN-S8": {"name": "SN-S8", "serial_no": "SN-S8", "item_code": "ITEM-SER-01", "warehouse": wh_south, "company": company, "batch_no": "BATCH-N1", "status": "Active"},
			},
			"Serial and Batch Bundle": {
				"SABB-NORTH-1": {
					"name": "SABB-NORTH-1",
					"company": company,
					"item_code": "ITEM-BND-02",
					"warehouse": wh_north,
					"type_of_transaction": "Outward",
					"docstatus": 0,
					"entries": [{"serial_no": "SN-N2", "batch_no": "BATCH-N2", "warehouse": wh_north, "qty": -1.0}],
				},
				"SABB-SOUTH-9": {
					"name": "SABB-SOUTH-9",
					"company": company,
					"item_code": "ITEM-BND-02",
					"warehouse": wh_south,
					"type_of_transaction": "Outward",
					"docstatus": 0,
					"entries": [{"serial_no": "SN-S9", "batch_no": "BATCH-N2", "warehouse": wh_south, "qty": -1.0}],
				},
			},
			"Pick List": {
				"STO-PICK-0001": {
					"name": "STO-PICK-0001",
					"company": company,
					"purpose": "Delivery",
					"status": "Draft",
					"docstatus": 0,
					"scan_mode": 0,
					"modified": "1",
					"locations": [
						{
							"name": "PLI-1",
							"idx": 1,
							"item_code": "ITEM-SER-01",
							"warehouse": wh_north,
							"qty": 1.0,
							"stock_qty": 1.0,
							"picked_qty": 1.0,
							"uom": "Nos",
							"stock_uom": "Nos",
							"use_serial_batch_fields": 1,
							"batch_no": "BATCH-N1",
							"serial_no": "SN-N1",
							"serial_and_batch_bundle": None,
						},
						{
							"name": "PLI-2",
							"idx": 2,
							"item_code": "ITEM-BND-02",
							"warehouse": wh_north,
							"qty": 1.0,
							"stock_qty": 1.0,
							"picked_qty": 1.0,
							"uom": "Nos",
							"stock_uom": "Nos",
							"use_serial_batch_fields": 0,
							"batch_no": None,
							"serial_no": None,
							"serial_and_batch_bundle": "SABB-NORTH-1",
						},
					],
				},
			},
		}

	def has_permission(self, doctype: str, ptype: str = "read", doc: object = None, throw: bool = False, **_kw) -> bool:
		if self.user in ("", "Guest"):
			allowed = False
		elif self.conf.get("trl_erpnext_profile") == "basic_financial" and doctype in {"Warehouse", "Batch", "Serial No", "Serial and Batch Bundle", "Pick List"}:
			allowed = False
		elif doctype == "Company":
			target_company = doc if isinstance(doc, str) else (doc.get("name") if hasattr(doc, "get") else None)
			allowed = bool(self.roles.get(self.user)) and (
				target_company is None or target_company in self.allowed_companies.get(self.user, set())
			)
		elif doctype in STOCK_DOCTYPES:
			has_role = bool(self.roles.get(self.user, set()) & {"Stock User", "Stock Manager"})
			doc_company = doc.get("company") if hasattr(doc, "get") else None
			company_ok = doc_company is None or doc_company in self.allowed_companies.get(self.user, set())
			allowed = has_role and company_ok
		else:
			allowed = False
		if not allowed and throw:
			raise FakePermissionError(f"Not permitted for {doctype} ({ptype}).")
		return allowed

	def get_doc(self, doctype: str, name: str) -> TrialDoc:
		bucket = self.tables.get(doctype, {})
		if name not in bucket:
			raise FakeDoesNotExistError(f"{doctype} {name} not found")
		return TrialDoc(self, doctype, bucket[name])

	def get_hooks(self, hook: str, app_name: str | None = None):
		if hook == "app_license" and app_name in self.licenses:
			return [self.licenses[app_name]]
		if app_name == "erpnext_bridge":
			declared = getattr(importlib.import_module("erpnext_bridge.hooks"), hook, None)
			return [] if declared is None else (declared if isinstance(declared, list) else [declared])
		return []

	def get_attr(self, path: str):
		app, _dot, attr = path.partition(".")
		if attr == "__version__" and app in self.versions:
			return self.versions[app]
		mod_name, _dot, attr_name = path.rpartition(".")
		return getattr(importlib.import_module(mod_name), attr_name)

	def frappe_module(self) -> types.ModuleType:
		site = self

		class _TrialFrappe(types.ModuleType):
			def get_hooks(self, hook: str, app_name: str | None = None):
				return site.get_hooks(hook, app_name=app_name)

		mod = _TrialFrappe("frappe")
		mod.__version__ = self.frappe_version
		mod.PermissionError = FakePermissionError
		mod.ValidationError = FakeValidationError
		mod.DoesNotExistError = FakeDoesNotExistError
		mod.TimestampMismatchError = FakeTimestampMismatchError
		mod.conf = self.conf
		mod.flags = types.SimpleNamespace(in_test=self.in_test)
		mod.local = types.SimpleNamespace(
			site=self.host,
			conf=self.conf,
			request=types.SimpleNamespace(method=self.method),
			yz_agent=self.yz_agent,
			mcp_oauth=False,
			yz_agent_scope=None,
			response_headers={},
		)
		mod.session = types.SimpleNamespace(user=self.user, data={"csrf_token": CSRF_TOKEN})
		mod.db = types.SimpleNamespace(
			exists=lambda dt, name=None: (name in STOCK_DOCTYPES) if dt == "DocType" else (name in self.tables.get(dt, {}))
		)
		mod.get_installed_apps = lambda **_kw: ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		mod.get_roles = lambda user=None: sorted(self.roles.get(user or self.user, ()))
		mod.get_attr = self.get_attr
		mod.get_doc = self.get_doc
		mod.has_permission = self.has_permission
		mod.get_request_header = lambda name: (
			self.auth_header if name == "Authorization" else (self.csrf_token if name == "X-Frappe-CSRF-Token" else None)
		)
		mod.whitelist = lambda **_kw: (lambda fn: fn)
		mod._ = lambda text, context=None: text

		def throw(msg: str, exc: type[BaseException] = FakeValidationError):
			raise exc(msg)

		mod.throw = throw
		return mod


def call_endpoint(site: Log03TrialSite, endpoint: str, *, method: str = "GET", **kwargs) -> dict:
	site.method = method
	frappe_mod = site.frappe_module()
	with patch.dict(sys.modules, {"frappe": frappe_mod}):
		api_mod = importlib.reload(importlib.import_module("erpnext_bridge.api.pick_list"))
		return getattr(api_mod, endpoint)(**kwargs)


class TestPickListDomainPort(unittest.TestCase):
	"""Domain port tests using `FakePickListPort` with no Frappe or ERPNext dependency."""

	def _sample_port(self, *, serial_wh: str = "WH-A", bundle_wh: str | None = "WH-A") -> FakePickListPort:
		record = PickListRecord(
			name="PL-100",
			company="Log03 Co",
			purpose="Delivery",
			status="Draft",
			docstatus=0,
			version="3",
			lines=(
				PickLineRecord(
					row_id="ROW-1",
					idx=1,
					item_code="SKU-1",
					warehouse="WH-A",
					qty=Decimal("2"),
					picked_qty=Decimal("2"),
					has_serial_no=True,
					has_batch_no=True,
					batch_nos=("B-10",),
					serial_nos=("S-1", "S-2"),
					bundle_id="BND-1" if bundle_wh else None,
					bundle_warehouse=bundle_wh,
				),
			),
		)
		return FakePickListPort(
			record,
			warehouses={
				"WH-A": WarehouseTrace("WH-A", "Log03 Co", "Alpha Store"),
				"WH-B": WarehouseTrace("WH-B", "Log03 Co", "Beta Store"),
			},
			batches={"B-10": BatchTrace("B-10", "SKU-1", expiry_date="2028-12-31")},
			serials={
				"S-1": SerialTrace("S-1", "SKU-1", "WH-A", "Log03 Co", batch_no="B-10"),
				"S-2": SerialTrace("S-2", "SKU-1", serial_wh, "Log03 Co", batch_no="B-10"),
			},
		)

	def test_cc_p698_a_domain_maps_real_warehouse_batch_and_serial_sources(self) -> None:
		port = self._sample_port(serial_wh="WH-A")
		traced = domain_trace("PL-100", port)
		self.assertTrue(traced["completable"])
		line = traced["lines"][0]
		self.assertEqual(line["warehouse_source"]["warehouse_name"], "Alpha Store")
		self.assertTrue(line["warehouse_source"]["matched_company"])
		self.assertEqual(line["batches"], [{"name": "B-10", "item_code": "SKU-1", "expiry_date": "2028-12-31", "disabled": False, "matched_item": True}])
		self.assertEqual([entry["name"] for entry in line["serial_nos"]], ["S-1", "S-2"])
		self.assertTrue(all(entry["in_row_warehouse"] for entry in line["serial_nos"]))

	def test_cc_p698_b_domain_refuses_completion_with_other_warehouse_serial_or_stale_version(self) -> None:
		wrong_serial = self._sample_port(serial_wh="WH-B", bundle_wh="WH-A")
		self.assertFalse(domain_trace("PL-100", wrong_serial)["completable"])
		with self.assertRaises(SerialWarehouseMismatchError) as mismatch:
			domain_complete("PL-100", "3", wrong_serial)
		self.assertEqual((mismatch.exception.reason, wrong_serial.submitted), ("serial_warehouse_mismatch", []))

		wrong_bundle = self._sample_port(serial_wh="WH-A", bundle_wh="WH-B")
		with self.assertRaises(SerialWarehouseMismatchError):
			domain_complete("PL-100", "3", wrong_bundle)
		self.assertEqual(wrong_bundle.submitted, [])

		valid_port = self._sample_port(serial_wh="WH-A", bundle_wh="WH-A")
		with self.assertRaises(StalePickListVersionError):
			domain_complete("PL-100", "2", valid_port)
		completed = domain_complete("PL-100", "3", valid_port)
		self.assertEqual((completed["docstatus"], completed["replayed"], valid_port.submitted), (1, False, [("PL-100", "3")]))

	def test_cc_p698_domain_port_stays_free_of_framework_sql_network_and_model(self) -> None:
		tree = ast.parse(Path(pick_list_port.__file__).read_text(encoding="utf-8"))
		imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
		imported |= {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
		self.assertLessEqual(imported - {""}, {"__future__", "collections", "dataclasses", "decimal", "typing"})
		names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
		self.assertFalse(names & {"frappe", "erpnext", "Document", "sql", "requests", "model_gateway"})
		for path in (CORE_APP / "platform_core" / "sdk").rglob("*.py"):
			if path.name.startswith("test_"):
				continue
			for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
				if isinstance(node, ast.Import):
					self.assertFalse({alias.name.split(".")[0] for alias in node.names} & {"erpnext", "erpnext_bridge"})
				elif isinstance(node, ast.ImportFrom) and node.module:
					self.assertNotIn(node.module.split(".")[0], {"erpnext", "erpnext_bridge"})


class TestLog03PickListTrial(unittest.TestCase):
	"""Integration tests on two isolated `log03` tenants with permitted and unpermitted roles."""

	def setUp(self) -> None:
		self.tenant_a = Log03TrialSite("log03-a.example.test", "Log03 Alpha Logistics")
		self.tenant_b = Log03TrialSite("log03-b.example.test", "Log03 Beta Logistics")

	def test_cc_p698_log03_profile_verifies_versions_ranges_licenses_and_refuses_production(self) -> None:
		report = verify_log03_profile(self.tenant_a.frappe_module(), ensure_compatible=True)
		self.assertTrue(report["compatible"])
		self.assertEqual(report["trial"], "log03")
		by_app = {row["app"]: row for row in report["apps"]}
		self.assertEqual(by_app["erpnext"]["installed_version"], "16.6.0")
		self.assertEqual(by_app["erpnext"]["supported_range"], ">=16.0.0,<17.0.0")
		self.assertTrue(by_app["erpnext"]["license_accepted"])

		for bad_site in (
			Log03TrialSite("log03-a.example.test", "Log03 Alpha", erpnext_version="15.40.0"),
			Log03TrialSite("log03-a.example.test", "Log03 Alpha", frappe_version="17.0.0"),
			Log03TrialSite("log03-a.example.test", "Log03 Alpha", erpnext_license="Proprietary"),
		):
			with self.assertRaises(IncompatibleLogisticsProfileError):
				verify_log03_profile(bad_site.frappe_module(), ensure_compatible=True)

		for env_name in ("production", ""):
			live_site = Log03TrialSite("log03-a.example.test", "Log03 Alpha", site_environment=env_name, in_test=False)
			with self.assertRaises(ProductionTrialRefusedError):
				ensure_log03_trial_ready(live_site.frappe_module())

		self.assertTrue(ensure_log03_trial_ready(self.tenant_a.frappe_module())["compatible"])

	def test_cc_p698_a_two_tenants_present_pick_list_with_real_warehouse_batch_and_serial_traces(self) -> None:
		hooks = importlib.import_module("erpnext_bridge.hooks")
		self.assertIn("get_pick_list_trace", hooks.app_module_actions)
		self.assertIn("complete_pick_list", hooks.app_module_actions)

		for site in (self.tenant_a, self.tenant_b):
			reply = call_endpoint(site, "get_pick_list_trace", pick_list="STO-PICK-0001")
			self.assertEqual((reply["company"], reply["completable"], len(reply["lines"])), (site.company, True, 2))
			first, second = reply["lines"]
			self.assertEqual(first["warehouse_source"]["name"], site.wh_north)
			self.assertEqual(first["batches"][0]["name"], "BATCH-N1")
			self.assertEqual(first["serial_nos"][0]["name"], "SN-N1")
			self.assertEqual(first["serial_nos"][0]["warehouse"], site.wh_north)
			self.assertEqual(second["bundle_id"], "SABB-NORTH-1")
			self.assertEqual(second["batches"][0]["name"], "BATCH-N2")
			self.assertEqual(second["serial_nos"][0]["name"], "SN-N2")
			self.assertTrue(second["serial_nos"][0]["in_row_warehouse"])

			site.user = site.unpermitted_user
			with self.assertRaises(FakePermissionError):
				call_endpoint(site, "get_pick_list_trace", pick_list="STO-PICK-0001")
			site.user = site.stock_user

		basic_site = Log03TrialSite("log03-fin.example.test", "Basic Fin Co", profile="basic_financial")
		with self.assertRaises(FakePermissionError):
			call_endpoint(basic_site, "get_pick_list_trace", pick_list="STO-PICK-0001")

	def test_cc_p698_b_other_warehouse_serial_blocks_completion_for_direct_and_bundle_rows(self) -> None:
		# 1. Direct serial_no pointing to a serial located in WH-SOUTH while row warehouse is WH-NORTH.
		direct_mismatch = copy.deepcopy(self.tenant_a)
		direct_mismatch.tables["Pick List"]["STO-PICK-0001"]["locations"][0]["serial_no"] = "SN-S8"
		with self.assertRaises(BusinessDocumentRequestError) as direct_err:
			call_endpoint(direct_mismatch, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.assertEqual(direct_err.exception.reason, "serial_warehouse_mismatch")
		self.assertEqual(direct_mismatch.tables["Pick List"]["STO-PICK-0001"]["docstatus"], 0)

		# 2. Serial and Batch Bundle in WH-SOUTH attached to a row in WH-NORTH (upstream pick_list.py:269,539 gap).
		bundle_mismatch = copy.deepcopy(self.tenant_a)
		bundle_mismatch.tables["Pick List"]["STO-PICK-0001"]["locations"][1]["serial_and_batch_bundle"] = "SABB-SOUTH-9"
		traced = call_endpoint(bundle_mismatch, "get_pick_list_trace", pick_list="STO-PICK-0001")
		self.assertFalse(traced["completable"])
		self.assertFalse(traced["lines"][1]["serial_nos"][0]["in_row_warehouse"])
		with self.assertRaises(BusinessDocumentRequestError) as bundle_err:
			call_endpoint(bundle_mismatch, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.assertEqual(bundle_err.exception.reason, "serial_warehouse_mismatch")
		self.assertEqual(bundle_mismatch.tables["Pick List"]["STO-PICK-0001"]["docstatus"], 0)
		self.assertEqual(bundle_mismatch.tables["Serial and Batch Bundle"]["SABB-SOUTH-9"]["docstatus"], 0)

		# 3. Unpermitted role and AI agent session cannot complete; valid human session completes once.
		self.tenant_a.user = self.tenant_a.unpermitted_user
		with self.assertRaises(FakePermissionError):
			call_endpoint(self.tenant_a, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.tenant_a.user = self.tenant_a.stock_user
		self.tenant_a.yz_agent = True
		with self.assertRaises(FakePermissionError):
			call_endpoint(self.tenant_a, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.tenant_a.yz_agent = False

		done = call_endpoint(self.tenant_a, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.assertEqual((done["docstatus"], done["replayed"]), (1, False))
		self.assertEqual(self.tenant_a.tables["Pick List"]["STO-PICK-0001"]["docstatus"], 1)
		with self.assertRaises(FakeTimestampMismatchError):
			call_endpoint(self.tenant_a, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")

	def test_cc_p698_ai_contract_preview_writes_nothing_and_model_outage_blocks_only_ai(self) -> None:
		fake_pydantic = types.ModuleType("pydantic")
		fake_pydantic.BaseModel = object
		fake_pydantic.ConfigDict = lambda **kw: dict(kw)
		fake_pydantic.Field = lambda **kw: dict(kw)
		broken_gateway = types.ModuleType("platform_core.model_gateway.api")

		def model_down(*_a, **_kw):
			raise RuntimeError("Model gateway is offline.")

		broken_gateway.complete = model_down
		with patch.dict(
			sys.modules,
			{"frappe": self.tenant_b.frappe_module(), "pydantic": fake_pydantic, "platform_core.model_gateway.api": broken_gateway},
		):
			tools_mod = importlib.reload(importlib.import_module("erpnext_bridge.pick_list_ai_tools"))
			declared = {row["name"]: row for row in tools_mod.declarations()}
			self.assertEqual(declared["get_pick_list_trace"]["kind"], "read")
			self.assertEqual(declared["complete_pick_list"]["kind"], "write")
			self.assertNotEqual(declared["complete_pick_list"]["preview"], declared["complete_pick_list"]["handler"])

			read_out = tools_mod.read_pick_list_trace(pick_list="STO-PICK-0001")
			self.assertTrue(read_out["completable"])
			preview = tools_mod.preview_complete_pick_list(pick_list="STO-PICK-0001", expected_version="1")
			self.assertEqual((preview["action"], preview["target_name"]), ("submit", "STO-PICK-0001"))
			self.assertEqual(self.tenant_b.tables["Pick List"]["STO-PICK-0001"]["docstatus"], 0)

			with self.assertRaises(RuntimeError):
				broken_gateway.complete("default", [{"role": "user", "content": "Summarize STO-PICK-0001"}])

		# With the model offline, manual read and completion still work normally.
		self.assertTrue(call_endpoint(self.tenant_b, "get_pick_list_trace", pick_list="STO-PICK-0001")["completable"])
		completed = call_endpoint(self.tenant_b, "complete_pick_list", method="POST", pick_list="STO-PICK-0001", expected_version="1")
		self.assertEqual(completed["docstatus"], 1)


if __name__ == "__main__":
	unittest.main()
