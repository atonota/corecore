# SPDX-License-Identifier: MIT
"""CC-P661: item variants through ERPNext Item, called from the `erpnext_bridge/hooks.py` actions.

ERPNext `erpnext.controllers.item_variant` is represented by a small in-memory stand-in that keeps
the upstream rules: unknown attributes are dropped by `create_variant`, values are checked by
`validate_item_variant_attributes` and `get_variant` finds an exact match.
"""

from __future__ import annotations

import ast
import copy
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
for app_path in (REPO / "apps" / "platform_core", REPO / "apps" / "erpnext_bridge"):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

from platform_core.sdk.business_documents import BusinessDocumentRequestError  # noqa: E402

STOCK_MANAGER, SALES_USER = "stock@cc-p661.example.test", "sales@cc-p661.example.test"
SHIRT, CLEANING = "SHIRT", "CLEANING"
ALLOWED = {"Color": {"Red": "RED", "Blue": "BLU"}, "Size": {"M": "M", "L": "L"}}


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class TrialDoc(dict):
	"""Frappe document stand-in with attribute access and `insert()` into the trial site."""

	def __init__(self, site: TrialSite, fields: dict):
		super().__init__(fields)
		self._site = site

	__getattr__ = dict.get

	def __setattr__(self, key, new_value):
		if key == "_site":
			object.__setattr__(self, key, new_value)
		else:
			self[key] = new_value

	def insert(self):
		self._site.insert_item(dict(self))
		return self


class TrialSite:
	"""One isolated tenant site with a colour and size template, a service template and stock bins."""

	def __init__(self, name: str, *, copies_stock_flag: bool = True):
		self.name, self.user = name, STOCK_MANAGER
		self.roles = {STOCK_MANAGER: {"Item Manager", "Stock User"}, SALES_USER: {"Sales User"}}
		self.copies_stock_flag = copies_stock_flag
		template_attrs = [{"attribute": attr} for attr in ALLOWED]
		self.tables = {
			"Item": {
				SHIRT: {"item_code": SHIRT, "has_variants": 1, "is_stock_item": 1, "attributes": template_attrs},
				CLEANING: {"item_code": CLEANING, "has_variants": 1, "is_stock_item": 0, "attributes": template_attrs},
			},
			"Bin": {},
		}

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **_kw):
		allowed = self.user != "Guest" and (ptype == "read" or "Item Manager" in self.roles.get(self.user, ()))
		if not allowed and throw:
			raise FakePermissionError(f"Denied {ptype} {doctype}")
		return allowed

	def get_doc(self, doctype, name):
		if name not in self.tables[doctype]:
			raise FakeDoesNotExistError(f"{doctype} {name}")
		return TrialDoc(self, copy.deepcopy(self.tables[doctype][name]))

	def get_list(self, doctype, filters=None, fields=None, **_kw):
		self.has_permission(doctype, "read", throw=True)
		rows = [r for r in self.tables[doctype].values() if all(r.get(k) == v for k, v in (filters or {}).items())]
		return [{f: r.get(f) for f in fields} for r in rows]

	def insert_item(self, row):
		if row["item_code"] in self.tables["Item"]:
			raise FakeValidationError("Duplicate item code")
		self.tables["Item"][row["item_code"]] = row

	def validate_item_variant_attributes(self, template_doc, args=None):
		for attribute, choice in args.items():
			if choice not in ALLOWED.get(attribute, {}):
				raise FakeValidationError(f"{choice} is not a valid Value for Attribute {attribute}")

	def get_variant(self, template, args=None, **_kw):
		self.has_permission("Item", doc=template, throw=True)
		for code, row in self.tables["Item"].items():
			pairs = {(a["attribute"], a.get("attribute_value")) for a in row.get("attributes", ())}
			if row.get("variant_of") == template and pairs == set(args.items()):
				return code
		return None

	def create_variant(self, template_code, args, use_template_image=False):
		self.has_permission("Item", "create", throw=True)
		template = self.tables["Item"][template_code]
		rows = [{"attribute": a["attribute"], "attribute_value": args[a["attribute"]]} for a in template["attributes"] if a["attribute"] in args]
		code = "-".join([template_code, *(ALLOWED[r["attribute"]][r["attribute_value"]] for r in rows)])
		stock_flag = template["is_stock_item"] if self.copies_stock_flag else 1
		return TrialDoc(self, {"item_code": code, "variant_of": template_code, "attributes": rows, "is_stock_item": stock_flag})

	def frappe_module(self):
		site = self
		frappe = types.ModuleType("frappe")
		frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError = FakePermissionError, FakeValidationError, FakeDoesNotExistError
		frappe.session, frappe.local = types.SimpleNamespace(user=site.user), types.SimpleNamespace(site=site.name)
		frappe.has_permission, frappe.get_doc, frappe.get_list = site.has_permission, site.get_doc, site.get_list
		frappe.get_installed_apps = lambda **_kw: ["frappe", "erpnext", "platform_core", "erpnext_bridge"]
		frappe.get_attr = lambda path: getattr(site, path.rpartition(".")[2])
		frappe.parse_json = lambda raw: ast.literal_eval(raw)
		frappe._ = lambda text, context=None: text

		def throw(msg, exc=FakeValidationError):
			raise exc(msg)

		def whitelist(methods=None, allow_guest=False):
			def register(fn):
				fn.whitelisted, fn.allowed_methods = True, list(methods or ["GET", "POST"])
				return fn

			return register

		frappe.throw, frappe.whitelist = throw, whitelist
		return frappe


