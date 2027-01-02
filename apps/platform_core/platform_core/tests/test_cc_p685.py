# SPDX-License-Identifier: MIT
"""CC-P685: read a two-level bill of materials through ERPNext BOM without copying the tree."""

from __future__ import annotations

import copy
import importlib
import sys
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p443 import (
	COMPANY_ALPHA,
	COMPANY_BETA,
	USER_BETA_MANAGER,
	USER_MANAGER,
	FakePermissionError,
	OccupancyTrialSite,
)

USER_NO_ROLE = "sales@cc-p685.example.test"
MANUFACTURING_ROLE = "Manufacturing User"


def _bom(name, item_code, company, *, active=1, default=1, docstatus=1, quantity=1, uom="Nos", items=()):
	rows = [dict(zip(("item_code", "qty", "uom", "stock_qty", "stock_uom", "conversion_factor", "bom_no"), row)) for row in items]
	return {
		"doctype": "BOM", "name": name, "item": item_code, "company": company, "is_active": active, "is_default": default,
		"docstatus": docstatus, "quantity": quantity, "uom": uom, "items": rows,
	}


class BomTrialSite(OccupancyTrialSite):
	"""Isolated `erp02` trial site: two companies, a two-level BOM, inactive BOMs and three roles."""

	def __init__(self):
		super().__init__(with_hrms=False)
		self.roles |= {USER_MANAGER: [MANUFACTURING_ROLE], USER_BETA_MANAGER: [MANUFACTURING_ROLE], USER_NO_ROLE: ["Sales User"]}
		self.user_companies[USER_NO_ROLE] = {COMPANY_ALPHA}
		self.doctypes = {"Company", "BOM"}
		bom_rows = [
			_bom("BOM-TABLE-001", "TABLE", COMPANY_ALPHA, items=[
				("TOP", 1, "Nos", 1, "Nos", 1, "BOM-TOP-001"),
				("SCREW", 2, "Box", 200, "Nos", 100, ""),
				("LEG", 4, "Nos", 4, "Nos", 1, "BOM-LEG-OLD"),
			]),
			_bom("BOM-TOP-001", "TOP", COMPANY_ALPHA, quantity=2, items=[
				("PLANK", 3, "Nos", 3, "Nos", 1, ""), ("GLUE", 0.25, "Kg", 250, "Gram", 1000, ""),
			]),
			_bom("BOM-LEG-OLD", "LEG", COMPANY_ALPHA, active=0, default=0, items=[("STEEL", 1.5, "Meter", 1.5, "Meter", 1, "")]),
			_bom("BOM-TABLE-OLD", "TABLE", COMPANY_ALPHA, active=0, items=[("PLANK", 9, "Nos", 9, "Nos", 1, "")]),
			_bom("BOM-TABLE-B", "TABLE", COMPANY_BETA, items=[("PLANK", 7, "Nos", 7, "Nos", 1, "")]),
		]
		self.tables["BOM"] = {row["name"]: row for row in bom_rows}

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **kw):
		if doctype == "BOM" and MANUFACTURING_ROLE not in self.roles.get(self.user, ()):
			if throw:
				raise FakePermissionError("Denied BOM")
			return False
		return super().has_permission(doctype, ptype, doc=doc, throw=throw, **kw)


