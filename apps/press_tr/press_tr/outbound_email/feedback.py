# SPDX-License-Identifier: AGPL-3.0
"""Site-local feedback from an authenticated email provider."""

import hashlib
import hmac
import json
import time
from typing import Protocol

import frappe
from frappe.rate_limiter import rate_limit

from press_tr.outbound_email.delivery import address_of
from press_tr.outbound_email.hooks import BLOCK, address_key, is_blocked


class FeedbackProvider(Protocol):
	def verify(self, body: bytes, signature: str | None) -> tuple[str, str]: ...


class SignedJSON:
	def __init__(self, secret):
		self.secret = secret

	def verify(self, body, signature):
		if not self.secret or not signature or not signature.isascii():
			raise PermissionError
		expected = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
		if not hmac.compare_digest(expected, signature):
			raise PermissionError
		payload = json.loads(body)
		if not isinstance(payload, dict):
			raise ValueError
		stamp = payload.get("timestamp")
		now = int(time.time())
		if type(stamp) is not int or abs(now - stamp) > 300:
			raise PermissionError
		email, event = payload.get("email"), payload.get("event")
		if not isinstance(email, str) or not address_of(email) or "@" not in address_of(email):
			raise ValueError
		if event not in ("hard_bounce", "complaint", "soft_bounce"):
			raise ValueError
		return email, event


class FeedbackService:
	def __init__(self, provider: FeedbackProvider, get_doc):
		self.provider = provider
		self.get_doc = get_doc

	def accept(self, body, signature):
		email, event = self.provider.verify(body, signature)
		if event in ("hard_bounce", "complaint"):
			# ignore-permissions: Only a verified provider can create a block as Guest on this site.
			self.get_doc({"doctype": BLOCK, "address_key": address_key(email), "reason": event}).insert(
				ignore_permissions=True, ignore_if_duplicate=True
			)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def receive():
	service = FeedbackService(SignedJSON(frappe.conf.get("outbound_email_feedback_secret")), frappe.get_doc)
	try:
		service.accept(frappe.request.get_data(), frappe.get_request_header("X-Email-Signature"))
	except PermissionError:
		frappe.response["http_status_code"] = 401
	except ValueError:
		frappe.response["http_status_code"] = 400


@frappe.whitelist(methods=["POST"])
def unblock(email: str):
	frappe.only_for("System Manager")
	if is_blocked(email):
		block = frappe.get_doc(BLOCK, address_key(email))
		block.check_permission("delete")
		block.delete()
