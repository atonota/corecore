"""Access rule endpoints. The business rule is in the `platform_core.access` module.

Contract: `contracts/platform_core-access.openapi.yaml`.
"""

import frappe
from frappe import _
from frappe.permissions import is_system_user
from frappe.rate_limiter import rate_limit
from frappe.utils.synchronization import filelock

from platform_core.access import (
	ai_action_log,
	audit_delivery,
	explain,
	field_level,
	files,
	permission_log,
	record_links,
	service_keys,
	tenant_admin,
)
from platform_core.identity import step_up
from platform_core.net import safe_fetch


@frappe.whitelist(methods=["GET"])
def explain_permission(doctype: str, name: str, ptype: str = "read", user: str | None = None) -> dict:
	"""Explains the reason for the permission on a record. Changes no record.

	A Website User calls it only with the “Tenant Admin” role (G-62). Other portal users do not.
	"""
	if not is_system_user() and tenant_admin.ROLE not in frappe.get_roles():
		frappe.throw(_("No permission to explain permissions."), frappe.PermissionError)
	if not doctype or not frappe.db.exists("DocType", doctype) or not frappe.has_permission(doctype, "read"):
		frappe.throw(_("No permission to read this document type."), frappe.PermissionError)
	return explain.explain(doctype, name, ptype, user)


@frappe.whitelist(methods=["GET"])
def get_access_summary(doctype: str) -> dict:
	"""Returns the rule scopes of the session user in a document type."""
	if not doctype or not frappe.db.exists("DocType", doctype) or not frappe.has_permission(doctype, "read"):
		frappe.throw(_("No permission to read this document type."), frappe.PermissionError)
	return explain.summary(doctype)


@frappe.whitelist(methods=["POST"])
def set_field_level(doctype: str, fieldname: str, permlevel: int) -> dict:
	"""Changes the permission level of a field. “System Manager” only."""
	step_up.require("platform_core.api.access.set_field_level")
	if not frappe.has_permission("Property Setter", "create"):
		frappe.throw(_("No permission to change field levels."), frappe.PermissionError)
	return field_level.set_field_level(doctype, fieldname, permlevel)


@frappe.whitelist(methods=["POST"])
def set_level_access(doctype: str, role: str, permlevel: int, read: bool, write: bool) -> dict:
	"""Gives a role read and write permission at a permission level. “System Manager” only."""
	step_up.require("platform_core.api.access.set_level_access")
	if not frappe.has_permission("Custom DocPerm", "write"):
		frappe.throw(_("No permission to change role permissions."), frappe.PermissionError)
	return field_level.set_level_access(doctype, role, permlevel, read, write)


@frappe.whitelist(methods=["GET"])
def list_role_permissions(doctype: str) -> dict:
	"""The role permission rows of a type (G-62). “System Manager” and “Tenant Admin” only."""
	return tenant_admin.list_role_permissions(doctype)


@frappe.whitelist(methods=["POST"])
def set_role_permission(
	doctype: str, role: str, permissions: dict, permlevel: int = 0, if_owner: int = 0
) -> dict:
	"""Creates or changes the permission row of a role on a type (G-62).

	“System Manager” and “Tenant Admin” only. A “Tenant Admin” cannot touch the two protected roles.
	"""
	if isinstance(permissions, str):
		permissions = frappe.parse_json(permissions)
	return tenant_admin.set_role_permission(doctype, role, permissions, permlevel, if_owner)


@frappe.whitelist(methods=["POST"])
def remove_role_permission(doctype: str, role: str, permlevel: int = 0, if_owner: int = 0) -> dict:
	"""Deletes the permission row of a role on a type (G-62). Same callers as `set_role_permission`."""
	return tenant_admin.remove_role_permission(doctype, role, permlevel, if_owner)


