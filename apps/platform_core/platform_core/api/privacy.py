# SPDX-License-Identifier: MIT
"""HTTP entry points for the personal data download (G-97, AJA-2493), legal hold (CC-P323) and parental consent (CC-P325).

Contract: `contracts/platform_core-identity.openapi.yaml`.
The personal data request takes the person only from the session. A body that names a user is refused with 400.
The legal hold endpoints need the `PLT Legal Hold Manager` role. Others get 403.
Date of birth is never accepted or stored.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.identity import login_accounts, parental_consent, personal_data
from platform_core.identity.safe_errors import safe_errors
from platform_core.privacy import legal_hold
from platform_core.shell.http import no_store, require_session

_AGE_SUBMIT_ALLOWED = frozenset({"cmd", "age", "country", "guardian_email"})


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


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
@safe_errors
def submit_age_consent(
	age: object = None,
	country: object = None,
	guardian_email: object = None,
) -> dict:
	"""Evaluate the session user's age against the country rule, store only age_class and mail the guardian link."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	form_parameters = dict(frappe.form_dict or {})
	extra_fields = {
		param_name: param_value
		for param_name, param_value in form_parameters.items()
		if param_name not in _AGE_SUBMIT_ALLOWED
	}
	return parental_consent.default_parental_consent_service().evaluate_and_record(
		user=user,
		age=age,
		country=country,
		guardian_email=guardian_email,
		extra_fields=extra_fields,
	)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
@safe_errors
def get_parental_consent_status() -> dict:
	"""Read the signed-in user's stored age class and parental consent status."""
	user = require_session()
	frappe.get_doc("User", user).check_permission("read")
	login_accounts.reject_parameters()
	return parental_consent.default_parental_consent_service().status_for(user)


# The guardian opens the mailed link without a session; the single-use token authorizes creating
# the separate PLT Parental Consent record inside `confirm_consent`.
@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=20, seconds=3600, methods=["GET", "POST"])
@safe_errors
def confirm_parental_consent(token: object = None) -> dict:
	"""Verify the single-use guardian confirmation token, record parental consent and open personal data features."""
	no_store()
	frappe.local.response_headers.update(
		{
			"Referrer-Policy": "no-referrer",
			"X-Robots-Tag": "noindex, nofollow",
		}
	)
	login_accounts.reject_parameters("token")
	submitted_token = frappe.form_dict.get("token") if token is None else token
	confirmation = parental_consent.default_parental_consent_service().confirm_consent(submitted_token)
	# The mailed link is a GET. Frappe rolls a GET back at the end of the request unless this flag is set.
	frappe.local.flags.commit = True
	return confirmation
