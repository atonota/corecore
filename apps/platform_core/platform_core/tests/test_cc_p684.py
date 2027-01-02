# SPDX-License-Identifier: MIT
"""CC-P684: stock and stockless ERPNext profiles stay apart.

Expected behaviour comes from task CC-P684:

- CC-P684-A: the CC-P381 basic financial profile keeps stock closed. A separate trial site with
  the logistics profile runs a Stock Entry for a permitted role and refuses an unpermitted role.
- CC-P684-B: while the stock module is closed, neither the menu, a direct endpoint nor an AI
  write makes a stock movement, even with a re-granted permission or `ignore_permissions`.

Two in-memory tenants stand for two ERPNext sites. The test enters through the product path:
`tr_localization.install.after_install` and the `doc_events` of `hooks.py`. Frappe and ERPNext
are represented in the test only; no live service is called.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p684 -v)
"""

import importlib
import sys
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p381 import FakeFrappe, SiteGateway, TrialSite

STOCK_USER = "Stock User"
SALES_USER = "Sales User"


class GuardedFrappe(FakeFrappe):
	PermissionError = type("PermissionError", (Exception,), {})

	def throw(self, message, exc=Exception):
		raise exc(message)


class StockSite(TrialSite):
	"""A trial site where a Stock Entry moves stock after the permission check and `validate`."""

	def __init__(self, profile=None):
		super().__init__(profile=profile)
		self.perms["Stock Entry"][STOCK_USER] = {"read": 1, "write": 1, "create": 1, "submit": 1}

	def submit_stock_entry(self, role, item_code, qty, ignore_permissions=False):
		entry = self.new_doc("Stock Entry", stock_entry_type="Material Receipt", item_code=item_code)
		if not ignore_permissions and not self.perms.get("Stock Entry", {}).get(role, {}).get("submit"):
			raise sys.modules["frappe"].PermissionError("Stock Entry")
		self.run_event(entry, "validate")
		self.ledger.append(("Stock Entry", item_code, qty))
		self.stock[item_code] = self.stock.get(item_code, 0) + qty
		return entry


class CCP684Test(unittest.TestCase):
	def setUp(self):
		self.frappe = GuardedFrappe()
		patcher = patch.dict(sys.modules, {"frappe": self.frappe})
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
		importlib.import_module("tr_localization.install").LocalizationInstaller(
			lambda: None, lambda **_kw: None, type("Taxes", (), {"install_for_existing_companies": staticmethod(
				lambda: None)}), lambda: None).after_install()
		return site

	def test_cc_p684_a_financial_site_closed_and_logistics_site_runs_stock_entry(self):
		financial = self.install(StockSite())
		logistics = self.install(StockSite(profile="logistics"))
		SiteGateway.site = financial
		self.assertNotIn("Stock Entry", financial.menu())
		self.assertFalse(financial.can_open("Stock Entry"))

		SiteGateway.site = logistics
		logistics.submit_stock_entry(STOCK_USER, "GOODS-684", 7)
		self.assertEqual(logistics.stock["GOODS-684"], 7)
		with self.assertRaises(self.frappe.PermissionError):
			logistics.submit_stock_entry(SALES_USER, "GOODS-684", 3)
		self.assertEqual(logistics.ledger, [("Stock Entry", "GOODS-684", 7)])
		self.assertEqual(financial.ledger, [])

	def test_cc_p684_b_closed_module_refuses_endpoint_and_ai_stock_movements(self):
		for profile in (None, "basic_financial", "logistic"):
			site = self.install(StockSite(profile=profile))
			self.assertNotIn("Stock Entry", site.menu(), profile)
			# A direct endpoint after someone re-grants the permission row.
			site.perms["Stock Entry"][STOCK_USER]["submit"] = 1
			with self.assertRaises(self.frappe.PermissionError, msg=profile):
				site.submit_stock_entry(STOCK_USER, "GOODS-685", 2)
			# An AI or server write that skips the permission check.
			with self.assertRaises(self.frappe.PermissionError, msg=profile):
				site.submit_stock_entry("Administrator", "GOODS-685", 2, ignore_permissions=True)
			self.assertEqual(site.ledger, [], profile)
			self.assertEqual(site.stock, {}, profile)


if __name__ == "__main__":
	unittest.main()
