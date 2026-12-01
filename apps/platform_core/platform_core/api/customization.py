"""G-97 customization endpoints. The business rules are in the access engine.
This module calls only `platform_core.access.api`, the public module of the engine.

Contract: `contracts/platform_core-customization.openapi.yaml`.
"""

import frappe

from platform_core.access import api as access_api


@frappe.whitelist(methods=["GET"])
def list_field_properties(doctype: str) -> dict:
	"""The label and hidden records of a type. “System Manager” and “Tenant Admin” only."""
	return access_api.list_field_properties(doctype)


@frappe.whitelist(methods=["POST"])
def set_field_property(doctype: str, fieldname: str, property: str, property_value: object = None) -> dict:  # noqa: A002
	"""Adds or changes the label or the hidden flag of a field. Same callers as the list."""
	return access_api.set_field_property(doctype, fieldname, property, property_value)


@frappe.whitelist(methods=["POST"])
def remove_field_property(doctype: str, fieldname: str, property: str) -> dict:  # noqa: A002
	"""Deletes the label or hidden record of a field. Same callers as the list."""
	return access_api.remove_field_property(doctype, fieldname, property)


@frappe.whitelist(methods=["GET"])
def list_workspaces() -> dict:
	"""The shared workspaces with their hidden flag and order. Same callers as the list above."""
	return access_api.list_workspaces()


@frappe.whitelist(methods=["POST"])
def set_workspace_layout(workspace: str, hidden: object = None, sequence_id: object = None) -> dict:
	"""Hides or shows a standard shared workspace and sets its order. Same callers as the list."""
	return access_api.set_workspace_layout(workspace, hidden, sequence_id)


@frappe.whitelist(methods=["POST"])
def reset_workspace_layout(workspace: str) -> dict:
	"""The workspace shows the values of the application again. Same callers as the list."""
	return access_api.reset_workspace_layout(workspace)
