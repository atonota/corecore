# SPDX-License-Identifier: MIT
"""HTTP entry points for personal data download and parental consent verification (G-97, CC-P325).

Contract: `contracts/platform_core-identity.openapi.yaml`.
The person comes only from the session on authenticated routes. Date of birth is never accepted or stored.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.identity import login_accounts, parental_consent, personal_data
from platform_core.identity.safe_errors import safe_errors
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
	return parental_consent.default_parental_consent_service().confirm_consent(submitted_token)
