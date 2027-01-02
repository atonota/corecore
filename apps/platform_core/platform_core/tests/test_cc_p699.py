# SPDX-License-Identifier: MIT
"""CC-P699: track partial delivery and return of a Sales Order through ERPNext Shipment links."""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
if str(BRIDGE_APP) not in sys.path:
	sys.path.insert(0, str(BRIDGE_APP))

CLERK, VIEWER = "clerk@alpha.example.test", "viewer@alpha.example.test"


class FakePermissionError(Exception):
	http_status_code = 403


class FakeValidationError(Exception):
	http_status_code = 417


class FakeDoesNotExistError(Exception):
	http_status_code = 404


class Row(dict):
	"""In-memory Frappe document with attribute access and a counted `save`."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def save(self):
		self["saves"] = self.get("saves", 0) + 1


class TrialSite:
	"""One tenant site. `grants` maps a user to the DocTypes and rights the role allows."""

	def __init__(self, orders: dict, shipments: dict, grants: dict):
		self.orders, self.shipments, self.grants = orders, shipments, grants
		self.delivery_rows: list[dict] = []
		self.user = CLERK

	def submit_delivery_note(self, name: str, order: str, quantities: dict, is_return: bool = False):
		"""ERPNext status_updater: delivered_qty is the net qty of submitted notes, returns are negative."""
		for so_detail, qty in quantities.items():
			self.delivery_rows.append({"parent": name, "against_sales_order": order, "docstatus": 1})
			line = next(row for row in self.orders[order]["items"] if row["name"] == so_detail)
			line["delivered_qty"] += -qty if is_return else qty
			line["returned_qty"] += qty if is_return else 0

	def frappe_module(self) -> types.ModuleType:
		site = self
		module = types.ModuleType("frappe")
		module.PermissionError, module.ValidationError = FakePermissionError, FakeValidationError
		module.DoesNotExistError = FakeDoesNotExistError
		module.session = types.SimpleNamespace(user=site.user)
		module._ = lambda text: text

		def throw(message, exc=FakeValidationError):
			raise exc(message)

		def whitelist(methods=None):
			def mark(fn):
				fn.whitelisted = True
				return fn

			return mark

		def get_doc(doctype, name):
			table = {"Sales Order": site.orders, "Shipment": site.shipments}[doctype]
			if name not in table:
				raise FakeDoesNotExistError(name)
			return table[name]

		def has_permission(doctype, ptype="read", doc=None):
			return ptype in site.grants.get(site.user, {}).get(doctype, ())

		def get_all(doctype, filters=None, fields=None, pluck=None):
			if doctype == "Delivery Note Item":
				rows = [row for row in site.delivery_rows if all(row[key] == wanted for key, wanted in filters.items())]
			else:
				wanted = set(filters["delivery_note"][1])
				rows = [
					{"parent": name, "delivery_note": note}
					for name, shipment in site.shipments.items()
					for note in shipment["delivery_notes"]
					if note in wanted
				]
			return [row[pluck] for row in rows] if pluck else [Row(row) for row in rows]

		module.throw, module.whitelist, module.get_doc = throw, whitelist, get_doc
		module.has_permission, module.get_all = has_permission, get_all
		return module

	def call(self, action: str, **params):
		with patch.dict(sys.modules, {"frappe": self.frappe_module()}):
			for loaded in [name for name in sys.modules if name.startswith("erpnext_bridge")]:
				sys.modules.pop(loaded, None)
			hooks = importlib.import_module("erpnext_bridge.hooks")
			target = hooks.app_module_actions[action]
			if target not in hooks.website_user_allowed_methods:
				raise AssertionError(f"{target} is not open to Website Users")
			module_name, _dot, function_name = target.rpartition(".")
			endpoint = getattr(importlib.import_module(module_name), function_name)
			if not getattr(endpoint, "whitelisted", False):
				raise AssertionError(f"{target} is not whitelisted")
			return endpoint(**params)


def alpha_site() -> TrialSite:
	order = Row(name="SO-A-0001", docstatus=1, items=[
		Row(name="soi-1", item_code="BOX-10", uom="Nos", qty=10, delivered_qty=0, returned_qty=0),
		Row(name="soi-2", item_code="TAPE-5", uom="Nos", qty=5, delivered_qty=0, returned_qty=0),
	])
	shipment = Row(name="SHIP-A-0001", docstatus=1, status="Submitted", tracking_status="In Progress",
		awb_number="AWB-1", delivery_notes=["DN-A-0001"])
	grants = {
		CLERK: {"Sales Order": ("read",), "Shipment": ("read", "write")},
		VIEWER: {"Sales Order": ("read",), "Shipment": ("read",)},
	}
	site = TrialSite({order.name: order}, {shipment.name: shipment}, grants)
	site.submit_delivery_note("DN-A-0001", order.name, {"soi-1": 6, "soi-2": 5})
	site.submit_delivery_note("DN-A-0002", order.name, {"soi-1": 2}, is_return=True)
	return site


def open_quantities(reply: dict) -> dict:
	return {row["item_code"]: (row["delivered_qty"], row["returned_qty"], row["open_qty"]) for row in reply["items"]}


class TestSalesOrderFulfillment(unittest.TestCase):
	def test_cc_p699_a_partial_delivery_and_return_leave_correct_open_quantity(self):
		site = alpha_site()
		reply = site.call("get_sales_order_fulfillment", sales_order="SO-A-0001")

		self.assertEqual(open_quantities(reply), {"BOX-10": ("4", "2", "6"), "TAPE-5": ("5", "0", "0")})
		self.assertEqual(reply["delivery_notes"], ["DN-A-0001", "DN-A-0002"])
		self.assertEqual(reply["shipments"], [{
			"shipment": "SHIP-A-0001", "status": "Submitted", "tracking_status": "In Progress",
			"awb_number": "AWB-1", "delivery_notes": ["DN-A-0001"],
		}])

	def test_cc_p699_b_repeated_shipment_event_does_not_deliver_twice(self):
		site = alpha_site()
		before = open_quantities(site.call("get_sales_order_fulfillment", sales_order="SO-A-0001"))
		first = site.call("record_shipment_tracking", shipment="SHIP-A-0001", tracking_status="Delivered")
		again = site.call("record_shipment_tracking", shipment="SHIP-A-0001", tracking_status="Delivered")
		# The same shipment listed twice (a replayed link) must not count its delivery note twice.
		site.shipments["SHIP-A-0001"]["delivery_notes"].append("DN-A-0001")
		after = site.call("get_sales_order_fulfillment", sales_order="SO-A-0001")

		self.assertEqual((first["changed"], again["changed"]), (True, False))
		self.assertEqual(site.shipments["SHIP-A-0001"]["saves"], 1)
		self.assertEqual(open_quantities(after), before)
		self.assertEqual(after["shipments"][0]["delivery_notes"], ["DN-A-0001"])
		self.assertEqual(after["shipments"][0]["tracking_status"], "Delivered")

	def test_cc_p699_role_without_write_cannot_record_tracking(self):
		site = alpha_site()
		site.user = VIEWER
		with self.assertRaises(FakePermissionError):
			site.call("record_shipment_tracking", shipment="SHIP-A-0001", tracking_status="Delivered")
		self.assertEqual(site.shipments["SHIP-A-0001"]["tracking_status"], "In Progress")

	def test_cc_p699_unknown_tracking_status_is_refused(self):
		site = alpha_site()
		with self.assertRaises(FakeValidationError):
			site.call("record_shipment_tracking", shipment="SHIP-A-0001", tracking_status="Teleported")

	def test_cc_p699_other_tenant_cannot_read_the_order(self):
		beta = TrialSite({}, {}, {CLERK: {"Sales Order": ("read",)}})
		with self.assertRaises(FakeDoesNotExistError):
			beta.call("get_sales_order_fulfillment", sales_order="SO-A-0001")
		site = alpha_site()
		site.user = "guest.other@beta.example.test"
		with self.assertRaises(FakePermissionError):
			site.call("get_sales_order_fulfillment", sales_order="SO-A-0001")


if __name__ == "__main__":
	unittest.main()
