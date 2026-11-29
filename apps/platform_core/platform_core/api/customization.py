"""G-97 customization endpoints. The business rules are in `platform_core.access.customization`
and `platform_core.access.workspace_layout`.

Contract: `contracts/platform_core-customization.openapi.yaml`.
"""

import frappe

from platform_core.access import customization, workspace_layout


@frappe.whitelist(methods=["GET"])
def list_field_properties(doctype: str) -> dict:
	"""The label and hidden records of a type. “System Manager” and “Tenant Admin” only."""
	return customization.list_field_properties(doctype)


@frappe.whitelist(methods=["POST"])
def set_field_property(doctype: str, fieldname: str, property: str, property_value: object = None) -> dict:  # noqa: A002
	"""Adds or changes the label or the hidden flag of a field. Same callers as the list."""
	return customization.set_field_property(doctype, fieldname, property, property_value)


@frappe.whitelist(methods=["POST"])
def remove_field_property(doctype: str, fieldname: str, property: str) -> dict:  # noqa: A002
	"""Deletes the label or hidden record of a field. Same callers as the list."""
	return customization.remove_field_property(doctype, fieldname, property)


@frappe.whitelist(methods=["GET"])
def list_workspaces() -> dict:
	"""The shared workspaces with their hidden flag and order. Same callers as the list above."""
	return workspace_layout.list_workspaces()


@frappe.whitelist(methods=["POST"])
def set_workspace_layout(workspace: str, hidden: object = None, sequence_id: object = None) -> dict:
	"""Hides or shows a standard shared workspace and sets its order. Same callers as the list."""
	return workspace_layout.set_workspace_layout(workspace, hidden, sequence_id)


@frappe.whitelist(methods=["POST"])
def reset_workspace_layout(workspace: str) -> dict:
	"""The workspace shows the values of the application again. Same callers as the list."""
	return workspace_layout.reset_workspace_layout(workspace)
