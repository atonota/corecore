# SPDX-License-Identifier: MIT
"""HTTP entry points for the signed-in user's own profile and notification settings (CC-P245, G-99).

Contract: `contracts/platform_core-identity.openapi.yaml`. The rules are in
`platform_core.identity.self_profile`.

The person comes only from the session. A body `user` that names another person gets 403.
The check order is: session, person, then fields. So another person's profile is 403, never 400.
Passwords and sessions stay in Keycloak. Every reply carries the Keycloak account page address.

Parameters are typed `object` (G-8): `self_profile` validates each value and answers 400 `InvalidInput`.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.identity import self_profile
from platform_core.identity.safe_errors import safe_errors
from platform_core.shell.http import require_session

READ_LIMIT = 120
WRITE_LIMIT = 30
WINDOW = 60


def _session_user(allowed: tuple[str, ...]) -> tuple[str, self_profile.SelfProfile]:
	user = require_session()
	profile = self_profile.frappe_profile()
	profile.require_self(user, frappe.form_dict)
	profile.reject_unknown(frappe.form_dict, allowed)
	return user, profile


# The person is the session user. `require_self` refuses any other `user` with 403.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["GET"])
@safe_errors
def get_my_profile(user: object = None) -> dict:
	"""Returns the signed-in user's name, profile image, language, time zone and Keycloak account page."""
	session_user, profile = _session_user(())
	return profile.read_profile(session_user)


# The person is the session user. `require_self` refuses any other `user` with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
@safe_errors
def update_my_profile(
	user: object = None,
	first_name: object = None,
	last_name: object = None,
	user_image: object = None,
	language: object = None,
	time_zone: object = None,
) -> dict:
	"""Changes only the signed-in user's name, profile image, language and time zone.

	An `email` field is refused with 400 `EmailChangeNotAllowed`. The e-mail changes in Keycloak.
	"""
	session_user, profile = _session_user(self_profile.PROFILE_FIELDS)
	return profile.update_profile(
		session_user,
		{
			field: frappe.form_dict[field]
			for field in self_profile.PROFILE_FIELDS
			if field in frappe.form_dict
		},
	)


# The person is the session user. `require_self` refuses any other `user` with 403.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["GET"])
@safe_errors
def get_my_notification_settings(user: object = None) -> dict:
	"""Returns the signed-in user's notification switches and the Keycloak account page."""
	session_user, profile = _session_user(())
	return profile.read_notifications(session_user)


# The person is the session user. `require_self` refuses any other `user` with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
@safe_errors
def update_my_notification_settings(
	user: object = None,
	enabled: object = None,
	enable_email_notifications: object = None,
	enable_email_mention: object = None,
	enable_email_assignment: object = None,
	enable_email_threads_on_assigned_document: object = None,
	enable_email_event_reminders: object = None,
	enable_email_share: object = None,
) -> dict:
	"""Changes only the signed-in user's notification switches. Each value is true or false."""
	session_user, profile = _session_user(self_profile.NOTIFICATION_FIELDS)
	return profile.update_notifications(
		session_user,
		{
			field: frappe.form_dict[field]
			for field in self_profile.NOTIFICATION_FIELDS
			if field in frappe.form_dict
		},
	)
