# SPDX-License-Identifier: MIT
"""Billing endpoints of the panel.

- CC-P265: billing address form formats by billing country. Contract:
  `contracts/platform_core-invoices.openapi.yaml` and `contracts/billing_identity.schema.json`.
  No external address validation service is called.
- CC-P359, SZ-7: plans, payment start, invoices, invoice PDF, payment methods and credit. The panel
  never calls Press itself. These endpoints call the Press SaaS API with the `X-Site` and
  `X-Site-Token` headers of this site. Press then answers with the data of the team that owns the
  site. The caller's session stays on this site. Contract: contracts/platform_core-billing.openapi.yaml.
  A payment needs the ticked contract box. press_tr checks and keeps the acceptance on the team
  record before Press opens the payment intent (press_tr.api.site_billing).
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

import frappe
from frappe.rate_limiter import rate_limit
import requests

from platform_core.billing_identity import (
	AddressFormatReadService,
	AddressFormatRepository,
	CONTEXT,
)
from platform_core.identity import site_membership
from platform_core.sdk.genui import ComponentCatalog

ALLOWED_QUERY_KEYS = frozenset({"billing_country", "cmd", "_lang"})
TRANSLATION_CONTEXT = "platform_core.billing"
ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})
BASE_URL_SETTING = "press_subscription_url"
SITE_CREDENTIAL_SETTING = "fc_communication_secret"
PRESS_TIMEOUT_SECONDS = 5
PDF_SIGNATURE = b"%PDF-"
INVOICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,139}")
AMOUNT = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,2})?")
MAX_AMOUNT = Decimal("1000000")
CURRENCY = re.compile(r"[A-Z]{3}")
# A payment form older than this is not shown again. The purge endpoint removes its client secret.
PAYMENT_SECRET_LIFETIME = datetime.timedelta(hours=24)
# The purge reads the expired payment starts one page at a time.
PURGE_PAGE_LENGTH = 500
START_CREDIT_PAYMENT = "press_tr.api.site_billing.start_credit_payment"

PLAN_FIELDS = (
	"name",
	"plan_title",
	"price_usd",
	"price_inr",
	"cpu_time_per_day",
	"max_database_usage",
	"max_storage_usage",
	"support_included",
)
INVOICE_FIELDS = (
	"name",
	"type",
	"status",
	"due_date",
	"period_start",
	"period_end",
	"total",
	"amount_paid",
	"amount_due",
	"payment_mode",
)
PAYMENT_METHOD_FIELDS = ("name", "brand", "last_4", "expiry_month", "expiry_year", "is_default")
PAYMENT_START_DOCTYPE = "PLT Payment Start"
START_PAYMENT_ENDPOINT = "platform_core.api.billing.start_payment"
ENDPOINTS = (
	"list_plans",
	"start_payment",
	"list_invoices",
	"download_invoice_pdf",
	"list_payment_methods",
	"get_credit",
	"purge_expired_payment_secrets",
)


class BillingServiceUnavailableError(frappe.ValidationError):
	"""Press is not set up, did not answer or sent an answer this site cannot read."""

	http_status_code = 503


class PressUnreachableError(Exception):
	"""Press is not set up, did not answer or sent an answer in an unknown shape."""


class PressRefusedError(Exception):
	"""Press refused the request for this team, for example an invoice of another team."""


class PressRejectedError(Exception):
	"""Press answered 417: it did not accept the request, for example the amount of a payment."""


def _text(raw: Any) -> str:
	return raw.strip() if isinstance(raw, str) else ""


def _fail(kind: type[BaseException], text: str) -> None:
	"""Raise `kind` with a fixed text and no chained error.

	Callers raise it outside any `except` block. The Press client frame holds the site secret. In
	developer mode Frappe stores an error record with the values of local variables, so no failure
	of this module may carry that frame. The error record is skipped for the same reason.
	"""
	error = kind(text)
	error.skip_error_log = True
	frappe.msgprint(text, indicator="red")
	raise error from None


def _unavailable() -> None:
	_fail(
		BillingServiceUnavailableError,
		frappe._("The billing service is not reachable. Try again later.", context=TRANSLATION_CONTEXT),
	)


def _refused() -> None:
	_fail(
		frappe.PermissionError,
		frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
	)


def _signed_in_user() -> str:
	"""Return the session user or refuse a guest before any further check."""
	caller = _text(getattr(frappe.session, "user", ""))
	if not caller or caller == "Guest":
		_refused()
	return caller

def _invalid(text: str) -> None:
	_fail(frappe.ValidationError, text)


class PressBillingClient:
	"""Calls one Press SaaS method with the service identity of this site, never with the user's."""

	def __init__(
		self,
		*,
		conf_reader: Callable[[], Mapping[str, Any]] | None = None,
		site_reader: Callable[[], str] | None = None,
		http_post: Callable[..., Any] | None = None,
	) -> None:
		self._conf_reader = conf_reader or (lambda: frappe.conf)
		self._site_reader = site_reader or (lambda: _text(getattr(frappe.local, "site", "")))
		# None means the module's `requests.post`, looked up per call in `_post`.
		self._http_post = http_post

	def _base_url(self) -> str | None:
		base = _text(self._conf_reader().get(BASE_URL_SETTING))
		parsed = urlsplit(base)
		if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
			return None
		if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
			return None
		return base.rstrip("/")

	def _post(self, method: str, payload: Mapping[str, Any]):
		base = self._base_url()
		site = self._site_reader()
		if not base or not site or not _text(self._conf_reader().get(SITE_CREDENTIAL_SETTING)):
			raise PressUnreachableError("Press is not set up for this site.")
		answered = True
		try:
			post = self._http_post or requests.post
			response = post(
				f"{base}/api/method/{method}",
				json=dict(payload),
				headers={"X-Site": site, "X-Site-Token": _text(self._conf_reader().get(SITE_CREDENTIAL_SETTING))},
				timeout=PRESS_TIMEOUT_SECONDS,
				allow_redirects=False,
			)
		except requests.RequestException:
			answered = False
		if not answered:
			raise PressUnreachableError("Press did not answer.")
		if response.status_code in (403, 404):
			raise PressRefusedError(method)
		if response.status_code == 417:
			raise PressRejectedError(method)
		if response.status_code != 200:
			raise PressUnreachableError(f"Press answered {response.status_code}.")
		return response

	def call(self, method: str, **payload: Any) -> Any:
		response = self._post(method, payload)
		try:
			body = response.json()
		except ValueError:
			body = None
		if not isinstance(body, Mapping) or "message" not in body:
			raise PressUnreachableError("Press sent an answer without a message.")
		return body["message"]

	def download(self, method: str, **payload: Any) -> bytes:
		content = self._post(method, payload).content
		if not isinstance(content, bytes) or not content.startswith(PDF_SIGNATURE):
			raise PressUnreachableError("Press sent an answer that is not a PDF file.")
		return content


