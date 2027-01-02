# SPDX-License-Identifier: MIT
"""CC-P381: the basic financial profile keeps ERPNext stock, CRM and support screens closed.

Expected behaviour comes from task CC-P381:

- CC-P381-A: a user opens an item, a price list and an item price. All three open.
- CC-P381-B: a sales and a purchase invoice are submitted. No stock movement is made and the
  stock quantity does not change.
- CC-P381-C: a user opens a warehouse or a stock entry. Access is refused and the menu hides it.

An in-memory `cc-p381` trial site stands for a site with ERPNext. The test enters through the
product path: `tr_localization.install.after_install` and the `doc_events` of `hooks.py`.
Frappe and ERPNext are represented in the test only; no live service is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p381 -v)
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
LOCALIZATION_APP = REPO / "apps" / "tr_localization"
if str(LOCALIZATION_APP) not in sys.path:
	sys.path.insert(0, str(LOCALIZATION_APP))

USER = "accountant@cc-p381.example.test"
ROLE = "Accounts User"
OPEN_TYPES = ("Item", "Price List", "Item Price", "Sales Invoice", "Purchase Invoice", "Warehouse",
	"Stock Entry", "Stock Ledger Entry", "Lead", "Opportunity", "Issue")
WORKSPACES = {"Stock": ("Item", "Warehouse", "Stock Entry"), "CRM": ("Lead",), "Support": ("Issue",),
	"Selling": ("Item", "Price List", "Item Price", "Sales Invoice")}


class TrialSite:
	"""A Frappe site with ERPNext: field defaults, permission rows, workspaces and the stock ledger."""

	def __init__(self, apps=("frappe", "erpnext", "tr_localization"), profile=None):
		self.apps = apps
		self.conf = {} if profile is None else {"trl_erpnext_profile": profile}
		self.defaults = {("Item", "is_stock_item"): 1, ("Sales Invoice", "update_stock"): 0,
			("Purchase Invoice", "update_stock"): 0}
		self.read_only = set()
		self.perms = {doctype: {ROLE: {"read": 1, "write": 1, "create": 1}} for doctype in OPEN_TYPES}
		self.hidden = set()
		self.ledger = []
		self.stock = {}
		self.hooks = ast.literal_eval(_hooks_source()["doc_events"])

	def new_doc(self, doctype, **values):
		doc = {field: default for (owner, field), default in self.defaults.items() if owner == doctype}
		doc.update(doctype=doctype, **values)
		return types.SimpleNamespace(**doc)

	def run_event(self, doc, event):
		for path in _as_list(self.hooks.get(doc.doctype, {}).get(event)):
			module, _sep, function = path.rpartition(".")
			getattr(importlib.import_module(module), function)(doc, event)

	def insert(self, doc):
		self.run_event(doc, "before_insert")
		return doc

	def submit(self, invoice, items):
		"""ERPNext moves stock only when the invoice updates stock and the item keeps stock."""
		self.run_event(invoice, "before_validate")
		sign = 1 if invoice.doctype == "Purchase Invoice" else -1
		for product, qty in items:
			if invoice.update_stock and product.is_stock_item:
				self.ledger.append((invoice.doctype, product.item_code, sign * qty))
				self.stock[product.item_code] = self.stock.get(product.item_code, 0) + sign * qty

	def can_open(self, doctype):
		return bool(self.perms.get(doctype, {}).get(ROLE, {}).get("read"))

	def menu(self):
		return {link for name, links in WORKSPACES.items() if name not in self.hidden
			for link in links if self.can_open(link)}


class SiteGateway:
	"""Test stand-in for `FrappeProfileGateway`, bound to the current trial site."""

	site: TrialSite

	def installed_apps(self):
		return self.site.apps

	def profile(self):
		return self.site.conf.get("trl_erpnext_profile")

	def doctype_exists(self, doctype):
		return doctype in OPEN_TYPES or (doctype, "is_stock_item") in self.site.defaults

	def set_field_default(self, doctype, fieldname, default):
		# Frappe stores a Property Setter value as text and casts it for a Check field.
		self.site.defaults[doctype, fieldname] = int(default)
		self.site.read_only.add((doctype, fieldname))

	def close_doctype(self, doctype):
		for rights in self.site.perms[doctype].values():
			rights.update(dict.fromkeys(rights, 0))

	def hide_workspace(self, name):
		if name in WORKSPACES:
			self.site.hidden.add(name)


def _hooks_source():
	tree = ast.parse((LOCALIZATION_APP / "tr_localization" / "hooks.py").read_text(encoding="utf-8"))
	return {node.targets[0].id: ast.unparse(node.value) for node in tree.body if isinstance(node, ast.Assign)}


def _as_list(paths):
	return [paths] if isinstance(paths, str) else list(paths or ())


class FakeFrappe(types.ModuleType):
	def __init__(self):
		super().__init__("frappe")
		self._ = lambda text: text
		self.flags = types.SimpleNamespace()


class CCP381Test(unittest.TestCase):
	def setUp(self):
		fake = FakeFrappe()
		modules = {"frappe": fake}
		patcher = patch.dict(sys.modules, modules)
		patcher.start()
		self.addCleanup(patcher.stop)
		for name in [n for n in sys.modules if n.startswith("tr_localization")]:
			del sys.modules[name]
		self.profile = importlib.import_module("tr_localization.financial_profile")
		gateway = patch.object(self.profile, "FrappeProfileGateway", SiteGateway)
		gateway.start()
		self.addCleanup(gateway.stop)

	def install(self, site):
		SiteGateway.site = site
		self.profile.apply_basic_financial_profile()
		return site

	def test_cc_p381_a_item_price_list_and_item_price_open(self):
		site = self.install(TrialSite())
		for doctype in ("Item", "Price List", "Item Price"):
			self.assertTrue(site.can_open(doctype), doctype)
			self.assertIn(doctype, site.menu())
		product = site.insert(site.new_doc("Item", item_code="SERVICE-001", is_stock_item=1))
		self.assertEqual(product.is_stock_item, 0)
		self.assertEqual(site.new_doc("Item").is_stock_item, 0)
		self.assertIn(("Item", "is_stock_item"), site.read_only)

	def test_cc_p381_b_invoices_submit_without_stock_movement(self):
		site = self.install(TrialSite())
		product = site.insert(site.new_doc("Item", item_code="GOODS-001"))
		for doctype in ("Sales Invoice", "Purchase Invoice"):
			self.assertEqual(site.new_doc(doctype).update_stock, 0)
			self.assertIn((doctype, "update_stock"), site.read_only)
			site.submit(site.new_doc(doctype, update_stock=1), [(product, 5)])
		self.assertEqual(site.ledger, [])
		self.assertEqual(site.stock.get("GOODS-001", 0), 0)

	def test_cc_p381_c_warehouse_and_stock_entry_are_refused_and_hidden(self):
		site = self.install(TrialSite())
		for doctype in ("Warehouse", "Stock Entry", "Stock Ledger Entry", "Lead", "Opportunity", "Issue"):
			self.assertFalse(site.can_open(doctype), doctype)
			self.assertNotIn(doctype, site.menu())
		self.assertTrue({"Stock", "CRM", "Support"} <= site.hidden)
		self.assertTrue(site.can_open("Sales Invoice"))

	def test_other_profile_and_site_without_erpnext_stay_unchanged(self):
		for site in (TrialSite(profile="logistics"), TrialSite(apps=("frappe", "tr_localization"))):
			self.install(site)
			self.assertTrue(site.can_open("Warehouse"))
			self.assertEqual(site.hidden, set())
			product = site.insert(site.new_doc("Item", item_code="GOODS-002"))
			self.assertEqual(product.is_stock_item, 1)

	def test_install_and_migrate_apply_the_profile(self):
		install = importlib.import_module("tr_localization.install")
		for step in ("after_install", "after_migrate"):
			site = TrialSite()
			SiteGateway.site = site
			installer = install.LocalizationInstaller(lambda: None, lambda **_kw: None, types.SimpleNamespace(
				install_for_existing_companies=lambda: None), lambda: None)
			getattr(installer, step)()
			self.assertFalse(site.can_open("Stock Entry"), step)


if __name__ == "__main__":
	unittest.main()
