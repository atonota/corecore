# SPDX-License-Identifier: MIT
"""CW-P42: link a customer's own write request to the support session it belongs to.

An operator proposes a change during a support session and the customer approves it in their own
session. The panel sends the header ``X-Support-Session`` with the approval. Its value is the name
of the approved support request, the ``name`` field of the customer's support list on Press.

The value is only a claim. ``check_request`` accepts it when both checks pass:

1. This site has an open ``PLT Support Session`` record of that consent.
2. Press confirms the consent again with the session key that only the server holds. Press binds
   that key to one site and checks the expiry, the revocation and the owner team of the site.

Only a signed-in customer session may send the header. A request with a token is refused.
Any other value ends the request with 403, so an unverified id never reaches the audit history.
After the check, every document that the request inserts, changes, renames or deletes gets one
append-only ``Activity Log`` row that names the support session. The rows are in the same
transaction as the change. The header gives no permission. A read request ignores it.
A background job that the request starts keeps the link (`support_jobs`).
"""

import json
from dataclasses import dataclass
from typing import Any

import frappe

from platform_core import audit_history
from platform_core.identity import impersonation, support_session

HEADER = "X-Support-Session"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_NAME_LENGTH = 140
# One consent can open a new session after an old one. Only the newest open ones are tried.
MAX_SESSIONS = 5
# The authentication hooks set these on `frappe.local` when a token, not a cookie, names the user.
TOKEN_MARKERS = ("yz_agent", "mcp_oauth", "identity_service_claims", "mobile_identity")
AUDIT_SUBJECT = "Customer write linked to a support session"


@dataclass(frozen=True, slots=True)
class SupportLink:
	"""A verified support session of the current request."""

	record_name: str
	consent: str
	operator_issuer: str
	operator_subject: str


def check_request() -> None:
	"""Verify the header of a write request. A request without the header is untouched."""
	frappe.local.plt_support_link = None
	claimed = frappe.get_request_header(HEADER)
	if claimed is None:
		return
	request = getattr(frappe.local, "request", None)
	if request is None or request.method in SAFE_METHODS:
		return
	if (
		not isinstance(claimed, str)
		or not claimed.strip()
		or len(claimed) > MAX_NAME_LENGTH
		or not claimed.isprintable()
		or not _is_customer_session()
	):
		support_session.deny()
	frappe.local.plt_support_link = _verified_link(claimed.strip())


def stored_link(record_name: str) -> SupportLink:
	"""Return the link of a support session that a request verified before (`support_jobs`).

	This does not check whether the session is still open. The link is a fact of the past, it gives no
	permission, and the audit row of the write must name the operator also after the session ended.
	"""
	record = frappe.db.get_value(
		support_session.SUPPORT_SESSION_DOCTYPE,
		record_name,
		["name", "consent", "operator_issuer", "operator_subject"],
		as_dict=True,
	)
	if not record:
		support_session.deny()
	return SupportLink(
		record_name=record["name"],
		consent=record["consent"],
		operator_issuer=record["operator_issuer"],
		operator_subject=record["operator_subject"],
	)


def _is_customer_session() -> bool:
	user = frappe.session.user
	if not user or user == "Guest" or user == frappe.conf.get("support_session_user"):
		return False
	gateway = impersonation.FrappeImpersonationSessionGateway()
	if gateway.has_authorization_header() or any(
		getattr(frappe.local, marker, None) for marker in TOKEN_MARKERS
	):
		return False
	return gateway.current_impersonator() is None


def _verified_link(consent: str) -> SupportLink:
	records = frappe.get_all(
		support_session.SUPPORT_SESSION_DOCTYPE,
		filters={
			"consent": consent,
			"ended_at": ["is", "not set"],
			"expires_at": [">", frappe.utils.now_datetime()],
		},
		fields=["name", "consent", "operator_issuer", "operator_subject"],
		order_by="started_at desc",
		limit=MAX_SESSIONS,
	)
	for record in records:
		# The database can compare without letter case. The claimed name must match exactly.
		if record["consent"] != consent:
			continue
		session_key = support_session.open_session_key(record["name"])
		if session_key is None:
			continue
		_confirm_with_press(session_key, consent)
		return SupportLink(
			record_name=record["name"],
			consent=consent,
			operator_issuer=record["operator_issuer"],
			operator_subject=record["operator_subject"],
		)
	support_session.deny()


def _confirm_with_press(session_key: str, consent: str) -> None:
	try:
		reply = support_session._call_press(
			support_session.CHECK_METHOD, {"session_key": session_key, "site": frappe.local.site}
		)
	except support_session._ConsentRevokedError:
		support_session.deny()
	if support_session._consent(reply) != consent:
		support_session.deny()
	support_session._seconds(reply)


def _record(document: Any, action: str, previous_name: object = None) -> None:
	link = getattr(frappe.local, "plt_support_link", None)
	if link is None:
		return
	doctype = getattr(document, "doctype", None)
	if not isinstance(doctype, str) or not doctype or doctype in impersonation.INTERNAL_AUDIT_DOCTYPES:
		return
	name = str(getattr(document, "name", None) or "")
	rename_detail = {} if previous_name is None else {"previous_name": str(previous_name)}
	audit_history.append_audit_event(
		audit_history.AuditEvent(
			subject=AUDIT_SUBJECT,
			reference_doctype=doctype,
			reference_name=name,
			content=json.dumps(
				{
					"event": "support_linked_write",
					"action": action,
					**rename_detail,
					"support_session": link.record_name,
					"consent": link.consent,
					"operator_issuer": link.operator_issuer,
					"operator_subject": link.operator_subject,
					"reference_doctype": doctype,
					"reference_name": name,
				},
				ensure_ascii=True,
				sort_keys=True,
			),
		)
	)


def audit_write(document: Any, method: str | None = None) -> None:
	"""`doc_events['*']['on_change']`: insert, update, submit and cancel."""
	_record(document, impersonation._resolve_change_action(document))


def audit_rename(
	document: Any, method: str | None = None, old_name: object = None, *_more_args: object
) -> None:
	"""`doc_events['*']['after_rename']`."""
	_record(document, "rename", previous_name=old_name)


def audit_delete(document: Any, method: str | None = None) -> None:
	"""`doc_events['*']['on_trash']`."""
	_record(document, "delete")
