# SPDX-License-Identifier: MIT
"""HTTP entry points for the signed-in member's browser web push subscriptions (CC-P362).

Contract: `contracts/platform_core-notifications.openapi.yaml`.
Domain service and provider boundary: `platform_core.web_push`.

The member always comes from the session. A request naming another `user` or an endpoint owned by
another member receives 403 `PermissionError`. Session and ownership checks run before field
validation so probing another member never reveals field errors.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe
from frappe.rate_limiter import rate_limit

from platform_core import web_push

READ_LIMIT = 120
WRITE_LIMIT = 30
WINDOW = 60
TRANSPORT_FIELDS = frozenset({"cmd"})
SAVE_ALLOWED_FIELDS = frozenset(
	{"endpoint", "keys", "p256dh", "auth", "expiration_time", "expirationTime", "subscription"}
)
DELETE_ALLOWED_FIELDS = frozenset({"endpoint"})


def _request_fields() -> Mapping[str, object]:
	raw_form = getattr(frappe, "form_dict", None)
	return raw_form if isinstance(raw_form, Mapping) else {}


def _require_self_session(explicit_user: object, allowed_fields: frozenset[str]) -> str:
	session_user = getattr(getattr(frappe, "session", None), "user", None)
	if not isinstance(session_user, str) or not session_user.strip() or session_user == "Guest":
		frappe.throw(
			frappe._(web_push.SIGN_IN_REQUIRED, context=web_push.TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	body = _request_fields()
	named_user = explicit_user if explicit_user is not None else body.get("user")
	if named_user not in (None, "") and named_user != session_user:
		frappe.throw(
			frappe._(web_push.OWN_PUSH_ONLY, context=web_push.TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	unknown_fields = sorted(set(body) - set(allowed_fields) - {"user"} - TRANSPORT_FIELDS)
	if unknown_fields:
		frappe.throw(
			frappe._(web_push.UNKNOWN_FIELD, context=web_push.TRANSLATION_CONTEXT).format(
				", ".join(unknown_fields)
			),
			web_push.InvalidPushSubscriptionError,
		)
	return session_user


def _extract_subscription_fields(
	*,
	endpoint: object,
	keys: object,
	p256dh: object,
	auth: object,
	expiration_time: object,
	subscription: object,
) -> tuple[object, object, object, object]:
	body = _request_fields()
	source: Mapping[str, object] = body
	if subscription is not None:
		if not isinstance(subscription, Mapping):
			frappe.throw(
				frappe._(web_push.INVALID_KEYS, context=web_push.TRANSLATION_CONTEXT),
				web_push.InvalidPushSubscriptionError,
			)
		unknown_nested = sorted(
			set(subscription) - {"endpoint", "keys", "p256dh", "auth", "expiration_time", "expirationTime"}
		)
		if unknown_nested:
			frappe.throw(
				frappe._(web_push.UNKNOWN_FIELD, context=web_push.TRANSLATION_CONTEXT).format(
					", ".join(unknown_nested)
				),
				web_push.InvalidPushSubscriptionError,
			)
		source = subscription

	chosen_endpoint = endpoint if endpoint is not None else source.get("endpoint")
	chosen_keys = keys if keys is not None else source.get("keys")
	chosen_p256dh = p256dh if p256dh is not None else source.get("p256dh")
	chosen_auth = auth if auth is not None else source.get("auth")
	chosen_expiration = (
		expiration_time
		if expiration_time is not None
		else source.get("expiration_time", source.get("expirationTime"))
	)

	if chosen_keys is not None:
		if not isinstance(chosen_keys, Mapping):
			frappe.throw(
				frappe._(web_push.INVALID_KEYS, context=web_push.TRANSLATION_CONTEXT),
				web_push.InvalidPushSubscriptionError,
			)
		unknown_key_fields = sorted(set(chosen_keys) - {"p256dh", "auth"})
		if unknown_key_fields:
			frappe.throw(
				frappe._(web_push.UNKNOWN_FIELD, context=web_push.TRANSLATION_CONTEXT).format(
					", ".join(unknown_key_fields)
				),
				web_push.InvalidPushSubscriptionError,
			)
		if chosen_p256dh is None:
			chosen_p256dh = chosen_keys.get("p256dh")
		if chosen_auth is None:
			chosen_auth = chosen_keys.get("auth")

	return chosen_endpoint, chosen_p256dh, chosen_auth, chosen_expiration


# The person comes from the session; `_require_self_session` refuses Guest and any foreign `user` with 403.
@frappe.whitelist(methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=READ_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["GET"])
def get_web_push_status(user: object = None) -> dict:
	"""Return whether web push is enabled for the signed-in member and list stored endpoints."""
	member = _require_self_session(user, frozenset())
	return web_push.default_web_push_service().status(member)


# The person comes from the session; `_require_self_session` refuses Guest and any foreign `user` with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
def save_web_push_subscription(
	user: object = None,
	endpoint: object = None,
	keys: object = None,
	p256dh: object = None,
	auth: object = None,
	expiration_time: object = None,
	subscription: object = None,
) -> dict | None:
	"""Enable web push and store the signed-in member's browser push subscription."""
	if getattr(getattr(frappe, "flags", None), "read_only", False):
		return None
	member = _require_self_session(user, SAVE_ALLOWED_FIELDS)
	chosen_endpoint, chosen_p256dh, chosen_auth, chosen_expiration = _extract_subscription_fields(
		endpoint=endpoint,
		keys=keys,
		p256dh=p256dh,
		auth=auth,
		expiration_time=expiration_time,
		subscription=subscription,
	)
	return web_push.default_web_push_service().subscribe(
		member,
		endpoint=chosen_endpoint,
		p256dh=chosen_p256dh,
		auth=chosen_auth,
		expiration_time=chosen_expiration,
	)


# The person comes from the session; `_require_self_session` refuses Guest and any foreign `user` with 403.
@frappe.whitelist(methods=["POST"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=WRITE_LIMIT, seconds=WINDOW, user_based=True, ip_based=False, methods=["POST"])
def delete_web_push_subscription(
	user: object = None,
	endpoint: object = None,
) -> dict | None:
	"""Disable web push and delete the signed-in member's stored browser subscription."""
	if getattr(getattr(frappe, "flags", None), "read_only", False):
		return None
	member = _require_self_session(user, DELETE_ALLOWED_FIELDS)
	chosen_endpoint = endpoint if endpoint is not None else _request_fields().get("endpoint")
	return web_push.default_web_push_service().unsubscribe(member, endpoint=chosen_endpoint)