class BillingAccess:
	"""Allows active members of the site's company. Billing data and payments need an admin role."""

	def __init__(
		self,
		*,
		user_reader: Callable[[], str] | None = None,
		company_reader: Callable[[], str] | None = None,
		roles_reader: Callable[[str], Iterable[str]] | None = None,
		membership_checker: Callable[[str, str], str | None] | None = None,
	) -> None:
		self._user_reader = user_reader or (lambda: _text(getattr(frappe.session, "user", "")))
		self._company_reader = company_reader or site_membership.site_organization
		self._roles_reader = roles_reader or (lambda user: frappe.get_roles(user))
		self._membership_checker = membership_checker or site_membership.active_membership

	def _member(self) -> str | None:
		user = self._user_reader()
		company = self._company_reader()
		if not user or user == "Guest" or not company:
			return None
		if user != "Administrator" and not self._membership_checker(user, company):
			return None
		return user

	def require_member(self) -> None:
		if not self._member():
			_refused()

	def require_admin(self) -> None:
		user = self._member()
		if not user or not ADMIN_ROLES.intersection(self._roles_reader(user)):
			_refused()


def _rows(message: Any, fields: tuple[str, ...]) -> list[dict]:
	if not isinstance(message, list):
		raise PressUnreachableError("Press sent a list in an unknown shape.")
	rows = []
	for press_row in message:
		if not isinstance(press_row, Mapping) or not _text(press_row.get("name")):
			raise PressUnreachableError("Press sent a row in an unknown shape.")
		rows.append({field: press_row[field] for field in fields if field in press_row})
	return rows


