# SPDX-License-Identifier: MIT
"""CC-P662: Webshop version-16 product publication on a company site.

- CC-P662-A: only a publisher role publishes a Website Item. Webshop gives Stock User write
  access, so a stock clerk is refused. Hiding an item stays open to every writer.
- CC-P662-B: a hidden item stays out of the shop list and the item page, for a guest and a customer.

The tests enter through the entries of `hooks.py`, as Frappe calls them on save and on a shop
request. Two stand-in company sites have their own roles and items. A stand-in Webshop keeps its
own rules: its `has_website_permission` opens every item, its list and item page need `published`.

Run from the repository root:

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p662 -v)
"""

from __future__ import annotations

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

ADAPTER = "platform_core.access.webshop_publication"
WEBSHOP_HOOK = "webshop.webshop.doctype.website_item.website_item.has_website_permission_for_website_item"
CLERK = "clerk@cc-p662-north.example.test"
MANAGER = "manager@cc-p662-south.example.test"
CUSTOMER = "customer@cc-p662-north.example.test"


def _hook_values() -> dict:
	tree = ast.parse((PACKAGE / "hooks.py").read_text())
	values = {}
	for node in tree.body:
		if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
			try:
				values[node.targets[0].id] = ast.literal_eval(node.value)
			except ValueError:
				continue
	return values


class WebsiteItem(dict):
	doctype = "Website Item"

	def __init__(self, name: str, published: int, before: dict | None = None):
		super().__init__(name=name, published=published, route=f"shop/{name.lower()}")
		self.before = before
		self.flags = SimpleNamespace(ignore_permissions=False)

	def is_new(self) -> bool:
		return self.before is None

	def has_value_changed(self, fieldname: str) -> bool:
		return self.before.get(fieldname) != self.get(fieldname)


class CompanySite:
	"""One company site with Webshop, ERPNext and Payments installed."""

	def __init__(self, roles: dict[str, list[str]]):
		self.roles = roles
		self.items = {"ITEM-OPEN": WebsiteItem("ITEM-OPEN", 1), "ITEM-HIDDEN": WebsiteItem("ITEM-HIDDEN", 0)}
		self.hooks = _hook_values()
		self.hooks["has_website_permission"] = {
			"Website Item": [WEBSHOP_HOOK, *self.hooks.get("has_website_permission", {}).get("Website Item", [])],
		}
		self.frappe = self._frappe()

	def _frappe(self) -> types.ModuleType:
		frappe = types.ModuleType("frappe")
		frappe.PermissionError = type("PermissionError", (PermissionError,), {})
		frappe.session = SimpleNamespace(user="Guest")
		frappe.get_roles = lambda user=None: ["Guest", *self.roles.get(user or frappe.session.user, [])]
		frappe._ = lambda text, *args, **kwargs: text

		def throw(message, exc=None, *args, **kwargs):
			raise (exc or ValueError)(message)

		frappe.throw = throw
		return frappe

	def call(self, path: str, **kwargs):
		if path == WEBSHOP_HOOK:
			# Webshop opens every item when products need no sign-in (the default).
			return True
		module, name = path.rsplit(".", 1)
		return getattr(importlib.import_module(module), name)(**kwargs)

	def save(self, user: str, name: str, published: int):
		"""A Desk save of a Website Item: Frappe runs the `validate` hooks before it writes."""
		current = self.items[name]
		doc = WebsiteItem(name, published, before=dict(current))
		self.frappe.session.user = user
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			sys.modules.pop(ADAPTER, None)
			for path in self.hooks["doc_events"]["Website Item"]["validate"]:
				self.call(path, doc=doc, method="validate")
		self.items[name] = doc

	def website_permission(self, user: str, doc: WebsiteItem) -> bool:
		# Frappe 16 `frappe/__init__.py` `has_website_permission`: one falsy hook refuses.
		self.frappe.session.user = user
		with patch.dict(sys.modules, {"frappe": self.frappe}):
			sys.modules.pop(ADAPTER, None)
			hooks = self.hooks["has_website_permission"]["Website Item"]
			return all(self.call(path, doc=doc, ptype="read", user=user, verbose=False) for path in hooks)

	def shop_list(self, user: str) -> list[str]:
		# Webshop's product query reads only published items.
		return [name for name, doc in self.items.items() if doc["published"] and self.website_permission(user, doc)]

	def item_page(self, user: str, name: str) -> bool:
		# Frappe's document page: the route lookup, then the website permission of the record.
		doc = self.items[name]
		return bool(doc["published"]) and self.website_permission(user, doc)


class WebshopPublicationTest(unittest.TestCase):
	def setUp(self):
		self.north = CompanySite({CLERK: ["Stock User"], CUSTOMER: ["Customer"]})
		self.south = CompanySite({MANAGER: ["Website Manager"]})

	def test_only_publisher_publishes_website_item(self):
		with self.assertRaises(PermissionError):
			self.north.save(CLERK, "ITEM-HIDDEN", 1)
		self.assertEqual(self.north.items["ITEM-HIDDEN"]["published"], 0)

		self.south.save(MANAGER, "ITEM-HIDDEN", 1)
		self.assertEqual(self.south.items["ITEM-HIDDEN"]["published"], 1)
		# The other company site is not touched.
		self.assertEqual(self.north.items["ITEM-HIDDEN"]["published"], 0)

		# Hiding stays open: Webshop hides the item of a disabled Item with the same user.
		self.north.save(CLERK, "ITEM-OPEN", 0)
		self.assertEqual(self.north.items["ITEM-OPEN"]["published"], 0)

	def test_hidden_item_stays_out_of_list_and_page(self):
		with self.assertRaises(PermissionError):
			self.north.save(CLERK, "ITEM-HIDDEN", 1)
		for user in ("Guest", CUSTOMER):
			self.assertEqual(self.north.shop_list(user), ["ITEM-OPEN"])
			self.assertTrue(self.north.item_page(user, "ITEM-OPEN"))
			self.assertFalse(self.north.item_page(user, "ITEM-HIDDEN"))
			# A cached route still finds the record: the website permission refuses it too.
			self.assertFalse(self.north.website_permission(user, self.north.items["ITEM-HIDDEN"]))
		# A publisher previews the hidden item.
		self.assertTrue(self.south.website_permission(MANAGER, self.south.items["ITEM-HIDDEN"]))


if __name__ == "__main__":
	unittest.main()
