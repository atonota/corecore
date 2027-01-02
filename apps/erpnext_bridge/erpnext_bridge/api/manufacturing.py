# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint that completes an ERPNext Work Order (CC-P686)."""

from __future__ import annotations

import frappe
from frappe import _

from erpnext_bridge.api.purchasing import _require_signed_in_caller
from erpnext_bridge.manufacturing import STOCK_ENTRY_DOCTYPE, WorkOrderCompletionService


@frappe.whitelist(methods=["POST"])
def complete_work_order(work_order: str, qty: object, operation_key: str | None = None) -> dict:
	"""Post one submitted Manufacture Stock Entry for a Work Order, or return the earlier one."""
	_require_signed_in_caller()
	if not frappe.has_permission(STOCK_ENTRY_DOCTYPE, "submit"):
		frappe.throw(_("You do not have permission to complete a work order."), frappe.PermissionError)
	return WorkOrderCompletionService(frappe_module=frappe).complete_work_order(
		work_order=work_order, qty=qty, operation_key=operation_key
	)
