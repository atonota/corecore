# SPDX-License-Identifier: MIT
"""Partial delivery and return tracking of one Sales Order through ERPNext (CC-P699).

ERPNext is the only owner of the delivered quantity. Its Delivery Note status updater keeps
`Sales Order Item.delivered_qty` as the net quantity of submitted notes; a return note has a
negative quantity, so it lowers the delivered quantity and raises `returned_qty`
(erpnext/stock/doctype/delivery_note/delivery_note.py, `DeliveryNote.__init__` and
`update_status_updater_args`, ERPNext 16.64.1). This module only reads those values.

A Shipment links delivery notes through its `shipment_delivery_note` child table. A carrier event
only sets the Shipment `tracking_status` field (allow_on_submit). It never changes a quantity, so a
repeated event cannot deliver the same goods twice. A delivery note that appears twice under one
Shipment is listed once.
"""

from __future__ import annotations

from decimal import Decimal

SALES_ORDER_DOCTYPE = "Sales Order"
SHIPMENT_DOCTYPE = "Shipment"
TRACKING_STATUSES = ("In Progress", "Delivered", "Returned", "Lost")


def _quantity(stored: object) -> Decimal:
	return Decimal(str(stored or 0))


def _text(quantity: Decimal) -> str:
	return format(quantity.normalize(), "f")


class FulfillmentService:
	"""Reads fulfillment from ERPNext records with the caller's rights on the current site."""

	def __init__(self, frappe_module=None):
		if frappe_module is None:
			import frappe as frappe_module
		self._frappe = frappe_module

	def _document(self, doctype: str, name: str, ptype: str):
		frappe = self._frappe
		document = frappe.get_doc(doctype, name)
		if not frappe.has_permission(doctype, ptype, doc=document):
			frappe.throw(frappe._("You do not have permission to use this record."), frappe.PermissionError)
		return document

	def sales_order_fulfillment(self, sales_order: str) -> dict:
		"""Return ordered, delivered, returned and open quantity per line and the linked shipments."""
		frappe = self._frappe
		order = self._document(SALES_ORDER_DOCTYPE, sales_order, "read")
		items = []
		for row in order.get("items") or ():
			ordered, delivered = _quantity(row.qty), _quantity(row.delivered_qty)
			items.append({
				"so_detail": row.name,
				"item_code": row.item_code,
				"uom": row.uom,
				"qty": _text(ordered),
				"delivered_qty": _text(delivered),
				"returned_qty": _text(_quantity(row.get("returned_qty"))),
				"open_qty": _text(max(ordered - delivered, Decimal(0))),
			})
		# list-limit: the submitted delivery notes of one Sales Order.
		notes = sorted(set(frappe.get_all(
			"Delivery Note Item",
			filters={"against_sales_order": order.name, "docstatus": 1},
			pluck="parent",
		)))
		return {"sales_order": order.name, "items": items, "delivery_notes": notes, "shipments": self._shipments(notes)}

	def _shipments(self, notes: list[str]) -> list[dict]:
		frappe = self._frappe
		if not notes:
			return []
		linked: dict[str, set[str]] = {}
		# list-limit: the Shipment links of the delivery notes of one Sales Order.
		for link in frappe.get_all(
			"Shipment Delivery Note",
			filters={"parenttype": SHIPMENT_DOCTYPE, "delivery_note": ("in", notes)},
			fields=["parent", "delivery_note"],
		):
			linked.setdefault(link.parent, set()).add(link.delivery_note)
		found = []
		for name in sorted(linked):
			shipment = frappe.get_doc(SHIPMENT_DOCTYPE, name)
			if shipment.docstatus == 2 or not frappe.has_permission(SHIPMENT_DOCTYPE, "read", doc=shipment):
				continue
			found.append({
				"shipment": name,
				"status": shipment.status,
				"tracking_status": shipment.tracking_status,
				"awb_number": shipment.awb_number,
				"delivery_notes": sorted(linked[name]),
			})
		return found

	def record_shipment_tracking(self, shipment: str, tracking_status: str) -> dict:
		"""Set the carrier tracking status once. The same event again changes nothing."""
		frappe = self._frappe
		if tracking_status not in TRACKING_STATUSES:
			frappe.throw(frappe._("Unknown shipment tracking status."), frappe.ValidationError)
		document = self._document(SHIPMENT_DOCTYPE, shipment, "write")
		if document.docstatus == 2:
			frappe.throw(frappe._("A cancelled shipment cannot be tracked."), frappe.ValidationError)
		changed = document.tracking_status != tracking_status
		if changed:
			document.tracking_status = tracking_status
			document.save()
		return {"shipment": document.name, "tracking_status": tracking_status, "changed": changed}
