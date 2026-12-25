import secrets
import time

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from press_tr.api import rate_limit_namespace
from press_tr.api.auth import start_login
from press_tr.press_identity.deletion import (
	clear_reauthentication,
	fresh_reauthentication,
	human_identity,
	mark_deletion_status,
	send_deletion_request,
)
from press_tr.press_identity.oidc import reject
from press_tr.press_identity.recovery import request_review
from press_tr.press_identity.recovery_keys import remove_recovered_keys as remove_recovered_keys_for_review


@frappe.whitelist(methods=["POST"])
def request_deletion(confirm: bool = False) -> dict[str, str | bool]:
	link = human_identity()
	neutral_csrf = frappe.get_request_header("X-CSRF-Token")
	legacy_csrf = frappe.get_request_header("X-Frappe-CSRF-Token")
	if (
		neutral_csrf is not None
		and legacy_csrf is not None
		and not secrets.compare_digest(neutral_csrf.encode("utf-8"), legacy_csrf.encode("utf-8"))
	):
		reject()
	csrf_token = neutral_csrf if neutral_csrf is not None else (legacy_csrf or "")
	saved_token = frappe.session.data.get("csrf_token")
	saved_bytes = saved_token.encode("utf-8") if isinstance(saved_token, str) else b""
	if (
		not csrf_token
		or not saved_bytes
		or not secrets.compare_digest(csrf_token.encode("utf-8"), saved_bytes)
	):
		reject()
	body_csrf = frappe.form_dict.pop("csrf_token", None)
	if body_csrf is not None and (
		not isinstance(body_csrf, str) or not secrets.compare_digest(body_csrf.encode("utf-8"), saved_bytes)
	):
		reject()
	if type(frappe.form_dict.get("confirm")) is not bool or set(frappe.form_dict) - {"cmd", "confirm"}:
		reject()
	if not confirm:
		return start_login(
			{"sid": frappe.session.sid, "subject": link.subject, "started_at": int(time.time())}
		)

	authenticated_at = fresh_reauthentication()
	if authenticated_at is None:
		frappe.throw(
			_("Verify your identity again before deleting your account.", context="press_tr"),
			frappe.PermissionError,
		)
	if not send_deletion_request(link, authenticated_at):
		mark_deletion_status("pending")
		return {"pending": True}
	mark_deletion_status("submitted")
	clear_reauthentication()
	return {"submitted": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit_namespace("press_tr.api.account.request_recovery")
@rate_limit(limit=5, seconds=3600)
def request_recovery(email: str) -> dict[str, bool]:
	# Email access alone never recovers an account. The request only queues a review record.
	# The answer and the work are the same for every address, so neither the body nor the
	# answer time reveals who has an account.
	if set(frappe.form_dict) - {"cmd", "email"} or not isinstance(email, str):
		reject()
	request_review(email)
	return {"received": True}


@frappe.whitelist(methods=["POST"])
def remove_recovered_keys(review: str) -> dict[str, str]:
	# A reviewer starts this from the desk form after approval (AJA-420). The step checks the
	# browser session, the write permission, the account owner and the review state itself.
	csrf_token = frappe.get_request_header("X-Frappe-CSRF-Token", "")
	saved_token = frappe.session.data.get("csrf_token")
	if not csrf_token or not saved_token or not secrets.compare_digest(csrf_token, saved_token):
		reject()
	if set(frappe.form_dict) - {"cmd", "review"}:
		reject()
	return remove_recovered_keys_for_review(review)