def _currency(raw: Any) -> str:
	"""The ISO 4217 code of the team or the payment. Without it no money value is shown."""
	if not isinstance(raw, str) or not CURRENCY.fullmatch(raw):
		raise PressUnreachableError("Press sent no currency.")
	return raw


def _acceptance(terms_accepted: Any, marketing_consent: Any) -> str:
	"""Refuse a payment without the ticked contract box. Return the address the acceptance came from."""
	if terms_accepted is not True or marketing_consent not in (True, False, None):
		_invalid(frappe._("Accept the contract texts to continue.", context=TRANSLATION_CONTEXT))
	address = _text(getattr(frappe.local, "request_ip", ""))
	if not address:
		_invalid(frappe._("The acceptance needs a web request.", context=TRANSLATION_CONTEXT))
	return address


def _amount(raw: Any) -> Decimal:
	if isinstance(raw, bool):
		raw = None
	text = _text(raw) if isinstance(raw, str) else str(raw) if isinstance(raw, int | float | Decimal) else ""
	amount = None
	if AMOUNT.fullmatch(text):
		try:
			amount = Decimal(text)
		except InvalidOperation:
			amount = None
	if amount is None or amount <= 0 or amount > MAX_AMOUNT:
		_invalid(frappe._("The amount is not valid.", context=TRANSLATION_CONTEXT))
	return amount


class PaymentStarts:
	"""Runs a payment start once per `Idempotency-Key` with the shared layer (contracts/idempotency.md).

	The layer needs a result record to replay the first answer. "PLT Payment Start" is that record.
	It keeps the client secret in an encrypted password field. A replay checks the read right again.
	"""

	def __init__(self, layer=None) -> None:
		if layer is None:
			# Late import: the layer needs the Frappe ORM, the read endpoints do not.
			from platform_core.idempotency import core as layer
		self._layer = layer

	def once(self, amount: Any, open_intent: Callable[[], Mapping[str, Any]]) -> dict:
		return self._layer.run(
			endpoint=START_PAYMENT_ENDPOINT,
			key=self._layer.request_key(),
			payload=self._layer.request_body((), {"amount": amount}),
			create_record=lambda: self._insert(open_intent()),
			organization=self._layer.default_organization(),
			account=frappe.session.user,
			render=self.render,
		)

	@staticmethod
	def _insert(intent: Mapping[str, Any]):
		record = frappe.get_doc({"doctype": PAYMENT_START_DOCTYPE, **intent})
		# Only administrators hold the create right. The record refuses an insert without this flag,
		# so the REST resource API cannot create one by hand.
		record.flags.from_billing_endpoint = True
		record.insert()
		return record

	@staticmethod
	def render(record) -> dict:
		created = frappe.utils.get_datetime(record.creation)
		secret = record.get_password("client_secret", raise_exception=False)
		if not secret or created < frappe.utils.now_datetime() - PAYMENT_SECRET_LIFETIME:
			_invalid(frappe._("The payment form has expired. Start a new payment.", context=TRANSLATION_CONTEXT))
		return {"client_secret": secret, "publishable_key": record.publishable_key, "currency": record.currency}


