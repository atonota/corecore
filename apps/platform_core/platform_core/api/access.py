"""Access rule endpoints. The business rule is in the `platform_core.access` module.

Contract: `contracts/platform_core-access.openapi.yaml`.
"""

import json

import frappe
from frappe import _
from frappe.permissions import is_system_user
from frappe.rate_limiter import rate_limit
from frappe.utils.synchronization import filelock

from platform_core.access import (
	ai_action_log,
	audit_delivery,
	audit_records,
	explain,
	field_level,
	files,
	permission_log,
	record_links,
	service_keys,
	tenant_admin,
)
from platform_core.identity import step_up
from platform_core.identity.api import support_approval_id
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


AUDIT_FILTERS = frozenset({"record_type", "user", "from_date", "to_date", "reference_doctype"})
AUDIT_CONTEXT = "platform_core.access"


class FrappeAuditCaller:
	"""The signed-in caller of this site, as the audit service sees it."""

	def user(self) -> str:
		return frappe.session.user

	def roles(self) -> set[str]:
		return set(frappe.get_roles())


class FrappeAuditStore:
	"""Reads audit rows of this site, the newest first. It changes no record."""

	def fetch(self, source, filters: list, start: int, limit: int) -> list:
		# The caller's right was checked by `AuditRecordService.check_permission` (exception to G-3).
		return frappe.get_all(
			source.record_type,
			filters=filters,
			fields=list(source.fields),
			order_by="creation desc, name desc",
			limit_start=start,
			limit_page_length=limit,
		)


def _audit_service() -> "audit_records.AuditRecordService":
	return audit_records.AuditRecordService(store=FrappeAuditStore(), caller=FrappeAuditCaller())


def _audit_call(action, known: frozenset):
	"""Check the caller first, then the query fields, then run `action`. Map service errors to HTTP."""
	service = _audit_service()
	try:
		service.check_permission()
		unknown = sorted(set(frappe.form_dict) - known - {"cmd"})
		if unknown:
			frappe.throw(
				_("Unknown field: {0}", context=AUDIT_CONTEXT).format(", ".join(unknown)),
				permission_log.InvalidInput,
			)
		return action(service)
	except audit_records.AuditAccessDeniedError:
		frappe.throw(_("No permission to read audit records.", context=AUDIT_CONTEXT), frappe.PermissionError)
	except audit_records.InvalidAuditQueryError as error:
		frappe.throw(
			_("The audit record filters are invalid: {0}", context=AUDIT_CONTEXT).format(str(error)),
			permission_log.InvalidInput,
		)


# `AuditRecordService.check_permission` refuses everyone but the company administrator first.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
def list_audit_records(
	record_type: object = None,
	user: object = None,
	from_date: object = None,
	to_date: object = None,
	reference_doctype: object = None,
	start: object = 0,
	page_length: object = None,
) -> dict:
	"""A page of “Activity Log”, “Access Log” or “Version” rows, the newest first (CC-P228, G-101).

	Only the company administrator calls it: “System Manager” and “Tenant Admin”. Others get 403.
	"""

	def run(service):
		query = audit_records.AuditQuery.parse(record_type, user, from_date, to_date, reference_doctype)
		return service.list_page(query, start, page_length)

	return _audit_call(run, AUDIT_FILTERS | {"start", "page_length"})


# `AuditRecordService.check_permission` refuses everyone but the company administrator first.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def export_audit_records(
	record_type: object = None,
	user: object = None,
	from_date: object = None,
	to_date: object = None,
	reference_doctype: object = None,
	file_format: object = "csv",
) -> None:
	"""The rows that match the filters as one CSV file (CC-P228, G-101). Same callers as the list."""

	def run(service):
		query = audit_records.AuditQuery.parse(record_type, user, from_date, to_date, reference_doctype)
		return service.export_csv(query, file_format)

	document = _audit_call(run, AUDIT_FILTERS | {"file_format"})
	frappe.local.response["filename"] = document.filename
	frappe.local.response["filecontent"] = document.content
	frappe.local.response["type"] = "download"
	frappe.local.response["content_type"] = document.content_type
	frappe.local.response["display_content_as"] = "attachment"
	frappe.local.response_headers.update({"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


OPERATOR_AUDIT_FILTERS = frozenset({"record_type", "from_date", "to_date", "reference_doctype"})


class SupportReportApproval:
	"""The support approval of the signed-in operator for the access audit report (CC-P361)."""

	def require_report_approval(self) -> str:
		doctype, record_name = audit_records.OPERATOR_REPORT_SCOPE
		approval_id = support_approval_id(doctype=doctype, record_name=record_name)
		if not approval_id:
			raise audit_records.AuditAccessDeniedError("no active support approval for the report")
		return approval_id


class AccessLogReadLog:
	"""Writes each operator read of the report as one “Access Log” row of this site."""

	def record_read(self, *, record_type: str, approval_id: str, filters: dict) -> None:
		log = frappe.get_doc(
			{
				"doctype": "Access Log",
				"user": frappe.session.user,
				"export_from": record_type,
				"reference_document": approval_id,
				"report_name": audit_records.OPERATOR_REPORT_NAME,
				"method": "platform_core.api.access.list_operator_audit_records",
				"filters": json.dumps(filters, sort_keys=True),
			}
		)
		# Insert-only audit row, written the way Frappe's own `make_access_log` writes it
		# (`frappe/core/doctype/access_log/access_log.py`). The operator has no right on Access Log.
		log.db_insert()
		# Frappe commits a GET request only when this flag is set (`frappe/app.py`, `sync_database`).
		frappe.local.flags.commit = True


def _encryption_key() -> str:
	"""The site's own encryption key. Frappe makes it once for each site."""
	from frappe.utils.password import get_encryption_key

	return get_encryption_key()


def _site_secret() -> bytes:
	"""The key that makes the report's pseudonyms on this site."""
	secret = _encryption_key()
	return secret.encode("utf-8") if isinstance(secret, str) else b""


# `OperatorAuditReportService` refuses an operator without an active support approval first.
@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_operator_audit_records(
	record_type: object = None,
	from_date: object = None,
	to_date: object = None,
	reference_doctype: object = None,
	start: object = 0,
	page_length: object = None,
) -> dict:
	"""A page of the access audit report for the support operator (CC-P361, KVKK).

	Only a support operator with an active approval of this site for the report gets rows.
	User names are pseudonyms and IP addresses are left out. Every read is written to “Access Log”.
	"""
	try:
		service = audit_records.OperatorAuditReportService(
			store=FrappeAuditStore(),
			approval=SupportReportApproval(),
			read_log=AccessLogReadLog(),
			secret=_site_secret(),
		)
		service.check_permission()
		unknown = sorted(set(frappe.form_dict) - OPERATOR_AUDIT_FILTERS - {"start", "page_length", "cmd"})
		if unknown:
			frappe.throw(
				_("Unknown field: {0}", context=AUDIT_CONTEXT).format(", ".join(unknown)),
				permission_log.InvalidInput,
			)
		query = audit_records.AuditQuery.parse(record_type, None, from_date, to_date, reference_doctype)
		return service.list_page(query, start, page_length)
	except audit_records.AuditAccessDeniedError:
		frappe.throw(
			_("No permission to read the access audit report.", context=AUDIT_CONTEXT), frappe.PermissionError
		)
	except audit_records.InvalidAuditQueryError as error:
		frappe.throw(
			_("The audit record filters are invalid: {0}", context=AUDIT_CONTEXT).format(str(error)),
			permission_log.InvalidInput,
		)
