# SPDX-License-Identifier: AGPL-3.0
"""Checks shared by the customer endpoints that change a team."""

import secrets

import frappe
from frappe import _

from press_tr.press_identity.deletion import human_identity


def signed_in_customer(allowed_fields: set[str]):
	"""Return the identity link of a signed-in person. The request may carry only `allowed_fields`."""
	link = human_identity()
	csrf_token = frappe.get_request_header("X-Frappe-CSRF-Token", "")
	saved_token = frappe.session.data.get("csrf_token")
	if not csrf_token or not saved_token or not secrets.compare_digest(csrf_token, saved_token):
		_deny()
	if set(frappe.form_dict) - {"cmd", *allowed_fields}:
		_deny()
	return link


def team_admin(allowed_fields: set[str]):
	"""Return the team of a signed-in owner or admin. The request may carry only `allowed_fields`."""
	signed_in_customer(allowed_fields)

	from press.utils import is_admin_user, is_team_owner

	team = frappe.local.team()
	if not (is_team_owner(team.name) or is_admin_user(team.name)):
		frappe.throw(
			_("Only the team owner or an admin can do this.", context="press_tr"), frappe.PermissionError
		)
	return team


def limit_user_requests(command: str, limit: int, seconds: int) -> None:
	"""Count one request of the signed-in user. More than `limit` requests in `seconds` end with 429.

	Frappe's `rate_limit` decorator counts by IP address or by a request field that the caller
	chooses. This count follows the session user, so another address does not reset it.

	INCRBY and EXPIRE run in one MULTI/EXEC step, so two requests at the same moment both count.
	EXPIRE NX sets the lifetime only on a key that has none, so a new request does not extend the
	window and no key stays without a lifetime. EXPIRE NX needs Redis 7.0 or later.
	"""
	cache_key = frappe.cache.make_key(f"rl:{command}:{frappe.session.user}:{seconds}")
	with frappe.cache.pipeline() as pipe:
		pipe.incrby(cache_key, 1)
		pipe.expire(cache_key, seconds, nx=True)
		count, _lifetime_set = pipe.execute()
	if count > limit:
		frappe.throw(
			_("Too many requests. Try again later.", context="press_tr"), frappe.RateLimitExceededError
		)


def _deny():
	frappe.throw(_("This Press request is not allowed.", context="press_tr"), frappe.PermissionError)
