# SPDX-License-Identifier: AGPL-3.0
from email.errors import HeaderParseError
from email.headerregistry import Address
from functools import wraps

import frappe
from frappe import _
from frappe.exceptions import FrappeTypeError
from frappe.rate_limiter import rate_limit
from werkzeug.exceptions import HTTPException, ServiceUnavailable

from press_tr import terms
from press_tr.api import rate_limit_namespace
from press_tr.press_identity.customer import team_admin
from press_tr.press_identity.disposable_email import reject_disposable
from press_tr.press_identity.trial_signup import finish_pending, pending_consent, request_trial_signup

MAX_PRODUCT_LENGTH = 140
MAX_EMAIL_LENGTH = 254
SIGNUP_FIELDS = {"cmd", "email", "product", "consent", "marketing_consent"}


def redact_email(endpoint):
	@wraps(endpoint)
	def redacted(*args, **kwargs):
		# Frappe writes form fields into error logs, rate limit errors too. The address stays out.
		frappe.form_dict.pop("email", None)
		try:
			return endpoint(*args, **kwargs)
		except Exception as error:
			# Frappe also writes the variables of every frame into the Error Log, the address too.
			if isinstance(error, HTTPException) or getattr(error, "http_status_code", 500) < 500:
				# A refusal keeps its answer. Developer mode would record it, so the record is skipped.
				error.skip_error_log = True
				raise
			# An unexpected error becomes a 503. Frappe answers it without a record.
			frappe.logger("press_tr").warning("Trial request failed: %s", type(error).__name__)
			raise ServiceUnavailable(_("Trial sign-up is not open yet.", context="press_tr")) from None

	return redacted


@frappe.whitelist(allow_guest=True, methods=["POST"])
@redact_email
@rate_limit_namespace("press_tr.api.trial.request_signup")
@rate_limit(limit=5, seconds=3600)
def request_signup(email: object, product: object, consent=None, marketing_consent=None) -> dict[str, bool]:
	# G-79: a person without a session asks for a trial. Keycloak registration stays closed.
	# The answer is the same for every address. The account work runs later in a background job,
	# so neither the answer nor its time shows whether an account exists.
	# `object` keeps the whitelist type check away. That check runs before redact_email,
	# so its error would put the address into the Error Log. The check below runs inside it.
	if not isinstance(email, str) or not isinstance(product, str):
		# The same 417 answer as the whitelist type check. The message names no value.
		raise FrappeTypeError(_("Email and product must be text.", context="press_tr"))
	if set(frappe.form_dict) - SIGNUP_FIELDS or not 1 <= len(product) <= MAX_PRODUCT_LENGTH:
		_deny()
	if terms.text(terms.PRIVACY_NOTICE) is None:
		# Consent needs the privacy notice. Without its address and version the trial form is closed.
		raise ServiceUnavailable(_("Trial sign-up is not open yet.", context="press_tr"))
	# The contract allows only `true`. The page sends JSON, so the value is a real boolean.
	if consent is not True:
		frappe.throw(_("Accept the privacy notice to continue.", context="press_tr"), frappe.ValidationError)
	# CC-P214: the version, the moment and the IP address of the consent, and the marketing box.
	accepted = terms.acceptance(terms.TRIAL_TEXTS, consent, marketing_consent)
	address = _address(email)
	reject_disposable(address)
	if not frappe.db.get_value("Product Trial", product, "published"):
		frappe.throw(_("This trial product is not available.", context="press_tr"), frappe.DoesNotExistError)
	request_trial_signup(address, product, accepted)
	return {"received": True}


def _address(email: str) -> str:
	address = email.strip().lower()
	try:
		parsed = Address(addr_spec=address)
	except (ValueError, HeaderParseError, IndexError):
		parsed = None
	if (
		parsed is None
		or len(address) > MAX_EMAIL_LENGTH
		or parsed.addr_spec != address
		or not parsed.username
		or "." not in parsed.domain
	):
		frappe.throw(_("Enter a valid email address.", context="press_tr"), frappe.ValidationError)
	return address


@frappe.whitelist(methods=["POST"])
def start(product: str) -> dict[str, str | None]:
	# G-79: self sign-up opens only through this trial flow. Keycloak registration is closed.
	if not isinstance(product, str) or not 1 <= len(product) <= MAX_PRODUCT_LENGTH:
		_deny()
	team = team_admin({"product"})
	reject_disposable(frappe.session.user)
	if not frappe.db.get_value("Product Trial", product, "published"):
		frappe.throw(_("This trial product is not available.", context="press_tr"), frappe.DoesNotExistError)

	from press.api.product_trial import _get_or_create_site_request

	request = _get_or_create_site_request(product, team.name, None)
	# CC-P214: the consent of the trial request moves to the team record, like a payment acceptance.
	terms.save(team.name, pending_consent(frappe.session.user, product))
	finish_pending(frappe.session.user, product)
	return {
		"name": request.name,
		"site": request.site,
		"status": request.status,
		"product_trial": request.product_trial,
	}


def _deny():
	frappe.throw(_("This Press request is not allowed.", context="press_tr"), frappe.PermissionError)