def call_action(site: TrialSite, action: str, **params):
	"""Resolve `action` through the bridge hooks and call the whitelisted endpoint as `site.user`."""
	tree = ast.parse((REPO / "apps/erpnext_bridge/erpnext_bridge/hooks.py").read_text(encoding="utf-8"))
	hooks = {n.targets[0].id: ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)}
	target = hooks["app_module_actions"][action]
	if target not in hooks["website_user_allowed_methods"]:
		raise AssertionError(f"{target} is not open to website users")
	with patch.dict(sys.modules, {"frappe": site.frappe_module()}):
		for loaded in [k for k in sys.modules if k.startswith("erpnext_bridge.")]:
			sys.modules.pop(loaded, None)
		module_name, _dot, fn_name = target.rpartition(".")
		endpoint = getattr(importlib.import_module(module_name), fn_name)
		if not getattr(endpoint, "whitelisted", False):
			raise AssertionError(f"{target} is not whitelisted")
		return endpoint(**params)


class TestItemVariants(unittest.TestCase):
	def test_cc_p661_a_color_size_variants_keep_separate_codes_and_stock(self):
		site = TrialSite("tenant-a.example.test")
		red = call_action(site, "ensure_item_variant", template=SHIRT, attributes={"Color": "Red", "Size": "M"})
		blue = call_action(site, "ensure_item_variant", template=SHIRT, attributes='{"Color": "Blue", "Size": "L"}')
		self.assertEqual((red["item_code"], blue["item_code"], red["created"], blue["created"]), ("SHIRT-RED-M", "SHIRT-BLU-L", True, True))
		site.tables["Bin"] = {
			"BIN-1": {"item_code": "SHIRT-RED-M", "warehouse": "Stores - A", "actual_qty": 7.0, "projected_qty": 7.0},
			"BIN-2": {"item_code": "SHIRT-BLU-L", "warehouse": "Stores - A", "actual_qty": 2.0, "projected_qty": 2.0},
		}
		red_stock = call_action(site, "get_item_variant_stock", item_code="SHIRT-RED-M")
		blue_stock = call_action(site, "get_item_variant_stock", item_code="SHIRT-BLU-L")
		self.assertEqual(([w["actual_qty"] for w in red_stock["warehouses"]], [w["actual_qty"] for w in blue_stock["warehouses"]]), ([7.0], [2.0]))
		self.assertEqual(red_stock["attributes"], {"Color": "Red", "Size": "M"})
		again = call_action(site, "ensure_item_variant", template=SHIRT, attributes={"Size": "M", "Color": "Red"})
		self.assertEqual((again["item_code"], again["created"], len(site.tables["Item"])), ("SHIRT-RED-M", False, 4))
		other_tenant = TrialSite("tenant-b.example.test")
		with self.assertRaises(FakeDoesNotExistError):
			call_action(other_tenant, "get_item_variant_stock", item_code="SHIRT-RED-M")

	def test_cc_p661_b_invalid_combination_creates_nothing_and_service_needs_no_stock(self):
		site = TrialSite("tenant-a.example.test", copies_stock_flag=False)
		for bad in ({"Color": "Green", "Size": "M"}, {"Color": "Red"}, {"Color": "Red", "Size": "M", "Fit": "Slim"}):
			before = copy.deepcopy(site.tables)
			with self.assertRaises(BusinessDocumentRequestError) as refusal:
				call_action(site, "ensure_item_variant", template=SHIRT, attributes=bad)
			self.assertEqual((refusal.exception.reason, site.tables), ("invalid_variant_combination", before))
		service = call_action(site, "ensure_item_variant", template=CLEANING, attributes={"Color": "Blue", "Size": "L"})
		self.assertEqual((service["item_code"], service["is_stock_item"]), ("CLEANING-BLU-L", False))
		self.assertEqual(site.tables["Item"]["CLEANING-BLU-L"]["is_stock_item"], 0)
		stock = call_action(site, "get_item_variant_stock", item_code="CLEANING-BLU-L")
		self.assertEqual((stock["stock_required"], stock["warehouses"]), (False, []))

	def test_ensure_item_variant_guest_denied(self):
		for caller in (SALES_USER, "Guest"):
			site = TrialSite("tenant-a.example.test")
			site.user, before = caller, copy.deepcopy(site.tables)
			with self.assertRaises(FakePermissionError):
				call_action(site, "ensure_item_variant", template=SHIRT, attributes={"Color": "Red", "Size": "M"})
			self.assertEqual(site.tables, before)

	def test_ensure_item_variant_foreign_data_denied(self):
		tenant_a, tenant_b = TrialSite("tenant-a.example.test"), TrialSite("tenant-b.example.test")
		tenant_a.tables["Item"]["JACKET"] = {"item_code": "JACKET", "has_variants": 1, "is_stock_item": 1, "attributes": []}
		before = copy.deepcopy(tenant_b.tables)
		with self.assertRaises(FakeDoesNotExistError):
			call_action(tenant_b, "ensure_item_variant", template="JACKET", attributes={"Color": "Red", "Size": "M"})
		self.assertEqual(tenant_b.tables, before)

	def test_get_item_variant_stock_guest_denied(self):
		site = TrialSite("tenant-a.example.test")
		call_action(site, "ensure_item_variant", template=SHIRT, attributes={"Color": "Red", "Size": "M"})
		site.user = "Guest"
		with self.assertRaises(FakePermissionError):
			call_action(site, "get_item_variant_stock", item_code="SHIRT-RED-M")

	def test_get_item_variant_stock_foreign_data_denied(self):
		tenant_a, tenant_b = TrialSite("tenant-a.example.test"), TrialSite("tenant-b.example.test")
		call_action(tenant_a, "ensure_item_variant", template=SHIRT, attributes={"Color": "Red", "Size": "M"})
		tenant_a.tables["Bin"]["BIN-1"] = {"item_code": "SHIRT-RED-M", "warehouse": "Stores - A", "actual_qty": 7.0}
		with self.assertRaises(FakeDoesNotExistError):
			call_action(tenant_b, "get_item_variant_stock", item_code="SHIRT-RED-M")

if __name__ == "__main__":
	unittest.main()
