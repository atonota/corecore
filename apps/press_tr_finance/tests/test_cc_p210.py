# SPDX-License-Identifier: MIT
"""CC-P210: the operations site receives Press's paid invoice.

Press posts a paid invoice to ``/api/method/create-fc-invoice`` with three JSON strings:
``team``, ``address`` and ``invoice``. Frappe looks the name up in the app's
``override_whitelisted_methods`` hook. The test resolves the method through that hook, the
same way ``frappe.override_whitelisted_method`` does, and calls it with the form values.

No bench runs here. ``frappe`` is a stub with in-memory tables. The stub checks document
permissions on insert, keeps the unique name of ``PTF Press Invoice`` and rolls back to a
savepoint. Every team, address and invoice is made-up sample data.
"""

import ast
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

SETTINGS = "PTF Settings"
LINK = "PTF Press Invoice"
INTEGRATION_USER = "press-billing@example.test"


class PermissionDenied(Exception):
	pass


class ValidationFailed(Exception):
	pass


class DuplicateEntry(Exception):
	pass


class FakeSite:
	"""One operations site: tables, single settings and the caller's create rights."""

	def __init__(self, settings=None, allowed=None):
		self.settings = {
			"company": "Example Operations Ltd",
			"company_currency": "TRY",
			"sales_item": "Press Subscription",
			"credit_top_up_document_type": "",
			"credit_top_up_account": "",
		}
		self.settings.update(settings or {})
		self.allowed = set(
			allowed
			if allowed is not None
			else {"Customer", "Address", "Sales Invoice", "Payment Entry", LINK}
		)
		self.tables = {}
		self.counters = {}
		self.savepoints = []
		self.race_link = None
		# Rows another transaction committed. A rollback in this request keeps them.
		self.committed = []

	def rows(self, doctype):
		return self.tables.setdefault(doctype, {})

	def count(self, doctype):
		return len(self.rows(doctype))

	def snapshot(self):
		return {doctype: dict(rows) for doctype, rows in self.tables.items()}

	def module(self):
		site = self
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.ValidationError = ValidationFailed
		frappe.DuplicateEntryError = DuplicateEntry
		frappe._ = lambda text, context=None: text
		frappe.whitelist = lambda **_options: lambda function: function
		frappe.session = SimpleNamespace(user=INTEGRATION_USER)

		def throw(message, exc=None, title=None):
			raise (exc or ValidationFailed)(message)

		def has_permission(doctype, ptype="read", doc=None, throw=False):
			permitted = doctype in site.allowed
			if not permitted and throw:
				raise PermissionDenied(f"{ptype} {doctype}")
			return permitted

		def matches(row, filters):
			return all(row.get(field) == expected for field, expected in filters.items())

		def get_value(doctype, filters, fieldname, as_dict=False):
			if doctype == "Company":
				if fieldname != "default_currency":
					raise AssertionError(f"unexpected Company field {fieldname}")
				return site.settings["company_currency"]
			rows = site.tables.get(doctype, {})
			if isinstance(filters, str):
				row = rows.get(filters)
			else:
				row = next((row for row in rows.values() if matches(row, filters)), None)
			if row is None:
				return None
			if isinstance(fieldname, (list, tuple)):
				values = {field: row.get(field) for field in fieldname}
				return values if as_dict else tuple(values.values())
			return row.get(fieldname)

		def get_singles_dict(doctype):
			if doctype != SETTINGS:
				raise AssertionError(f"unexpected settings {doctype}")
			return {key: setting for key, setting in site.settings.items() if key != "company_currency"}

		def savepoint(name):
			site.savepoints.append((name, site.snapshot(), dict(site.counters)))

		def rollback(save_point=None):
			for index in range(len(site.savepoints) - 1, -1, -1):
				name, tables, counters = site.savepoints[index]
				if name == save_point:
					site.tables = tables
					site.counters = counters
					for doctype, row in site.committed:
						site.rows(doctype)[row["press_invoice"]] = dict(row)
					del site.savepoints[index:]
					return
			raise AssertionError(f"unknown savepoint {save_point}")

		class Document(SimpleNamespace):
			def insert(self):
				fields = dict(vars(self))
				doctype = fields["doctype"]
				if doctype not in site.allowed:
					raise PermissionDenied(f"create {doctype}")
				rows = site.rows(doctype)
				if doctype == LINK:
					if site.race_link is not None:
						rows[site.race_link["press_invoice"]] = dict(site.race_link)
						site.committed.append((LINK, dict(site.race_link)))
						site.race_link = None
					name = fields["press_invoice"]
					if name in rows:
						raise DuplicateEntry(name)
				else:
					site.counters[doctype] = site.counters.get(doctype, 0) + 1
					prefix = "".join(word[0] for word in doctype.split())
					name = f"{prefix}-{site.counters[doctype]:05d}"
				self.name = name
				fields["name"] = name
				rows[name] = fields
				for link in fields.get("links") or []:
					site.rows("Dynamic Link")[f"{name}-{link['link_name']}"] = {
						"parenttype": doctype,
						"parent": name,
						**link,
					}
				return self

		def get_doc(values):
			if not isinstance(values, dict):
				raise AssertionError("the receiver builds new documents from a dict")
			return Document(**values)

		frappe.throw = throw
		frappe.has_permission = has_permission
		frappe.get_doc = get_doc
		frappe.db = SimpleNamespace(
			get_value=get_value,
			get_singles_dict=get_singles_dict,
			savepoint=savepoint,
			rollback=rollback,
		)
		return frappe