@frappe.whitelist(methods=["POST"])
def deliver_audit_events() -> dict:
	"""Send a bounded batch to the HTTPS receiver configured by the site operator."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("Permission Log", "read"):
		frappe.throw(_("No permission to read this document type."), frappe.PermissionError)
	with filelock("audit_delivery"):
		return audit_delivery.AuditDelivery(frappe, safe_fetch).deliver()


@frappe.whitelist(methods=["GET"])
def list_permission_logs(
	for_doctype: object = None, for_document: object = None, start: object = 0, page_length: object = None
) -> dict:
	"""A page of Permission Log rows, the newest first (G-62, G-98).

	“System Manager” and “Tenant Admin” only. Unknown query fields are refused.
	"""
	unknown = sorted(set(frappe.form_dict) - {"for_doctype", "for_document", "start", "page_length", "cmd"})
	if unknown:
		frappe.throw(
			_("Unknown field: {0}", context="platform_core.access").format(", ".join(unknown)),
			permission_log.InvalidInput,
		)
	return permission_log.list_permission_logs(for_doctype, for_document, start, page_length)


# The access service checks the session user against the target record.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def create_record_link(doctype: str, name: str) -> dict:
	return record_links.create(doctype, name)


# The access service checks the session user against the target record.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def open_record_link(token: str) -> dict:
	return record_links.open_link(token)


# The access service checks the session user against the target record.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def revoke_record_link(link_id: str) -> dict:
	return record_links.revoke(link_id)


# The access service checks the session user against the record of the file (CC-189).
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
def create_file_download_link(file: str) -> dict:
	"""Make a download address for a private file. The address works for one minute."""
	return files.issue_download_link(file)


# The address is checked on every read: signature, end time, member, record and permission.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def download_file(token: str):
	"""Send the file of a temporary download address. The response is the file itself."""
	return files.open_download_link(token)


# The service stores a private request. It returns no record data and grants no permission.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=10, seconds=60, user_based=True, ip_based=False, methods=["POST"])
def request_record_access(token: str | None = None, doctype: str = "", name: str = "") -> dict:
	return record_links.request_access(token, doctype, name)


@frappe.whitelist(methods=["GET"])
def list_ai_action_logs(
	target_doctype: object = None,
	target_name: object = None,
	decision: object = None,
	start: object = 0,
	page_length: object = None,
) -> dict:
	"""A page of AI Action Log rows, the newest first (G-64).

	“System Manager” and “Tenant Admin” only. Unknown query fields are refused.
	"""
	tenant_admin.require_manager()
	frappe.get_doc("User", frappe.session.user).check_permission("read")
	known = {"target_doctype", "target_name", "decision", "start", "page_length", "cmd"}
	unknown = sorted(set(frappe.form_dict) - known)
	if unknown:
		frappe.throw(
			_("Unknown field: {0}", context="platform_core.access").format(", ".join(unknown)),
			permission_log.InvalidInput,
		)
	return ai_action_log.list_ai_action_logs(target_doctype, target_name, decision, start, page_length)


@frappe.whitelist(methods=["POST"])
def verify_audit_chain(events: object = None) -> dict:
	"""Verify the SHA-256 hash chain of exported audit history records by hand (CC-P227)."""
	frappe.only_for("System Manager")
	if not frappe.has_permission("Permission Log", "read"):
		frappe.throw(_("No permission to read this document type."), frappe.PermissionError)
	unknown = sorted(set(frappe.form_dict) - {"events", "cmd"})
	if unknown:
		frappe.throw(
			_("Unknown field: {0}", context="platform_core.access").format(", ".join(unknown)),
			permission_log.InvalidInput,
		)
	parsed_events = events
	if isinstance(events, str):
		try:
			parsed_events = frappe.parse_json(events)
		except ValueError:
			frappe.throw(
				_("events must be a list of audit event objects.", context="platform_core.access"),
				permission_log.InvalidInput,
			)
	with filelock("audit_delivery"):
		return audit_delivery.AuditDelivery(frappe).verify(parsed_events)


@frappe.whitelist(methods=["POST"])
def create_api_key(service_user: str, operations: list[str]) -> dict:
	"""Issue a secret once for a service user of the current site."""
	return service_keys.site_keys().create(service_user, operations)


@frappe.whitelist(methods=["GET"])
def list_api_keys(start: int = 0) -> list[dict]:
	"""List the site's service keys without credentials."""
	return service_keys.site_keys().list_keys(start)


@frappe.whitelist(methods=["POST"])
def revoke_api_key(key_id: str) -> dict:
	"""Revoke a service key on the current site."""
	return service_keys.site_keys().revoke(key_id)