class BillingService:
	"""The panel billing use cases. Each one checks the caller first and Press second."""

	def __init__(
		self, access: BillingAccess, press: PressBillingClient, payments: PaymentStarts | None = None
	) -> None:
		self._access = access
		self._press = press
		self._payments = payments or PaymentStarts()

	def list_plans(self) -> dict:
		self._access.require_member()
		return {"plans": _rows(self._press.call("press.saas.api.site.get_plans"), PLAN_FIELDS)}

	def start_payment(self, amount: Any, terms_accepted: Any = None, marketing_consent: Any = None) -> dict:
		"""Check the caller, the amount and the acceptance, then open the intent once per key."""
		self._access.require_admin()
		checked = _amount(amount)
		address = _acceptance(terms_accepted, marketing_consent)
		return self._payments.once(amount, lambda: self._payment_intent(checked, marketing_consent, address))

	def _payment_intent(self, checked: Decimal, marketing_consent: Any, address: str) -> dict:
		rejected = False
		try:
			# press_tr keeps the acceptance, then asks Press for the intent. The amount goes as a number.
			intent = self._press.call(
				START_CREDIT_PAYMENT,
				amount=float(checked),
				terms_accepted=True,
				marketing_consent=marketing_consent,
				client_ip=address,
			)
		except PressRejectedError:
			rejected = True
		if rejected:
			_invalid(
				frappe._(
					"The payment could not be started. Check the amount and try again.",
					context=TRANSLATION_CONTEXT,
				)
			)
		if not isinstance(intent, Mapping):
			raise PressUnreachableError("Press sent a payment in an unknown shape.")
		secret, key = _text(intent.get("client_secret")), _text(intent.get("publishable_key"))
		if not secret or not key:
			raise PressUnreachableError("Press sent a payment without its keys.")
		currency = _currency(intent.get("currency"))
		return {"amount": float(checked), "client_secret": secret, "publishable_key": key, "currency": currency}

	def list_invoices(self) -> dict:
		"""Press keeps invoices in the team currency and leaves it out of the rows, so the team names it."""
		self._access.require_admin()
		rows = _rows(self._press.call("press.saas.api.billing.get_invoices"), INVOICE_FIELDS)
		team = self._press.call("press.saas.api.team.info")
		currency = _currency(team.get("currency") if isinstance(team, Mapping) else None)
		return {"invoices": [{**row, "currency": currency} for row in rows]}

	def invoice_pdf(self, invoice: Any) -> tuple[str, bytes]:
		self._access.require_admin()
		name = _text(invoice)
		if not INVOICE_NAME.fullmatch(name):
			_invalid(frappe._("The invoice name is not valid.", context=TRANSLATION_CONTEXT))
		content = None
		try:
			content = self._press.download("press.saas.api.billing.download_invoice", name=name)
		except PressRefusedError:
			content = None
		if content is None:
			# Another team's invoice and an unknown invoice get the same answer.
			_refused()
		return name, content

	def list_payment_methods(self) -> dict:
		self._access.require_admin()
		rows = _rows(self._press.call("press.saas.api.billing.get_payment_methods"), PAYMENT_METHOD_FIELDS)
		return {"payment_methods": rows}

	def credit(self) -> dict:
		self._access.require_admin()
		upcoming = self._press.call("press.saas.api.billing.upcoming_invoice")
		credits = upcoming.get("available_credits") if isinstance(upcoming, Mapping) else None
		if not isinstance(credits, str) or not credits.strip():
			raise PressUnreachableError("Press sent the credit in an unknown shape.")
		return {"available_credits": credits.strip()}


def billing_service() -> BillingService:
	"""Compose the billing service with server-side Frappe collaborators."""
	return BillingService(BillingAccess(), PressBillingClient())


