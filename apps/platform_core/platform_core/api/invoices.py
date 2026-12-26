# SPDX-License-Identifier: MIT
"""HTTP entry point and Frappe adapters for downloading a company's own invoice (CC-40)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import frappe
import requests
from frappe.rate_limiter import rate_limit

from platform_core.identity import site_membership
from platform_core.invoice_export import (
	InvoiceAccessDeniedError,
	InvoiceDownloadService,
	InvoiceRepository,
)
from platform_core.observability.request_id import outbound_headers

TRANSLATION_CONTEXT = "platform_core.invoices"
DOWNLOAD_ROLES = frozenset({"System Manager", "Tenant Admin"})
PRESS_INVOICE_METHOD = "/api/method/press.saas.api.billing.get_invoice"
PRESS_TIMEOUT_SECONDS = 3


def _trimmed_text(raw: Any) -> str:
	return raw.strip() if isinstance(raw, str) else ""


class FrappeInvoiceSiteContext:
	"""Reads the caller, site company, and site name from the server-side Frappe context."""

	def __init__(
		self,
		*,
		user_reader: Callable[[], str] | None = None,
		company_reader: Callable[[], str] | None = None,
		site_reader: Callable[[], str] | None = None,
	) -> None:
		self._user_reader = user_reader or (lambda: _trimmed_text(getattr(frappe.session, "user", "")))
		self._company_reader = company_reader or site_membership.site_organization
		self._site_reader = site_reader or (lambda: _trimmed_text(getattr(frappe.local, "site", "")))

	def current_user(self) -> str:
		return self._user_reader()

	def current_company(self) -> str:
		return self._company_reader()

	def current_site(self) -> str:
		return self._site_reader()


class FrappeInvoiceAuthorizer:
	"""Checks company membership, administrator download role, and invoice record ownership."""

	def __init__(
		self,
		*,
		roles_reader: Callable[[str], list[str]] | None = None,
		membership_checker: Callable[[str, str], str | None] | None = None,
		permission_checker: Callable[..., bool] | None = None,
	) -> None:
		self._roles_reader = roles_reader or (lambda user: list(frappe.get_roles(user)))
		self._membership_checker = membership_checker or (
			lambda user, company: site_membership.active_membership(user, company)
		)
		self._permission_checker = permission_checker or (
			lambda *args, **kwargs: frappe.has_permission(*args, **kwargs)
		)

	def may_download(self, user: str, company: str) -> bool:
		if not user or user == "Guest" or not company:
			return False
		if not DOWNLOAD_ROLES.intersection(self._roles_reader(user)):
			return False
		if not self._permission_checker("User", ptype="read", doc=user, user=user):
			return False
		if user != "Administrator" and not self._membership_checker(user, company):
			return False
		return True

	def may_read_record(
		self,
		user: str,
		company: str,
		site: str,
		invoice_record: Mapping[str, Any],
	) -> bool:
		owner_company = _trimmed_text(invoice_record.get("company")) or _trimmed_text(
			invoice_record.get("organization")
		)
		if not owner_company or owner_company != company:
			return False
		record_site = _trimmed_text(invoice_record.get("site"))
		if record_site and site and record_site != site:
			return False
		record_permission = getattr(invoice_record, "has_permission", None)
		if callable(record_permission) and not record_permission("read", user=user):
			return False
		return True


class PressInvoiceGateway:
	"""Fetches an issued company invoice from the configured Press billing service over HTTPS."""

	def __init__(
		self,
		*,
		conf_reader: Callable[[], Mapping[str, Any]] | None = None,
		site_reader: Callable[[], str] | None = None,
		http_post: Callable[..., Any] | None = None,
	) -> None:
		self._conf_reader = conf_reader or (lambda: frappe.conf)
		self._site_reader = site_reader or (lambda: _trimmed_text(getattr(frappe.local, "site", "")))
		self._http_post = http_post or requests.post

	def _validated_base_url(self, conf: Mapping[str, Any]) -> str | None:
		base = conf.get("press_subscription_url")
		if not isinstance(base, str) or not base.strip():
			return None
		parsed = urlsplit(base)
		if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
			return None
		if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
			return None
		return base.rstrip("/")

	def _billing_token(self, conf: Mapping[str, Any]) -> str | None:
		subscription_conf = conf.get("subscription")
		if isinstance(subscription_conf, Mapping):
			nested = _trimmed_text(subscription_conf.get("secret_key"))
			if nested:
				return nested
		return None

	def find_invoice(self, invoice_number: str) -> Mapping[str, Any] | None:
		conf = self._conf_reader()
		base = self._validated_base_url(conf)
		token = self._billing_token(conf)
		site = self._site_reader()
		if not base or not token or not site:
			return None
		try:
			response = self._http_post(
				base + PRESS_INVOICE_METHOD,
				json={"name": invoice_number, "site": site},
				headers={"Authorization": f"Bearer {token}", "X-Press-Site": site, **outbound_headers()},
				timeout=PRESS_TIMEOUT_SECONDS,
				allow_redirects=False,
			)
			if response.status_code != 200:
				return None
			payload = response.json()
		except (requests.RequestException, ValueError):
			return None
		message = payload.get("message") if isinstance(payload, Mapping) else None
		return message if isinstance(message, Mapping) else None


def invoice_download_service(*, repository: InvoiceRepository | None = None) -> InvoiceDownloadService:
	"""Compose the company invoice download service with server-side Frappe collaborators."""
	return InvoiceDownloadService(
		site_context=FrappeInvoiceSiteContext(),
		authorizer=FrappeInvoiceAuthorizer(),
		repository=repository or PressInvoiceGateway(),
	)


class FrappeInvoiceDownloadController:
	"""Adapts `InvoiceDownloadService` to Frappe errors and downloadable HTTP responses."""

	def __init__(self, service: InvoiceDownloadService) -> None:
		self._service = service

	def check_permission(self) -> None:
		try:
			self._service.check_permission()
		except InvoiceAccessDeniedError as denial:
			raise frappe.PermissionError(
				frappe._(
					"You do not have permission to download this invoice.",
					context=TRANSLATION_CONTEXT,
				)
			) from denial

	def send(self, invoice_number: str, *, file_format: str = "csv") -> None:
		try:
			document = self._service.download(invoice_number, file_format=file_format)
		except InvoiceAccessDeniedError as denial:
			raise frappe.PermissionError(
				frappe._(
					"You do not have permission to download this invoice.",
					context=TRANSLATION_CONTEXT,
				)
			) from denial
		except ValueError:
			frappe.throw(
				frappe._(
					"The invoice download parameters are invalid.",
					context=TRANSLATION_CONTEXT,
				),
				frappe.ValidationError,
			)

		frappe.local.response["filename"] = document.filename
		frappe.local.response["filecontent"] = document.content
		frappe.local.response["type"] = "download"
		frappe.local.response["content_type"] = document.content_type
		frappe.local.response["display_content_as"] = "attachment"
		frappe.local.response_headers.update(
			{
				"Cache-Control": "private, no-store",
				"X-Content-Type-Options": "nosniff",
			}
		)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def download_invoice(invoice_number: str, file_format: str = "csv") -> None:
	"""Download an issued invoice owned by the current site's company (CC-40)."""
	controller = FrappeInvoiceDownloadController(invoice_download_service())
	controller.check_permission()
	controller.send(invoice_number, file_format=file_format)
