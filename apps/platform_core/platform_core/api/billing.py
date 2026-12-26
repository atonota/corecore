# SPDX-License-Identifier: MIT
"""Panel billing endpoints that read Press with the site's service identity (CC-P359, SZ-7).

The panel never calls Press itself. These endpoints call the Press SaaS API with the `X-Site`
and `X-Site-Token` headers of this site. Press then answers with the data of the team that owns
the site. The caller's session stays on this site. Contract:
contracts/platform_core-billing.openapi.yaml.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

import frappe
from frappe.rate_limiter import rate_limit
import requests

from platform_core.identity import site_membership

TRANSLATION_CONTEXT = "platform_core.billing"
ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})
BASE_URL_SETTING = "press_subscription_url"
SECRET_SETTING = "fc_communication_secret"
PRESS_TIMEOUT_SECONDS = 5
PDF_SIGNATURE = b"%PDF-"
INVOICE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,139}")
AMOUNT = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,2})?")
MAX_AMOUNT = Decimal("1000000")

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
ENDPOINTS = (
	"list_plans",
	"start_payment",
	"list_invoices",
	"download_invoice_pdf",
	"list_payment_methods",
	"get_credit",
)


class BillingServiceUnavailableError(frappe.ValidationError):
	"""Press is not set up, did not answer or sent an answer this site cannot read."""

	http_status_code = 503


class PressUnreachableError(Exception):
	"""Press is not set up, did not answer or sent an answer in an unknown shape."""


class PressRefusedError(Exception):
	"""Press refused the request for this team, for example an invoice of another team."""


def _text(raw: Any) -> str:
	return raw.strip() if isinstance(raw, str) else ""


def _unavailable() -> None:
	frappe.throw(
		frappe._(
			"The billing service is not reachable. Try again later.",
			context=TRANSLATION_CONTEXT,
		),
		BillingServiceUnavailableError,
	)


def _refused() -> None:
	frappe.throw(
		frappe._("You do not have permission to see this billing data.", context=TRANSLATION_CONTEXT),
		frappe.PermissionError,
	)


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
		# Looked up per call, so the module's `requests` stays the only network path.
		self._http_post = http_post or (lambda *args, **kwargs: requests.post(*args, **kwargs))

	def _base_url(self, conf: Mapping[str, Any]) -> str | None:
		base = _text(conf.get(BASE_URL_SETTING))
		parsed = urlsplit(base)
		if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
			return None
		if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
			return None
		return base.rstrip("/")

	def _post(self, method: str, payload: Mapping[str, Any]):
		conf = self._conf_reader()
		base = self._base_url(conf)
		secret = _text(conf.get(SECRET_SETTING))
		site = self._site_reader()
		if not base or not secret or not site:
			raise PressUnreachableError("Press is not set up for this site.")
		try:
			response = self._http_post(
				f"{base}/api/method/{method}",
				json=dict(payload),
				headers={"X-Site": site, "X-Site-Token": secret},
				timeout=PRESS_TIMEOUT_SECONDS,
				allow_redirects=False,
			)
		except requests.RequestException as error:
			raise PressUnreachableError("Press did not answer.") from error
		if response.status_code in (403, 404):
			raise PressRefusedError(method)
		if response.status_code != 200:
			raise PressUnreachableError(f"Press answered {response.status_code}.")
		return response

	def call(self, method: str, **payload: Any) -> Any:
		response = self._post(method, payload)
		try:
			body = response.json()
		except ValueError as error:
			raise PressUnreachableError("Press sent an answer that is not JSON.") from error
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


def _amount(raw: Any) -> str:
	text = _text(raw) if isinstance(raw, str) else str(raw) if isinstance(raw, int | Decimal) else ""
	amount = None
	if AMOUNT.fullmatch(text):
		try:
			amount = Decimal(text)
		except InvalidOperation:
			amount = None
	if amount is None or amount <= 0 or amount > MAX_AMOUNT:
		frappe.throw(frappe._("The amount is not valid.", context=TRANSLATION_CONTEXT), frappe.ValidationError)
	return text


class BillingService:
	"""The panel billing use cases. Each one checks the caller first and Press second."""

	def __init__(self, access: BillingAccess, press: PressBillingClient) -> None:
		self._access = access
		self._press = press

	def list_plans(self) -> dict:
		self._access.require_member()
		return {"plans": _rows(self._press.call("press.saas.api.site.get_plans"), PLAN_FIELDS)}

	def start_payment(self, amount: Any) -> dict:
		self._access.require_admin()
		checked = _amount(amount)
		intent = self._press.call(
			"press.saas.api.billing.create_payment_intent_for_buying_credits", amount=checked
		)
		if not isinstance(intent, Mapping):
			raise PressUnreachableError("Press sent a payment in an unknown shape.")
		secret, key = _text(intent.get("client_secret")), _text(intent.get("publishable_key"))
		if not secret or not key:
			raise PressUnreachableError("Press sent a payment without its keys.")
		return {"client_secret": secret, "publishable_key": key}

	def list_invoices(self) -> dict:
		self._access.require_admin()
		return {"invoices": _rows(self._press.call("press.saas.api.billing.get_invoices"), INVOICE_FIELDS)}

	def invoice_pdf(self, invoice: Any) -> tuple[str, bytes]:
		self._access.require_admin()
		name = _text(invoice)
		if not INVOICE_NAME.fullmatch(name):
			frappe.throw(
				frappe._("The invoice name is not valid.", context=TRANSLATION_CONTEXT), frappe.ValidationError
			)
		try:
			content = self._press.download("press.saas.api.billing.download_invoice", name=name)
		except PressRefusedError:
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
	except (PressUnreachableError, PressRefusedError):
		# A Press refusal outside the invoice download means the site identity is wrong.
		_unavailable()


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_plans() -> dict:
	"""CC-P359: the plans Press offers to this site. Any active member may read them."""
	return _run(lambda service: service.list_plans())


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600, user_based=True, ip_based=False, methods=["POST"])
def start_payment(amount=None) -> dict:
	"""CC-P359: start a credit payment of the team. Only a team administrator may do it."""
	return _run(lambda service: service.start_payment(amount))


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_invoices() -> dict:
	"""CC-P359: the invoices of the team that owns this site."""
	return _run(lambda service: service.list_invoices())


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def download_invoice_pdf(invoice=None) -> None:
	"""CC-P359: the PDF of one invoice of the team that owns this site."""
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
	return _run(lambda service: service.list_payment_methods())


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_credit() -> dict:
	"""CC-P359: the available credit of the team."""
	return _run(lambda service: service.credit())