class TestBillOfMaterialsRead(unittest.TestCase):
	def test_child_bom_stays_within_the_requested_company_for_multi_company_reader(self):
		for child in ("BOM-TOP-001", "BOM-LEG-OLD"):
			site = BomTrialSite()
			site.tables["BOM"][child]["company"] = COMPANY_BETA
			with patch.object(site, "has_permission", return_value=True), self.subTest(child=child):
				with self.assertRaises(FakePermissionError):
					self.call_bom(site, company=COMPANY_ALPHA, item_code="TABLE")

	def call_bom(self, site: BomTrialSite, **params) -> dict:
		with patch.dict(sys.modules, site.runtime_modules()):
			hooks = site.bridge_hooks()
			target = hooks["app_module_actions"]["get_bill_of_materials"]
			self.assertIn(target, hooks["website_user_allowed_methods"])
			self.assertIn("erpnext_bridge.bom_ai_tools.declarations", hooks["ai_tools"])
			for loaded in [name for name in sys.modules if name.startswith("erpnext_bridge.")]:
				sys.modules.pop(loaded, None)
			mod_name, _dot, fn_name = target.rpartition(".")
			endpoint = getattr(importlib.import_module(mod_name), fn_name)
			self.assertTrue(endpoint.whitelisted)
			return endpoint(**params)

	def test_cc_p685_a_two_level_quantities_and_units_match_erpnext(self):
		site = BomTrialSite()
		before = copy.deepcopy(site.tables)
		tree = self.call_bom(site, company=COMPANY_ALPHA, item_code="TABLE")["bom"]

		self.assertEqual((tree["bom"], tree["quantity"], tree["uom"], tree["is_active"]), ("BOM-TABLE-001", "1.00", "Nos", True))
		top, screw, leg = tree["components"]
		self.assertEqual(
			(screw["item"], screw["qty"], screw["uom"], screw["stock_qty"], screw["stock_uom"], screw["conversion_factor"], screw["bom"]),
			("SCREW", "2.00", "Box", "200.00", "Nos", "100.00", None),
		)
		sub = top["bom"]
		self.assertEqual((sub["bom"], sub["quantity"], sub["uom"], sub["is_active"]), ("BOM-TOP-001", "2.00", "Nos", True))
		self.assertEqual(
			[(row["item"], row["qty"], row["uom"], row["stock_qty"], row["stock_uom"]) for row in sub["components"]],
			[("PLANK", "3.00", "Nos", "3.00", "Nos"), ("GLUE", "0.25", "Kg", "250.00", "Gram")],
		)
		self.assertEqual(site.tables, before)

	def test_cc_p685_b_inactive_bom_is_not_returned_as_active(self):
		site = BomTrialSite()
		leg = self.call_bom(site, company=COMPANY_ALPHA, item_code="TABLE")["bom"]["components"][2]
		self.assertEqual((leg["bom"], leg["inactive_bom"]), (None, "BOM-LEG-OLD"))

		site.tables["BOM"]["BOM-TABLE-001"]["is_active"] = 0
		for params in ({"item_code": "TABLE"}, {"item_code": "TABLE", "bom": "BOM-TABLE-OLD"}, {"item_code": "LEG", "bom": "BOM-LEG-OLD"}):
			with self.subTest(params=params):
				with self.assertRaises(Exception) as refusal:
					self.call_bom(site, company=COMPANY_ALPHA, **params)
				self.assertEqual(getattr(refusal.exception, "reason", None), "inactive_bom")

	def test_cc_p685_unauthorized_roles_and_foreign_company_are_refused(self):
		for caller, company, bom in (
			("Guest", COMPANY_ALPHA, None), (USER_NO_ROLE, COMPANY_ALPHA, None),
			(USER_BETA_MANAGER, COMPANY_ALPHA, "BOM-TABLE-001"), (USER_MANAGER, COMPANY_ALPHA, "BOM-TABLE-B"),
		):
			site = BomTrialSite()
			site.user = caller
			with self.subTest(caller=caller, bom=bom):
				with self.assertRaises(FakePermissionError) as refusal:
					self.call_bom(site, company=company, item_code="TABLE", bom=bom)
				self.assertEqual(refusal.exception.http_status_code, 403)

	def test_cc_p685_other_tenant_reads_own_bom(self):
		site = BomTrialSite()
		site.user = USER_BETA_MANAGER
		tree = self.call_bom(site, company=COMPANY_BETA, item_code="TABLE")["bom"]
		self.assertEqual([(row["item"], row["qty"]) for row in tree["components"]], [("PLANK", "7.00")])


if __name__ == "__main__":
	unittest.main()