def press_team(name="team-anadolu"):
	return {
		"doctype": "Team",
		"name": name,
		"user": "owner@example.test",
		"billing_name": "Anadolu Ornek Yazilim",
		"country": "Turkey",
		"currency": "TRY",
		"billing_address": "addr-anadolu",
	}


def press_address():
	return {
		"doctype": "Address",
		"name": "addr-anadolu",
		"address_title": "Anadolu Ornek Yazilim",
		"address_type": "Billing",
		"address_line1": "Ornek Cadde 1",
		"city": "Ankara",
		"state": "Ankara",
		"pincode": "06000",
		"country": "Turkey",
		"email_id": "billing@example.test",
	}


def press_invoice(name="INV-2026-0001", invoice_type="Subscription", status="Paid"):
	return {
		"doctype": "Invoice",
		"name": name,
		"team": "team-anadolu",
		"type": invoice_type,
		"status": status,
		"currency": "TRY",
		"total": 1500.0,
		"amount_paid": 1500.0,
		"total_discount_amount": 0,
		"period_start": "2026-11-01",
		"period_end": "2026-11-30",
		"items": [
			{
				"doctype": "Invoice Item",
				"description": "Site plan for anadolu.example.test",
				"quantity": 1,
				"rate": 1500.0,
				"amount": 1500.0,
			}
		],
	}


def override_target(method):
	"""Read the hook without importing Frappe and return the dotted target of ``method``."""
	tree = ast.parse((APP / "press_tr_finance" / "hooks.py").read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "override_whitelisted_methods"
			for target in node.targets
		):
			return ast.literal_eval(node.value).get(method)
	return None


def post_paid_invoice(site, invoice, team=None, address=None):
	"""Send the three form values the way Press's ``create_invoice_on_frappeio`` does."""
	target = override_target("create-fc-invoice")
	if not target:
		raise AssertionError("create-fc-invoice is not bound in override_whitelisted_methods")
	module_name, function_name = target.rsplit(".", 1)
	with patch.dict(sys.modules, {"frappe": site.module()}):
		for loaded in [name for name in sys.modules if name.startswith("press_tr_finance")]:
			sys.modules.pop(loaded)
		endpoint = getattr(importlib.import_module(module_name), function_name)
		try:
			return endpoint(
				team=json.dumps(team or press_team()),
				address=json.dumps(address or press_address()),
				invoice=json.dumps(invoice),
			)
		finally:
			for loaded in [name for name in sys.modules if name.startswith("press_tr_finance")]:
				sys.modules.pop(loaded)


