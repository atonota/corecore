# SPDX-License-Identifier: MIT
"""HTTP entry points for the KVKK personal data download request (G-97, AJA-2493) and legal hold (CC-P323).

Contract: `contracts/platform_core-identity.openapi.yaml`.
The personal data request takes the person only from the session. A body that names a user is refused with 400.
The legal hold endpoints need the `PLT Legal Hold Manager` role. Others get 403.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.identity import login_accounts, personal_data
from platform_core.identity.safe_errors import safe_errors
from platform_core.privacy import legal_hold
from platform_core.shell.http import require_session


# The service creates a request only for the session user. Unknown keys such as `user` are refused.
@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
@safe_errors
def request_personal_data() -> dict:
	"""Ask for a copy of the signed-in user's personal data. Frappe mails the link to the user."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	login_accounts.reject_parameters()
	return personal_data.request_download(user)


# --- CC-P323: legal hold and the erasure conflict rule. Rules: `platform_core.privacy.legal_hold`. ---
# The role check comes first, so a caller without the role gets 403, never 400 (AJA-2941).


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def place_legal_hold(
	scope: str | None = None,
	reason: str | None = None,
	user: str | None = None,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
) -> dict:
	"""Place a legal hold on one person, one document type or one record. Legal hold manager only."""
	require_session()
	legal_hold.require_manager()
	if not frappe.has_permission(legal_hold.LEGAL_HOLD, "create"):
		frappe.throw(_denied(), frappe.PermissionError)
	login_accounts.reject_parameters("scope", "reason", "user", "reference_doctype", "reference_name")
	doc = frappe.get_doc(
		{
			"doctype": legal_hold.LEGAL_HOLD,
			"scope": scope,
			"reason": reason,
			"user": user,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
		}
	)
	doc.insert()
	return _hold(doc)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def release_legal_hold(name: str | None = None, release_reason: str | None = None) -> dict:
	"""Release an active legal hold. Legal hold manager only. A released hold stays as a record."""
	require_session()
	legal_hold.require_manager()
	if not frappe.has_permission(legal_hold.LEGAL_HOLD, "write", doc=name):
		frappe.throw(_denied(), frappe.PermissionError)
	login_accounts.reject_parameters("name", "release_reason")
	doc = frappe.get_doc(legal_hold.LEGAL_HOLD, name)
	doc.status = legal_hold.RELEASED
	doc.release_reason = release_reason
	doc.save()
	return _hold(doc)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def erase_record(doctype: str | None = None, name: str | None = None) -> dict:
	"""Answer an erasure request for one record: hold, retain with masked personal fields, or delete."""
	require_session()
	login_accounts.reject_parameters("doctype", "name")
	if not isinstance(doctype, str) or not doctype or not isinstance(name, str) or not name:
		frappe.throw(
			_("Name the document type and the record.", context=legal_hold.TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
	if not frappe.has_permission(doctype, "delete", doc=name):
		frappe.throw(_denied(), frappe.PermissionError)
	return legal_hold.erase_record(doctype, name)


HOLD_RESULT_FIELDS = (
	*legal_hold.HOLD_FIELDS,
	"status",
	"reason",
	"started_at",
	"started_by",
	"released_at",
	"released_by",
	"release_reason",
)


def _denied() -> str:
	return _("You are not allowed to do this.", context=legal_hold.TRANSLATION_CONTEXT)


def _hold(doc) -> dict:
	return {field: doc.get(field) for field in HOLD_RESULT_FIELDS}
