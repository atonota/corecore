"""G-97: the hidden flag and the order of the shared workspaces of a site (AJA-2633, AJA-2960).

Frappe 16 lets only a “Workspace Manager” write a shared `Workspace` record, and no panel role gets
that role. A standard workspace is one an application installed. Frappe keeps the site's own
settings of such a page in a second record, the `Custom Workspace` layer, and reads the layer
itself (`frappe.desk.desktop.get_workspaces`). The shell reads the same list.

The three functions below write only three values of the layer: `visibility`, `override_sequence`
and `sequence_id`. The record of the application never changes, so an update of the application
keeps the tenant's setting. The icon, the colour, the content and the roles of the layer are the
operator's and stay as they are.

A shared page the operator made on the site is not standard. Frappe has no layer for it, so it is
locked here. Hiding a page is not a security setting: the permissions of its targets still decide.
"""

import math

import frappe
from frappe import _
from frappe.desk.doctype.custom_workspace.custom_workspace import (
	get_customization,
	upsert_property_customization,
)
from frappe.utils import cint, flt

from platform_core.access import tenant_admin

PAGE_FIELDS = ["name", "title", "module", "is_hidden", "sequence_id", "public", "standard"]


def _row(page) -> dict:
	"""One page as the panel shows it: the layer is applied the way Frappe applies it."""
	hidden = cint(page.is_hidden)
	order = flt(page.sequence_id)
	layer = get_customization(page.name) if page.standard else None
	if layer:
		if layer.visibility == "Hidden":
			hidden = 1
		elif layer.visibility == "Visible":
			hidden = 0
		if layer.override_sequence:
			order = flt(layer.sequence_id)
	return {
		"name": page.name,
		"title": page.title,
		"module": page.module,
		"hidden": hidden,
		"sequence_id": order,
		"locked": 0 if page.standard else 1,
	}


def _page(workspace: str):
	# The endpoint reads the one page it changes (exception to G-3).
	page = frappe.db.get_value("Workspace", workspace, PAGE_FIELDS, as_dict=True) if workspace else None
	if not page:
		frappe.throw(_("Workspace {0} not found.").format(workspace), frappe.DoesNotExistError)
	return page


def _require_open_page(workspace: str):
	"""The page, or 403: developer mode, a page that is not shared and a page of the site."""
	tenant_admin.require_manager()
	# No caller is let through: the rule of the decision has no exception.
	if tenant_admin.developer_mode():
		tenant_admin._deny(_("Workspaces cannot be changed while developer mode is on."))
	page = _page(workspace)
	if not page.public:
		tenant_admin._deny(_("Only a shared workspace can change here."))
	if not page.standard:
		tenant_admin._deny(_("Only the operator changes the workspace {0}.").format(page.name))
	return page


def _hidden(flag) -> str:
	if isinstance(flag, bool) or flag in (0, 1, "0", "1"):
		return "Hidden" if cint(flag) else "Visible"
	frappe.throw(_("The hidden flag must be 0 or 1."))


def _order(number) -> float:
	# `True` is a number in Python. It is not an order.
	if isinstance(number, bool) or not isinstance(number, int | float):
		frappe.throw(_("The order must be a number from 0 up."))
	try:
		# A whole number too long for a decimal number raises `OverflowError`.
		order = float(number)
	except OverflowError:
		order = math.inf
	if not math.isfinite(order) or order < 0:
		frappe.throw(_("The order must be a number from 0 up."))
	return order


def list_workspaces() -> dict:
	"""Every shared workspace of the site, in the order the shell shows them."""
	tenant_admin.require_manager()
	# Only the shared pages and only the columns of the list are read (exception to G-3).
	# list-limit: the shared workspaces of one site. A manager adds each one by hand.
	pages = frappe.get_all("Workspace", filters={"public": 1}, fields=PAGE_FIELDS, limit=0)
	rows = [_row(page) for page in pages]
	rows.sort(key=lambda row: (row["sequence_id"], row["name"]))
	return {"workspaces": rows}


def set_workspace_layout(workspace: str, hidden=None, sequence_id=None) -> dict:
	"""Hides or shows a standard shared workspace, sets its order, or both."""
	page = _require_open_page(workspace)
	changes = {}
	if hidden is not None:
		changes["visibility"] = _hidden(hidden)
	if sequence_id is not None:
		changes["override_sequence"] = True
		changes["sequence_id"] = _order(sequence_id)
	if not changes:
		frappe.throw(_("Send the hidden flag, the order or both."))
	# The caller's right was checked above. Frappe writes the record without a permission check.
	upsert_property_customization(page.name, **changes)
	return _row(page)


def reset_workspace_layout(workspace: str) -> dict:
	"""The page shows the hidden flag and the order of the application again.

	The record is not deleted: the operator may keep content or roles in it.
	"""
	page = _require_open_page(workspace)
	# The endpoint reads the one record it changes (exception to G-3).
	if frappe.db.exists("Custom Workspace", page.name):
		upsert_property_customization(page.name, visibility="Inherit", override_sequence=False)
	return _row(page)