def _run(use_case: Callable[[BillingService], Any]) -> Any:
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	try:
		return use_case(billing_service())
	except (PressUnreachableError, PressRefusedError, PressRejectedError):
		# A Press refusal outside the invoice download means the site identity is wrong.
		pass
	# Raised outside the `except` block, so the error does not chain the Press client frame.
	_unavailable()


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_plans() -> dict:
	"""CC-P359: the plans Press offers to this site. Any active member may read them."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return _run(lambda service: service.list_plans())


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def start_payment(amount=None, terms_accepted=None, marketing_consent=None) -> dict:
	"""CC-P359: start a credit payment of the team. Only a team administrator may do it."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return _run(lambda service: service.start_payment(amount, terms_accepted, marketing_consent))


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_invoices() -> dict:
	"""CC-P359: the invoices of the team that owns this site."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return _run(lambda service: service.list_invoices())


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def download_invoice_pdf(invoice=None) -> None:
	"""CC-P359: the PDF of one invoice of the team that owns this site."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	name, content = _run(lambda service: service.invoice_pdf(invoice))
	frappe.local.response["filename"] = f"{name}.pdf"
	frappe.local.response["filecontent"] = content
	frappe.local.response["type"] = "download"
	frappe.local.response["content_type"] = "application/pdf"
	frappe.local.response["display_content_as"] = "attachment"
	frappe.local.response_headers["X-Content-Type-Options"] = "nosniff"


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_payment_methods() -> dict:
	"""CC-P359: the saved payment methods of the team, without card numbers."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return _run(lambda service: service.list_payment_methods())


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_credit() -> dict:
	"""CC-P359: the available credit of the team."""
	caller = _signed_in_user()
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(
			frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
			frappe.PermissionError,
		)
	return _run(lambda service: service.credit())


@frappe.whitelist(methods=["POST"])
def purge_expired_payment_secrets() -> dict:
	"""CC-P359: an operator removes the client secrets of expired payment starts. No schedule runs it.

	The record stays. Its key is older than 24 hours, so a repeated request with that key counts as a
	new key and opens a new payment (contracts/idempotency.md, idempotency.core.is_expired).
	"""
	frappe.only_for("System Manager")
	if not frappe.has_permission(PAYMENT_START_DOCTYPE, "read"):
		frappe.throw(frappe._("Not permitted", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	from frappe.utils.password import delete_all_passwords_for

	cutoff = frappe.utils.now_datetime() - PAYMENT_SECRET_LIFETIME
	purged = 0
	while True:
		names = frappe.get_all(
			PAYMENT_START_DOCTYPE,
			filters={"creation": ["<", cutoff]},
			pluck="name",
			order_by="creation asc, name asc",
			limit_start=purged,
			limit_page_length=PURGE_PAGE_LENGTH,
		)
		for name in names:
			delete_all_passwords_for(PAYMENT_START_DOCTYPE, name)
		purged += len(names)
		if len(names) < PURGE_PAGE_LENGTH:
			return {"purged": purged}


def address_format_read_service(
	*,
	format_repository: AddressFormatRepository | None = None,
	component_catalog: ComponentCatalog | None = None,
) -> AddressFormatReadService:
	"""Compose the billing address format read service with server-side collaborators."""
	return AddressFormatReadService(
		format_repository=format_repository,
		component_catalog=component_catalog,
	)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_address_format(billing_country: str = "") -> dict[str, Any]:
	"""Return the ordered fields, required fields, postal code rule and base GenUI components (CC-P265)."""
	caller = getattr(getattr(frappe, "session", None), "user", None)
	if not isinstance(caller, str) or not caller.strip() or caller == "Guest":
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	if not site_membership.may_open_session(caller):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)

	query_map = getattr(frappe, "form_dict", None) or {}
	unexpected_keys = set(query_map) - ALLOWED_QUERY_KEYS
	if unexpected_keys:
		frappe.throw(
			frappe._("Unsupported request parameters.", context=CONTEXT),
			frappe.ValidationError,
		)

	return address_format_read_service().read_format(billing_country)