class PressInvoiceReceiverTest(unittest.TestCase):
	def test_cc_p210_a_paid_invoice_opens_one_sales_invoice(self):
		site = FakeSite()

		document_name = post_paid_invoice(site, press_invoice())

		self.assertEqual(site.count("Sales Invoice"), 1)
		self.assertEqual(document_name, next(iter(site.rows("Sales Invoice"))))
		sales_invoice = site.rows("Sales Invoice")[document_name]
		customer = site.rows("Customer")[sales_invoice["customer"]]
		self.assertEqual(customer["custom_ptf_press_team"], "team-anadolu")
		self.assertEqual(customer["customer_name"], "Anadolu Ornek Yazilim")
		self.assertEqual(sales_invoice["company"], "Example Operations Ltd")
		self.assertEqual(sales_invoice["currency"], "TRY")
		self.assertEqual(sales_invoice["conversion_rate"], 1)
		self.assertEqual(sales_invoice["customer_address"], next(iter(site.rows("Address"))))
		self.assertEqual(
			[(row["item_code"], row["qty"], row["rate"]) for row in sales_invoice["items"]],
			[("Press Subscription", 1, 1500.0)],
		)
		link = site.rows(LINK)["INV-2026-0001"]
		self.assertEqual(
			(link["document_type"], link["document_name"], link["press_team"]),
			("Sales Invoice", document_name, "team-anadolu"),
		)

	def test_cc_p210_b_same_invoice_again_returns_the_first_name(self):
		site = FakeSite()
		first_name = post_paid_invoice(site, press_invoice())
		tables_after_first = site.snapshot()

		second_name = post_paid_invoice(site, press_invoice())

		self.assertEqual(second_name, first_name)
		self.assertEqual(site.count("Sales Invoice"), 1)
		self.assertEqual(site.snapshot(), tables_after_first)

	def test_cc_p210_b_parallel_delivery_keeps_one_document(self):
		site = FakeSite()
		# Another worker stores the same Press invoice after this request's lookup.
		site.race_link = {
			"press_invoice": "INV-2026-0001",
			"press_team": "team-anadolu",
			"document_type": "Sales Invoice",
			"document_name": "SI-99999",
		}

		document_name = post_paid_invoice(site, press_invoice())

		self.assertEqual(document_name, "SI-99999")
		self.assertEqual(site.count("Sales Invoice"), 0)
		self.assertEqual(site.savepoints, [])

	def test_cc_p210_c_credit_top_up_without_document_type_writes_nothing(self):
		site = FakeSite()

		with self.assertRaises(ValidationFailed) as raised:
			post_paid_invoice(site, press_invoice("INV-2026-0002", invoice_type="Prepaid Credits"))

		self.assertIn("credit top-up", str(raised.exception))
		self.assertIn(SETTINGS, str(raised.exception))
		self.assertEqual(site.tables, {})

	def test_credit_top_up_uses_the_chosen_document_type(self):
		site = FakeSite(
			{
				"credit_top_up_document_type": "Payment Entry",
				"credit_top_up_account": "Bank - EOL",
			}
		)

		document_name = post_paid_invoice(
			site, press_invoice("INV-2026-0003", invoice_type="Prepaid Credits")
		)

		self.assertEqual(site.count("Sales Invoice"), 0)
		payment = site.rows("Payment Entry")[document_name]
		self.assertEqual(
			(payment["payment_type"], payment["party_type"], payment["paid_to"], payment["paid_amount"]),
			("Receive", "Customer", "Bank - EOL", 1500.0),
		)
		self.assertEqual(payment["reference_no"], "INV-2026-0003")
		self.assertEqual(site.rows(LINK)["INV-2026-0003"]["document_type"], "Payment Entry")

	def test_caller_without_create_right_is_rejected_and_nothing_is_written(self):
		site = FakeSite(allowed={LINK})

		with self.assertRaises(PermissionDenied):
			post_paid_invoice(site, press_invoice())

		self.assertEqual(site.tables, {})

	def test_unpaid_invoice_is_rejected(self):
		site = FakeSite()

		with self.assertRaises(ValidationFailed):
			post_paid_invoice(site, press_invoice(status="Unpaid"))

		self.assertEqual(site.tables, {})

	def test_hook_is_the_only_binding_of_the_press_method_name(self):
		self.assertEqual(
			override_target("create-fc-invoice"),
			"press_tr_finance.api.invoice.create_fc_invoice",
		)


if __name__ == "__main__":
	unittest.main()
