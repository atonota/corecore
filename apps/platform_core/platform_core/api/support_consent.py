# SPDX-License-Identifier: MIT
"""The tenant administrator decides whether the support operator reads the access audit report (CC-P361).

Contract: `contracts/platform_core-access.openapi.yaml`. An approval names only this report, one support
operator and one site, and it ends after at most 24 hours. The rules and the role check are in
`platform_core.identity.support_access`. A caller without the role gets 403 before the input is checked.
"""

import json
import time

import frappe
from frappe import _
from frappe.utils.synchronization import filelock

from platform_core import audit_history
from platform_core.access import audit_records
from platform_core.identity import api as identity_api
from platform_core.identity import impersonation, support_access

TRANSLATION_CONTEXT = "platform_core.identity"
# To give someone access to the site's records is the right to manage “User Permission” records.
ACCESS_DOCTYPE = "User Permission"
# Two decisions at the same moment must not leave two approvals open.
LOCK_NAME = "operator_audit_report_consent"
SECONDS_PER_HOUR = 3600
MAX_HOURS = support_access.MAX_APPROVAL_SECONDS // SECONDS_PER_HOUR
INVALID_INPUT_REASONS = frozenset({"invalid_reason", "invalid_expiry"})


class InvalidSupportConsentError(frappe.ValidationError):
	http_status_code = 400


class SupportConsentNotSavedError(frappe.ValidationError):
	http_status_code = 503


def _refuse_input() -> None:
	frappe.throw(
		_("Enter a reason and a time from 1 to 24 hours.", context=TRANSLATION_CONTEXT),
		InvalidSupportConsentError,
	)


def _refuse(refusal: support_access.SupportAccessDeniedError) -> None:
	if refusal.reason in INVALID_INPUT_REASONS:
		_refuse_input()
	if refusal.reason == "not_stored":
		frappe.throw(
			_("The decision could not be saved. Try again.", context=TRANSLATION_CONTEXT),
			SupportConsentNotSavedError,
		)
	frappe.throw(
		_("The support session is not authorized.", context=TRANSLATION_CONTEXT), frappe.PermissionError
	)


def _require_tenant_administrator() -> support_access.SupportAccessService:
	"""Refuse everyone but a “Tenant Admin” of this company who signed in personally.

	A support operator can act as the administrator with a consented impersonation. That session and a
	token request must not decide on the operator's own access.
	"""
	session = impersonation.FrappeImpersonationSessionGateway(frappe)
	service = identity_api.support_access_service()
	try:
		if session.current_impersonator() or session.has_authorization_header():
			raise support_access.SupportAccessDeniedError("approver_not_authorized")
		service.require_approver()
	except support_access.SupportAccessDeniedError:
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return service


def _support_operators() -> list[str]:
	"""The support users of this site. The setting holds one name, and `support_access` also reads a list."""
	configured = frappe.conf.get("support_session_user")
	names = configured if isinstance(configured, list | tuple) else [configured]
	return [name for name in names if isinstance(name, str) and name]


def _hours(raw_hours: object) -> int:
	"""A whole number of hours. An HTTP form sends it as text."""
	if isinstance(raw_hours, str) and raw_hours.isascii() and raw_hours.isdigit() and len(raw_hours) <= 2:
		raw_hours = int(raw_hours)
	if type(raw_hours) is not int or not 1 <= raw_hours <= MAX_HOURS:
		_refuse_input()
	return raw_hours


def _active_approvals(service: support_access.SupportAccessService) -> list[support_access.SupportApproval]:
	return [
		approval
		for operator in _support_operators()
		for approval in service.active_approvals(
			operator=operator, target=audit_records.OPERATOR_REPORT_SCOPE
		)
	]


def _record_decision(
	approval: support_access.SupportApproval, subject: str, *, status: str = "Success"
) -> None:
	"""Keep the decision in the append-only audit history. The approval itself leaves the cache in a day.

	The cache is not rolled back when the request fails later, so the row is committed at once.
	"""
	details = {"operator": approval.operator, "reason": approval.reason, "expires_at": approval.expires_at}
	audit_history.append_audit_event(
		audit_history.AuditEvent(
			subject=subject,
			reference_doctype=audit_records.OPERATOR_REPORT_SCOPE[0],
			reference_name=approval.approval_id,
			status=status,
			content=json.dumps(details, ensure_ascii=False, sort_keys=True),
		)
	)
	frappe.db.commit()


def _revoke_all(service: support_access.SupportAccessService) -> list[dict]:
	revoked = []
	for approval in _active_approvals(service):
		closed = service.require_stored(service.revoke_request(approval.approval_id))
		_record_decision(closed, "Support access report approval revoked")
		revoked.append(closed.to_dict())
	return revoked


def _give(service: support_access.SupportAccessService, pending: support_access.SupportApproval) -> dict:
	"""Approve `pending`. When the store does not confirm it, try to close it again and record the failure."""
	try:
		return service.require_stored(service.approve_request(pending.approval_id)).to_dict()
	except support_access.SupportAccessDeniedError:
		try:
			service.revoke_request(pending.approval_id)
		except support_access.SupportAccessDeniedError:
			# Nothing to close: the approval never became active.
			pass
		_record_decision(pending, "Support access report approval not confirmed", status="Failed")
		raise


# `_require_tenant_administrator` also needs an active membership of this company.
@frappe.whitelist(methods=["POST"])
def allow_operator_audit_report(reason: object = None, hours: object = 1) -> dict:
	"""Let the support operator read the masked access audit report for `hours`. Replaces earlier approvals."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "write"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	service = _require_tenant_administrator()
	expires_at = time.time() + _hours(hours) * SECONDS_PER_HOUR
	operators = _support_operators()
	try:
		if len(operators) != 1:
			raise support_access.SupportAccessDeniedError("invalid_operator")
		with filelock(LOCK_NAME):
			pending = service.submit_request(
				operator=operators[0],
				reason=reason,
				scope=[audit_records.OPERATOR_REPORT_SCOPE],
				expires_at=expires_at,
			)
			_revoke_all(service)
			# The record comes first: no approval may work without its audit row.
			_record_decision(pending, "Support access report approval given")
			return _give(service, pending)
	except support_access.SupportAccessDeniedError as refusal:
		_refuse(refusal)


@frappe.whitelist(methods=["GET"])
def list_operator_audit_report_approvals() -> list[dict]:
	"""The active approvals of this site for the access audit report."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "read"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return [approval.to_dict() for approval in _active_approvals(_require_tenant_administrator())]


@frappe.whitelist(methods=["POST"])
def revoke_operator_audit_report() -> list[dict]:
	"""Take every active approval for the access audit report back. The next read is refused."""
	if not frappe.has_permission(ACCESS_DOCTYPE, "write"):
		frappe.throw(
			_("Only a company administrator can decide on support access.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	service = _require_tenant_administrator()
	try:
		with filelock(LOCK_NAME):
			return _revoke_all(service)
	except support_access.SupportAccessDeniedError as refusal:
		_refuse(refusal)
