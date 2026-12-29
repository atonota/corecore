# SPDX-License-Identifier: MIT
"""The tenant administrator decides whether the support operator reads the access audit report (CC-P361).

Contract: `contracts/platform_core-access.openapi.yaml`. An approval names only this report, one support
operator and one site, and it ends after at most 24 hours. The rules and the role check are in
`platform_core.identity.support_access`. A caller without the role gets 403 before the input is checked.
"""

import time

import frappe
from frappe import _

from platform_core.access import audit_records
from platform_core.identity import api as identity_api
from platform_core.identity import support_access

TRANSLATION_CONTEXT = "platform_core.identity"
# To give someone access to the site's records is the right to manage “User Permission” records.
ACCESS_DOCTYPE = "User Permission"
SECONDS_PER_HOUR = 3600
MAX_HOURS = support_access.MAX_APPROVAL_SECONDS // SECONDS_PER_HOUR
INVALID_INPUT_REASONS = frozenset({"invalid_reason", "invalid_expiry"})


class InvalidSupportConsentError(frappe.ValidationError):
	http_status_code = 400


def _refuse_input() -> None:
	frappe.throw(
		_("Enter a reason and a time from 1 to 24 hours.", context=TRANSLATION_CONTEXT),
		InvalidSupportConsentError,
	)


def _refuse_caller() -> None:
	frappe.throw(
		_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
		frappe.PermissionError,
	)


def _require_tenant_administrator() -> support_access.SupportAccessService:
	service = identity_api.support_access_service()
	try:
		service.require_approver()
	except support_access.SupportAccessDeniedError:
		_refuse_caller()
	return service


def _support_operator() -> str:
	operator = frappe.conf.get("support_session_user")
	return operator if isinstance(operator, str) else ""


def _hours(raw_hours: object) -> int:
	"""A whole number of hours. An HTTP form sends it as text."""
	if isinstance(raw_hours, str) and raw_hours.isascii() and raw_hours.isdigit() and len(raw_hours) <= 2:
		raw_hours = int(raw_hours)
	if type(raw_hours) is not int or not 1 <= raw_hours <= MAX_HOURS:
		_refuse_input()
	return raw_hours


# `require_approver` refuses everyone but a “Tenant Admin” with an active membership of this company.
@frappe.whitelist(methods=["POST"])
def allow_operator_audit_report(reason: object = None, hours: object = 1) -> dict:
	"""Let the support operator of this site read the masked access audit report for `hours`."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "write"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	service = _require_tenant_administrator()
	expires_at = time.time() + _hours(hours) * SECONDS_PER_HOUR
	try:
		pending = service.submit_request(
			operator=_support_operator(),
			reason=reason,
			scope=[audit_records.OPERATOR_REPORT_SCOPE],
			expires_at=expires_at,
		)
		return service.approve_request(pending.approval_id).to_dict()
	except support_access.SupportAccessDeniedError as refusal:
		if refusal.reason in INVALID_INPUT_REASONS:
			_refuse_input()
		_refuse_unavailable()


def _refuse_unavailable() -> None:
	frappe.throw(
		_("The support session is not authorized.", context=TRANSLATION_CONTEXT), frappe.PermissionError
	)


@frappe.whitelist(methods=["GET"])
def list_operator_audit_report_approvals() -> list[dict]:
	"""The active approvals of this site for the access audit report."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "read"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	service = _require_tenant_administrator()
	return [
		approval.to_dict()
		for approval in service.active_approvals(
			operator=_support_operator(), target=audit_records.OPERATOR_REPORT_SCOPE
		)
	]


@frappe.whitelist(methods=["POST"])
def revoke_operator_audit_report(approval_id: object = None) -> dict:
	"""Take an active approval for the access audit report back. The next read is refused."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "write"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	service = _require_tenant_administrator()
	active = service.active_approvals(operator=_support_operator(), target=audit_records.OPERATOR_REPORT_SCOPE)
	try:
		if approval_id not in [approval.approval_id for approval in active]:
			raise support_access.SupportAccessDeniedError("no_approval")
		return service.revoke_request(approval_id).to_dict()
	except support_access.SupportAccessDeniedError:
		_refuse_unavailable()
