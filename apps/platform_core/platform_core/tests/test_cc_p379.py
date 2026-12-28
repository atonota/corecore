# SPDX-License-Identifier: MIT
"""CC-P379: a module opens one ERPNext financial record per operation key.

Expected behaviour comes from task CC-P379 and the contract in
`platform_core.sdk.business_documents`:

- CC-P379-A: a module asks for a sales invoice draft on the `cc-p379` trial site that has ERPNext.
  Exactly one draft Sales Invoice opens.
- CC-P379-B: the same request comes again with the same operation key. No second record opens and
  the first record's name returns.
- CC-P379-C: the `cc-p379` trial site without ERPNext gets the same request. It is refused with a
  clear reason and the site keeps working.

Two isolated trial sites stand for the real ones. The ERPNext site installs `erpnext` and the
separate `erpnext_bridge` app; the other site installs neither. The test enters through the
product path: `current_business_documents()` reads the site's hooks, loads the bridge gateway
and the gateway writes through the Frappe document API. Frappe and ERPNext are represented by
an in-memory site; no live service is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p379 -v)
"""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
import uuid
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
CORE_APP = REPO / "apps" / "platform_core"
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
for app_path in (CORE_APP, BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

ERPNEXT_SITE = "cc-p379-erpnext.example.test"
PLAIN_SITE = "cc-p379-plain.example.test"
ACCOUNTANT = "accountant@cc-p379.example.test"
VIEWER = "viewer@cc-p379.example.test"
# Fresh operation keys for each run, as a module would make them.
KEY_ONE = str(uuid.uuid4())
KEY_TWO = str(uuid.uuid4())
MODULE = "sales_desk"
GATEWAY_PATH = "erpnext_bridge.gateway.ErpnextDocumentGateway"

INVOICE_VALUES = {
	"customer": "Demo Musteri AS",
	"company": "Demo Sirket",
	"currency": "TRY",
	"due_date": "2027-01-27",
	"items": [
		{"item_code": "SERVICE-001", "qty": "2", "rate": "1250.50"},
		{"item_code": "SERVICE-002", "qty": "1", "rate": "99.90", "description": "Setup"},
	],
}

NAME_SERIES = {"Sales Invoice": "ACC-SINV-2026-", "Customer": "CUST-"}


class DuplicateEntryError(Exception):
	pass


class FakePermissionError(Exception):
	http_status_code = 403


class FakeDocument(dict):
	"""A Frappe document on the trial site. Only the API the bridge uses."""

	def __init__(self, site: TrialSite, database: FakeDatabase, values: dict):
		super().__init__(values)
		self._site = site
		self._database = database

	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError as missing:
			raise AttributeError(name) from missing

	def update(self, values=(), **more):
		super().update(values, **more)

	def insert(self, ignore_permissions=False):
		site = self._site
		doctype = self["doctype"]
		if not ignore_permissions:
			site.has_permission(doctype, "create", throw=True)
		site.before_insert(self)
		table = site.tables.setdefault(doctype, {})
		if doctype == "ERB Operation":
			name = self["operation_key"]
		else:
			site.counter += 1
			name = f"{NAME_SERIES.get(doctype, doctype.upper() + '-')}{site.counter:05d}"
		if name in table:
			raise DuplicateEntryError(doctype, name)
		self["name"] = name
		self.setdefault("docstatus", 0)
		table[name] = dict(self)
		self._database.written.append((doctype, name))
		return self


class FakeDatabase:
	"""One request's connection. A rollback undoes only this request's own writes."""

	def __init__(self, site: TrialSite):
		self._site = site
		self._savepoints: dict[str, int] = {}
		self.written: list[tuple[str, str]] = []

	def savepoint(self, name):
		self._savepoints[name] = len(self.written)

	def rollback(self, save_point=None):
		start = self._savepoints.pop(save_point)
		for doctype, name in self.written[start:]:
			del self._site.tables[doctype][name]
		del self.written[start:]
		self._site.rollbacks += 1

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		row = self._site.tables.get(doctype, {}).get(name)
		if row is None:
			return None
		return (
			{field: row.get(field) for field in fields} if as_dict else [row.get(field) for field in fields]
		)


class TrialSite:
	"""One isolated company site: its installed apps, hooks, users and tables."""

	def __init__(self, name: str, installed_apps: list[str], hooks: dict[str, list[str]]):
		self.name = name
		self.installed_apps = installed_apps
		self.hooks = hooks
		self.tables: dict[str, dict[str, dict]] = {}
		self.counter = 0
		self.rollbacks = 0
		self.user = ACCOUNTANT
		self.grants = {
			ACCOUNTANT: {("Sales Invoice", "create"), ("Sales Invoice", "read")},
			VIEWER: {("Sales Invoice", "read")},
		}
		self.before_insert_hook = None

	def has_permission(self, doctype, ptype="read", doc=None, user=None, throw=False):
		allowed = (doctype, ptype) in self.grants.get(user or self.user, set())
		if not allowed and throw:
			raise FakePermissionError(f"No {ptype} permission on {doctype}")
		return allowed

	def before_insert(self, document):
		if self.before_insert_hook is not None:
			self.before_insert_hook(document)

	def records(self, doctype):
		return list(self.tables.get(doctype, {}).values())

	def frappe_module(self) -> types.ModuleType:
		return SiteFrappe(self)

	def get_attr(self, path: str):
		app = path.split(".", 1)[0]
		if app not in self.installed_apps:
			raise ImportError(path)
		module_name, attribute = path.rsplit(".", 1)
		return getattr(importlib.import_module(module_name), attribute)


class SiteFrappe(types.ModuleType):
	"""The `frappe` module one request sees on a trial site."""

	DuplicateEntryError = DuplicateEntryError
	PermissionError = FakePermissionError

	def __init__(self, site: TrialSite):
		super().__init__("frappe")
		self._site = site
		self.local = types.SimpleNamespace(site=site.name)
		self.db = FakeDatabase(site)
		self.get_attr = site.get_attr
		self.has_permission = site.has_permission
		# The bridge translates its messages with frappe's translation function; the trial site keeps English.
		vars(self)["_"] = str

	def get_installed_apps(self):
		return list(self._site.installed_apps)

	def get_hooks(self, hook):
		return list(self._site.hooks.get(hook, []))

	def new_doc(self, doctype):
		return FakeDocument(self._site, self.db, {"doctype": doctype})

	def get_doc(self, values):
		return FakeDocument(self._site, self.db, dict(values))


def erpnext_site() -> TrialSite:
	return TrialSite(
		ERPNEXT_SITE,
		["frappe", "erpnext", "platform_core", "erpnext_bridge"],
		{"business_document_gateway": [GATEWAY_PATH]},
	)


def plain_site() -> TrialSite:
	return TrialSite(PLAIN_SITE, ["frappe", "platform_core"], {})


class TrialSiteCase(unittest.TestCase):
	"""Each request runs with the site's own `frappe` module, like one HTTP request."""

	def request(self, site: TrialSite, call):
		saved = {name: module for name, module in sys.modules.items() if name.startswith("erpnext_bridge")}
		for name in saved:
			del sys.modules[name]
		try:
			with patch.dict(sys.modules, {"frappe": site.frappe_module()}):
				from platform_core.sdk import business_documents

				return call(business_documents)
		finally:
			for name in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				del sys.modules[name]
			sys.modules.update(saved)

	def refused(
		self, site: TrialSite, error_name: str, kind: str = "sales_invoice", key=KEY_ONE, values=None
	):
		"""Send one request that must fail with the contract error `error_name`; return the error."""

		def call(contract):
			with self.assertRaises(getattr(contract, error_name)) as caught:
				contract.current_business_documents().create_draft(
					kind, key, copy.deepcopy(INVOICE_VALUES if values is None else values), module=MODULE
				)
			return caught.exception

		return self.request(site, call)

	def ask_invoice(self, site: TrialSite, key: str = KEY_ONE, values: dict | None = None):
		return self.request(
			site,
			lambda contract: contract.current_business_documents().create_draft(
				"sales_invoice", key, copy.deepcopy(values or INVOICE_VALUES), module=MODULE
			),
		)


class SalesInvoiceDraftTest(TrialSiteCase):
	"""CC-P379-A: one draft opens in ERPNext."""

	def test_module_request_opens_one_sales_invoice_draft(self):
		site = erpnext_site()
		receipt = self.ask_invoice(site)

		invoices = site.records("Sales Invoice")
		self.assertEqual(len(invoices), 1)
		invoice = invoices[0]
		self.assertEqual(receipt.name, invoice["name"])
		self.assertEqual(receipt.kind, "sales_invoice")
		self.assertFalse(receipt.replayed)
		self.assertEqual(invoice["docstatus"], 0)
		self.assertEqual(invoice["customer"], "Demo Musteri AS")
		self.assertEqual(invoice["company"], "Demo Sirket")
		self.assertEqual(invoice["due_date"], "2027-01-27")
		self.assertEqual([row["item_code"] for row in invoice["items"]], ["SERVICE-001", "SERVICE-002"])
		self.assertEqual(invoice["items"][0]["rate"], 1250.5)
		self.assertEqual(invoice["items"][0]["qty"], 2.0)
		operations = site.records("ERB Operation")
		self.assertEqual(len(operations), 1)
		self.assertEqual(operations[0]["name"], KEY_ONE)
		self.assertEqual(operations[0]["document_name"], receipt.name)
		self.assertEqual(operations[0]["module"], MODULE)

	def test_user_without_create_permission_opens_nothing(self):
		site = erpnext_site()
		site.user = VIEWER
		with self.assertRaises(FakePermissionError):
			self.ask_invoice(site)
		self.assertEqual(site.records("Sales Invoice"), [])
		self.assertEqual(site.records("ERB Operation"), [])

	def test_request_without_operation_key_is_refused(self):
		site = erpnext_site()
		for key in (None, "", "not-a-key", KEY_ONE.upper()):
			with self.subTest(key=key):
				error = self.refused(
					site, "BusinessDocumentRequestError", "sales_invoice", key, INVOICE_VALUES
				)
				self.assertEqual(error.reason, "operation_key_missing")
		self.assertEqual(site.records("Sales Invoice"), [])

	def test_request_outside_the_contract_is_refused(self):
		site = erpnext_site()
		broken = [
			("sales_invoice", {**INVOICE_VALUES, "docstatus": 1}),
			("sales_invoice", {**INVOICE_VALUES, "items": []}),
			("sales_invoice", {**INVOICE_VALUES, "items": [{"item_code": "SERVICE-001", "qty": "0"}]}),
			("sales_invoice", {**INVOICE_VALUES, "items": [{"item_code": "SERVICE-001", "qty": 1.5}]}),
			("sales_invoice", {**INVOICE_VALUES, "due_date": "27.01.2027"}),
			("journal_entry", INVOICE_VALUES),
		]
		for kind, values in broken:
			with self.subTest(kind=kind, values=values):
				self.refused(site, "BusinessDocumentRequestError", kind, KEY_ONE, values)
		self.assertEqual(site.records("Sales Invoice"), [])


class EveryKindTest(TrialSiteCase):
	"""Every contract kind opens its own ERPNext draft through the bridge."""

	REQUESTS: ClassVar[dict[str, tuple[str, dict]]] = {
		"customer": ("Customer", {"party_name": "Demo Musteri AS", "tax_id": "1234567890"}),
		"supplier": ("Supplier", {"party_name": "Demo Tedarikci AS"}),
		"quotation": (
			"Quotation",
			{
				"customer": "Demo Musteri AS",
				"valid_until": "2027-01-15",
				"items": [{"item_code": "SERVICE-001", "qty": "1"}],
			},
		),
		"sales_order": (
			"Sales Order",
			{
				"customer": "Demo Musteri AS",
				"delivery_date": "2027-01-10",
				"items": [{"item_code": "SERVICE-001", "qty": "3"}],
			},
		),
		"purchase_order": (
			"Purchase Order",
			{
				"supplier": "Demo Tedarikci AS",
				"schedule_date": "2027-01-12",
				"items": [{"item_code": "PART-001", "qty": "5", "rate": "10"}],
			},
		),
		"sales_invoice": ("Sales Invoice", INVOICE_VALUES),
		"purchase_invoice": (
			"Purchase Invoice",
			{
				"supplier": "Demo Tedarikci AS",
				"bill_no": "TED-2026-001",
				"items": [{"item_code": "PART-001", "qty": "5"}],
			},
		),
		"payment": (
			"Payment Entry",
			{
				"direction": "receive",
				"party_kind": "customer",
				"party": "Demo Musteri AS",
				"amount": "2600.90",
				"account": "Banka - DS",
				"posting_date": "2026-12-28",
			},
		),
	}

	def test_every_kind_opens_one_draft_of_its_doctype(self):
		site = erpnext_site()
		site.grants[ACCOUNTANT] = {
			(doctype, ptype) for doctype, _values in self.REQUESTS.values() for ptype in ("create", "read")
		}
		keys = {kind: f"{index:08x}-1111-4111-8111-111111111111" for index, kind in enumerate(self.REQUESTS)}
		for kind, (doctype, values) in self.REQUESTS.items():
			with self.subTest(kind=kind):
				receipt = self.request(
					site,
					lambda contract, kind=kind, values=values: (
						contract.current_business_documents().create_draft(
							kind, keys[kind], copy.deepcopy(values), module=MODULE
						)
					),
				)
				records = site.records(doctype)
				self.assertEqual([record["name"] for record in records], [receipt.name])
				self.assertEqual(records[0]["docstatus"], 0)
		self.assertEqual(site.records("Sales Order")[0]["items"][0]["delivery_date"], "2027-01-10")
		self.assertEqual(site.records("Purchase Order")[0]["items"][0]["schedule_date"], "2027-01-12")
		self.assertEqual(site.records("Quotation")[0]["party_name"], "Demo Musteri AS")
		payment = site.records("Payment Entry")[0]
		self.assertEqual(
			(payment["payment_type"], payment["party_type"], payment["paid_to"]),
			("Receive", "Customer", "Banka - DS"),
		)
		self.assertEqual(payment["paid_amount"], 2600.9)
		self.assertEqual(len(site.records("ERB Operation")), len(self.REQUESTS))


class RepeatedRequestTest(TrialSiteCase):
	"""CC-P379-B: the same key opens no second record and returns the first name."""

	def test_same_request_returns_first_record_name(self):
		site = erpnext_site()
		first = self.ask_invoice(site)
		second = self.ask_invoice(site)

		self.assertEqual(len(site.records("Sales Invoice")), 1)
		self.assertEqual(len(site.records("ERB Operation")), 1)
		self.assertEqual(second.name, first.name)
		self.assertTrue(second.replayed)

	def test_new_key_opens_a_new_record(self):
		site = erpnext_site()
		first = self.ask_invoice(site)
		second = self.ask_invoice(site, key=KEY_TWO)
		self.assertNotEqual(first.name, second.name)
		self.assertEqual(len(site.records("Sales Invoice")), 2)

	def test_same_key_with_other_values_is_refused(self):
		site = erpnext_site()
		self.ask_invoice(site)
		changed = {**INVOICE_VALUES, "customer": "Baska Musteri AS"}
		error = self.refused(site, "OperationKeyReusedError", "sales_invoice", KEY_ONE, changed)
		self.assertEqual(error.reason, "operation_key_reused")
		self.assertEqual(len(site.records("Sales Invoice")), 1)

	def test_replay_checks_read_permission_again(self):
		site = erpnext_site()
		self.ask_invoice(site)
		site.grants[ACCOUNTANT].discard(("Sales Invoice", "read"))
		with self.assertRaises(FakePermissionError):
			self.ask_invoice(site)
		self.assertEqual(len(site.records("Sales Invoice")), 1)

	def test_parallel_request_keeps_only_the_first_record(self):
		site = erpnext_site()
		first_name = {}

		def parallel_request_wins(document):
			# Another request stores the same key while this request writes its invoice.
			if document["doctype"] == "Sales Invoice" and not first_name:
				site.before_insert_hook = None
				first_name["name"] = self.ask_invoice(site).name

		site.before_insert_hook = parallel_request_wins
		receipt = self.ask_invoice(site)

		self.assertEqual(receipt.name, first_name["name"])
		self.assertTrue(receipt.replayed)
		self.assertEqual(len(site.records("Sales Invoice")), 1)
		self.assertEqual(len(site.records("ERB Operation")), 1)
		self.assertEqual(site.rollbacks, 1)


class WithoutErpnextTest(TrialSiteCase):
	"""CC-P379-C: without ERPNext the request is refused with a clear reason."""

	def test_request_is_refused_with_clear_reason(self):
		site = plain_site()

		def call(contract):
			service = contract.current_business_documents()
			self.assertFalse(service.available)
			with self.assertRaises(contract.BusinessBackendUnavailableError) as caught:
				service.create_draft("sales_invoice", KEY_ONE, INVOICE_VALUES, module=MODULE)
			return caught.exception

		error = self.request(site, call)
		self.assertEqual(error.reason, "backend_not_installed")
		self.assertEqual(error.http_status_code, 503)
		self.assertIn("ERPNext is not installed", str(error))
		self.assertIn("sales_invoice", str(error))
		self.assertEqual(site.tables, {})

	def test_site_keeps_working_after_the_refusal(self):
		site = plain_site()
		self.refused(site, "BusinessBackendUnavailableError", "sales_invoice", KEY_ONE, INVOICE_VALUES)
		# A later request on the same site still builds the service and checks contracts.
		service_ready = self.request(site, lambda contract: contract.current_business_documents())
		self.assertFalse(service_ready.available)
		checked = self.request(
			site, lambda contract: contract.normalize("customer", {"party_name": "Demo AS"})
		)
		self.assertEqual(checked, {"party_name": "Demo AS"})

	def test_bridge_refuses_when_erpnext_was_removed(self):
		site = erpnext_site()
		site.installed_apps.remove("erpnext")
		error = self.refused(
			site, "BusinessBackendUnavailableError", "sales_invoice", KEY_ONE, INVOICE_VALUES
		)
		self.assertEqual(error.reason, "backend_not_installed")
		self.assertEqual(site.tables, {})


class BoundaryTest(unittest.TestCase):
	"""The core knows only the contract. The ERPNext code lives in the separate app."""

	def imported_modules(self, path: Path) -> set[str]:
		tree = ast.parse(path.read_text(encoding="utf-8"))
		names = set()
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				names.update(alias.name for alias in node.names)
			elif isinstance(node, ast.ImportFrom) and node.module:
				names.add(node.module)
		return names

	def test_core_imports_no_business_application(self):
		for path in (CORE_APP / "platform_core" / "sdk").rglob("*.py"):
			for name in self.imported_modules(path):
				self.assertFalse(
					name.split(".")[0] in {"erpnext", "erpnext_bridge"}, f"{path} imports {name}"
				)

	def test_bridge_app_declares_its_gateway_and_needs_erpnext(self):
		tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		assigned = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}
		self.assertEqual(assigned["business_document_gateway"], GATEWAY_PATH)
		self.assertIn("erpnext", assigned["required_apps"])

	def test_contract_covers_every_requested_record_kind(self):
		from platform_core.sdk.business_documents import KINDS

		self.assertEqual(
			KINDS,
			{
				"customer",
				"supplier",
				"quotation",
				"sales_order",
				"purchase_order",
				"sales_invoice",
				"purchase_invoice",
				"payment",
			},
		)


if __name__ == "__main__":
	unittest.main()
