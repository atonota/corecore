# SPDX-License-Identifier: MIT
"""Two orders cannot reserve the same last stock unit (CC-P690).

ERPNext's Stock Reservation Entry checks the quantity in `before_submit` with
`get_available_qty_to_reserve` (erpnext commit 3eb2a94). That query locks the submitted
reservations only. When no reservation exists yet, two requests read the same free unit and both
submit. The `validate` hook below runs before `before_submit`. It locks the item's Bin row, so the
second request waits for the first commit. Then it repeats ERPNext's own check with ERPNext's own
function. ERPNext stays the single owner of the stock and reservation data.
"""

import frappe


def serialize_reservation(doc, method=None) -> None:
	"""Stock Reservation Entry `validate`: one reservation per item and warehouse at a time."""
	if doc.get("_action") != "submit":
		return
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_available_qty_to_reserve,
	)

	filters = {"item_code": doc.item_code, "warehouse": doc.warehouse}
	frappe.db.get_value("Bin", filters, "name", for_update=True)
	available = get_available_qty_to_reserve(doc.item_code, doc.warehouse, ignore_sre=doc.name)
	if doc.reserved_qty > available:
		frappe.throw(
			frappe._("Only {0} of item {1} is free in warehouse {2}. Another order reserved it.").format(
				max(available, 0), frappe.bold(doc.item_code), frappe.bold(doc.warehouse)
			),
			frappe.ValidationError,
		)
