# SPDX-License-Identifier: MIT
"""Press Marketplace catalog, plan selection and installation services for the panel (CC-P360).

The panel never connects directly to Press (SZ-7). It calls `platform_core.api.app_modules` with its
same-origin Frappe session cookie and CSRF header. This module verifies the site's company, active
membership and administrator role (`System Manager` or `Tenant Admin`), and talks to Press over
HTTPS through `/api/method/press_tr.mcp.serve_request` without changing Press code.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol
from urllib.parse import urlsplit

import frappe
import requests

from platform_core.identity import site_membership
from platform_core.observability.request_id import outbound_headers

TRANSLATION_CONTEXT = "platform_core.marketplace"
ADMIN_ROLES = frozenset({"System Manager", "Tenant Admin"})
PRESS_URL_SETTING = "press_subscription_url"
PRESS_CREDENTIAL_SETTING = "press_marketplace_token"
PRESS_MCP_METHOD = "/api/method/press_tr.mcp.serve_request"
PRESS_TIMEOUT_SECONDS = 5
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_NAME_LENGTH = 140
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_CREDENTIAL_WHITESPACE = re.compile(r"\s")

# Tests replace this with an in-memory fake Press callable. None selects requests.post.
PRESS_HTTP_POST: Callable[..., Any] | None = None


class MissingServiceError(TypeError):
	"""Raised when a required collaborator is omitted from a service constructor."""


class MarketplaceAccessDeniedError(PermissionError):
	"""Raised when the caller is not an authorized administrator of the current company site."""


class MarketplaceRequestError(ValueError):
	"""Raised when request arguments or selected Marketplace records fail validation."""

	def __init__(self, message_key: str) -> None:
		super().__init__(message_key)
		self.message_key = message_key


class MarketplaceUnavailableError(RuntimeError):
	"""Raised when Press Marketplace is not configured or does not return a valid answer."""


class MarketplaceServiceUnavailableError(frappe.ValidationError):
	"""HTTP 503 adapter exception when Press Marketplace cannot serve the request."""

	http_status_code = 503


class MarketplaceSiteContext(Protocol):
	"""Server-side reader for the active user, company, site and installed applications."""

	def current_user(self) -> str: ...

	def current_company(self) -> str: ...

	def current_site(self) -> str: ...

	def installed_apps(self) -> frozenset[str]: ...


class MarketplaceAuthorizer(Protocol):
	"""Server-side authorization contract for company Marketplace administration."""

	def may_manage(self, user: str, company: str, site: str) -> bool: ...


class PressMarketplaceClient(Protocol):
	"""Client contract for Press Marketplace catalog, plan and installation operations."""

	def list_apps(self, *, limit: int) -> Sequence[Mapping[str, Any]]: ...

	def get_app_plans(self, *, app: str, limit: int) -> Sequence[Mapping[str, Any]]: ...

	def install_app(
		self,
		*,
		site: str,
		app: str,
		plan: str | None,
		confirm: bool,
	) -> Mapping[str, Any]: ...


def _trimmed_text(raw_text: Any) -> str:
	return raw_text.strip() if isinstance(raw_text, str) else ""


def _default_http_post(
	url: str,
	*,
	json: dict[str, Any],
	headers: dict[str, str],
	timeout: float | int,
	allow_redirects: bool,
) -> Any:
	if PRESS_HTTP_POST is not None:
		return PRESS_HTTP_POST(
			url,
			json=json,
			headers=headers,
			timeout=timeout,
			allow_redirects=allow_redirects,
		)
	return requests.post(
		url,
		json=json,
		headers=headers,
		timeout=timeout,
		allow_redirects=allow_redirects,
	)


class FrappeMarketplaceSiteContext:
	"""Reads the signed-in user, site company, site name and installed apps from Frappe."""

	def __init__(
		self,
		*,
		user_reader: Callable[[], str] | None = None,
		company_reader: Callable[[], str] | None = None,
		site_reader: Callable[[], str] | None = None,
		installed_reader: Callable[[], Sequence[str]] | None = None,
	) -> None:
		self._user_reader = user_reader or (lambda: _trimmed_text(getattr(frappe.session, "user", "")))
		self._company_reader = company_reader or site_membership.site_organization
		self._site_reader = site_reader or (lambda: _trimmed_text(getattr(frappe.local, "site", "")))
		self._installed_reader = installed_reader or (lambda: list(frappe.get_installed_apps()))

	def current_user(self) -> str:
		return self._user_reader()

	def current_company(self) -> str:
		return self._company_reader()

	def current_site(self) -> str:
		return self._site_reader()

	def installed_apps(self) -> frozenset[str]:
		return frozenset(name for name in self._installed_reader() if isinstance(name, str) and name)


class FrappeMarketplaceAuthorizer:
	"""Checks active company membership and company administrator role on the current site."""

	def __init__(
		self,
		*,
		roles_reader: Callable[[str], Sequence[str]] | None = None,
		membership_checker: Callable[[str, str], str | None] | None = None,
		company_missing_checker: Callable[[], bool] | None = None,
		permission_checker: Callable[..., bool] | None = None,
	) -> None:
		self._roles_reader = roles_reader or (lambda user: list(frappe.get_roles(user)))
		self._membership_checker = membership_checker or (
			lambda user, company: site_membership.active_membership(user, company)
		)
		self._company_missing_checker = company_missing_checker or site_membership.company_missing
		self._permission_checker = permission_checker or (
			lambda *args, **kwargs: bool(frappe.has_permission(*args, **kwargs))
		)

	def may_manage(self, user: str, company: str, site: str) -> bool:
		if not user or user == "Guest" or not site:
			return False
		if user == "Administrator":
			return True
		if self._company_missing_checker():
			return False
		if not ADMIN_ROLES.intersection(self._roles_reader(user)):
			return False
		if not self._permission_checker("User", ptype="read", doc=user, user=user):
			return False
		if company and not self._membership_checker(user, company):
			return False
		return True


class PressMcpMarketplaceGateway:
	"""Calls Press `press_tr.mcp.serve_request` over HTTPS with the site's service credential."""

	def __init__(
		self,
		*,
		conf_reader: Callable[[], Mapping[str, Any]] | None = None,
		http_post: Callable[..., Any] | None = None,
		headers_builder: Callable[[], Mapping[str, str]] | None = None,
		timeout_seconds: float | int = PRESS_TIMEOUT_SECONDS,
	) -> None:
		self._conf_reader = conf_reader or (lambda: frappe.conf)
		self._http_post = http_post or _default_http_post
		self._headers_builder = headers_builder or outbound_headers
		self._timeout_seconds = timeout_seconds

	@staticmethod
	def _validated_base_url(conf: Mapping[str, Any]) -> str | None:
		raw_base = conf.get(PRESS_URL_SETTING)
		if not isinstance(raw_base, str) or not raw_base.strip():
			return None
		trimmed_base = raw_base.strip()
		if _CONTROL_CHARACTER.search(trimmed_base):
			return None
		parsed = urlsplit(trimmed_base)
		if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
			return None
		if parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
			return None
		return trimmed_base.rstrip("/")

	@staticmethod
	def _authorization_header(conf: Mapping[str, Any]) -> str | None:
		raw_credential = conf.get(PRESS_CREDENTIAL_SETTING)
		if not isinstance(raw_credential, str):
			return None
		trimmed_credential = raw_credential.strip()
		if trimmed_credential.lower().startswith("token "):
			trimmed_credential = trimmed_credential[6:].strip()
		if not trimmed_credential or ":" not in trimmed_credential:
			return None
		if _CREDENTIAL_WHITESPACE.search(trimmed_credential) or _CONTROL_CHARACTER.search(trimmed_credential):
			return None
		left_part, _sep, right_part = trimmed_credential.partition(":")
		if not left_part or not right_part:
			return None
		return f"token {trimmed_credential}"

	def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
		conf = self._conf_reader() or {}
		base_url = self._validated_base_url(conf)
		authorization = self._authorization_header(conf)
		if not base_url or not authorization:
			raise MarketplaceUnavailableError("Press Marketplace is not configured.")
		request_headers = {
			**dict(self._headers_builder()),
			"Authorization": authorization,
			"Accept": "application/json",
		}
		rpc_body = {
			"jsonrpc": "2.0",
			"id": 1,
			"method": "tools/call",
			"params": {"name": tool_name, "arguments": arguments},
		}
		try:
			response = self._http_post(
				base_url + PRESS_MCP_METHOD,
				json=rpc_body,
				headers=request_headers,
				timeout=self._timeout_seconds,
				allow_redirects=False,
			)
			if response.status_code != 200:
				raise MarketplaceUnavailableError("Press Marketplace rejected the transport call.")
			envelope = response.json()
		except MarketplaceUnavailableError:
			raise
		except (requests.RequestException, ValueError, OSError) as failure:
			raise MarketplaceUnavailableError("Press Marketplace could not be reached.") from failure

		if not isinstance(envelope, Mapping) or "error" in envelope:
			raise MarketplaceUnavailableError("Press Marketplace returned a protocol error.")
		call_outcome = envelope.get("result")
		if not isinstance(call_outcome, Mapping):
			raise MarketplaceUnavailableError("Press Marketplace returned an unreadable envelope.")
		if call_outcome.get("isError") is True:
			self._raise_tool_error(call_outcome)
		if "structuredContent" in call_outcome and call_outcome["structuredContent"] is not None:
			return call_outcome["structuredContent"]
		content_blocks = call_outcome.get("content")
		if not isinstance(content_blocks, list) or not content_blocks:
			raise MarketplaceUnavailableError("Press Marketplace returned empty tool content.")
		first_block = content_blocks[0]
		raw_json_text = first_block.get("text") if isinstance(first_block, Mapping) else None
		if not isinstance(raw_json_text, str):
			raise MarketplaceUnavailableError("Press Marketplace returned non-text tool content.")
		try:
			return json.loads(raw_json_text)
		except ValueError as failure:
			raise MarketplaceUnavailableError("Press Marketplace returned malformed JSON text.") from failure

	@staticmethod
	def _raise_tool_error(call_outcome: Mapping[str, Any]) -> None:
		content_blocks = call_outcome.get("content")
		first_block = (
			content_blocks[0]
			if isinstance(content_blocks, list) and content_blocks and isinstance(content_blocks[0], Mapping)
			else {}
		)
		diagnostic = str(first_block.get("text", "")).lower()
		if any(
			phrase in diagnostic
			for phrase in (
				"plan does not belong",
				"plan is disabled",
				"marketplace app plan",
			)
		):
			raise MarketplaceRequestError("The selected plan is not available for this application.")
		if any(
			phrase in diagnostic
			for phrase in (
				"app is not published",
				"marketplace app",
			)
		):
			raise MarketplaceRequestError("The requested application is not available in the marketplace.")
		if "valid record name" in diagnostic:
			raise MarketplaceRequestError("Enter a valid application name.")
		raise MarketplaceUnavailableError("Press Marketplace reported an unexpected tool failure.")

	def list_apps(self, *, limit: int) -> Sequence[Mapping[str, Any]]:
		reply = self._call_tool("list_marketplace_apps", {"limit": limit})
		if not isinstance(reply, list):
			raise MarketplaceUnavailableError("Expected a list of Marketplace applications.")
		return reply

	def get_app_plans(self, *, app: str, limit: int) -> Sequence[Mapping[str, Any]]:
		reply = self._call_tool("get_app_plans", {"app": app, "limit": limit})
		if not isinstance(reply, list):
			raise MarketplaceUnavailableError("Expected a list of Marketplace application plans.")
		return reply

	def install_app(
		self,
		*,
		site: str,
		app: str,
		plan: str | None,
		confirm: bool,
	) -> Mapping[str, Any]:
		arguments: dict[str, Any] = {"site": site, "app": app, "confirm": confirm}
		if plan is not None:
			arguments["plan"] = plan
		reply = self._call_tool("install_app", arguments)
		if not isinstance(reply, Mapping):
			raise MarketplaceUnavailableError("Expected an installation outcome mapping.")
		return reply


def _clean_limit(raw_limit: object) -> int:
	if raw_limit is None:
		return DEFAULT_LIMIT
	if isinstance(raw_limit, bool):
		raise MarketplaceRequestError("The limit must be a whole number between 1 and 100.")
	if isinstance(raw_limit, int):
		parsed = raw_limit
	elif isinstance(raw_limit, str) and raw_limit.strip():
		text = raw_limit.strip()
		if not (text.isdigit() or (text.startswith("-") and text[1:].isdigit())):
			raise MarketplaceRequestError("The limit must be a whole number between 1 and 100.")
		parsed = int(text, 10)
	else:
		raise MarketplaceRequestError("The limit must be a whole number between 1 and 100.")
	if not 1 <= parsed <= MAX_LIMIT:
		raise MarketplaceRequestError("The limit must be a whole number between 1 and 100.")
	return parsed


def _clean_record_name(raw_name: object, *, error_message: str) -> str:
	if not isinstance(raw_name, str):
		raise MarketplaceRequestError(error_message)
	cleaned = raw_name.strip()
	if not cleaned or len(cleaned) > MAX_NAME_LENGTH or _CONTROL_CHARACTER.search(cleaned):
		raise MarketplaceRequestError(error_message)
	return cleaned


def _clean_optional_plan(raw_plan: object) -> str | None:
	if raw_plan is None:
		return None
	if not isinstance(raw_plan, str):
		raise MarketplaceRequestError("Enter a valid plan name.")
	if not raw_plan.strip():
		return None
	return _clean_record_name(raw_plan, error_message="Enter a valid plan name.")


def _clean_confirm(raw_confirm: object) -> bool:
	if raw_confirm is None:
		return False
	if not isinstance(raw_confirm, bool):
		raise MarketplaceRequestError("The confirm flag must be true or false.")
	return raw_confirm


def _clean_price(raw_price: object) -> int | float:
	if isinstance(raw_price, bool) or not isinstance(raw_price, (int, float)):
		if isinstance(raw_price, str) and raw_price.strip():
			try:
				parsed_float = float(raw_price.strip())
			except ValueError as failure:
				raise MarketplaceUnavailableError("Invalid plan price from Press.") from failure
		else:
			raise MarketplaceUnavailableError("Invalid plan price from Press.")
	else:
		parsed_float = raw_price
	if not math.isfinite(float(parsed_float)):
		raise MarketplaceUnavailableError("Non-finite plan price from Press.")
	if isinstance(parsed_float, int):
		return parsed_float
	return int(parsed_float) if parsed_float.is_integer() else parsed_float


class MarketplaceService:
	"""Application store service receiving site context, authorizer and Press client via constructor."""

	def __init__(
		self,
		*,
		site_context: MarketplaceSiteContext,
		authorizer: MarketplaceAuthorizer,
		press_client: PressMarketplaceClient,
	) -> None:
		if site_context is None or not all(
			callable(getattr(site_context, method, None))
			for method in ("current_user", "current_company", "current_site", "installed_apps")
		):
			raise MissingServiceError("MarketplaceService requires a valid MarketplaceSiteContext.")
		if authorizer is None or not callable(getattr(authorizer, "may_manage", None)):
			raise MissingServiceError("MarketplaceService requires a valid MarketplaceAuthorizer.")
		if press_client is None or not all(
			callable(getattr(press_client, method, None))
			for method in ("list_apps", "get_app_plans", "install_app")
		):
			raise MissingServiceError("MarketplaceService requires a valid PressMarketplaceClient.")
		self._site_context = site_context
		self._authorizer = authorizer
		self._press_client = press_client

	def check_permission(self) -> tuple[str, str]:
		user = self._site_context.current_user()
		company = self._site_context.current_company()
		site = self._site_context.current_site()
		if not self._authorizer.may_manage(user, company, site):
			raise MarketplaceAccessDeniedError("Access denied for Marketplace administration.")
		return user, site

	def list_apps(self, *, limit: object = DEFAULT_LIMIT) -> list[dict[str, object]]:
		self.check_permission()
		parsed_limit = _clean_limit(limit)
		installed = self._site_context.installed_apps()
		catalog_rows = self._press_client.list_apps(limit=parsed_limit)
		catalog: list[dict[str, object]] = []
		for row in catalog_rows[:parsed_limit]:
			if not isinstance(row, Mapping):
				raise MarketplaceUnavailableError("Invalid catalog entry from Press.")
			app_name = _trimmed_text(row.get("name"))
			if not app_name:
				raise MarketplaceUnavailableError("Missing application name in Press catalog.")
			title = _trimmed_text(row.get("title")) or app_name
			raw_description = row.get("description")
			description = raw_description if isinstance(raw_description, str) else ""
			catalog.append(
				{
					"name": app_name,
					"title": title,
					"description": description,
					"installed": app_name in installed,
				}
			)
		return catalog

	def get_app_plans(self, *, app: object, limit: object = DEFAULT_LIMIT) -> list[dict[str, object]]:
		self.check_permission()
		cleaned_app = _clean_record_name(app, error_message="Enter a valid application name.")
		parsed_limit = _clean_limit(limit)
		plan_rows = self._press_client.get_app_plans(app=cleaned_app, limit=parsed_limit)
		plans: list[dict[str, object]] = []
		for row in plan_rows[:parsed_limit]:
			if not isinstance(row, Mapping):
				raise MarketplaceUnavailableError("Invalid plan entry from Press.")
			plan_name = _trimmed_text(row.get("name"))
			if not plan_name:
				raise MarketplaceUnavailableError("Missing plan name in Press reply.")
			title = _trimmed_text(row.get("title")) or plan_name
			interval = _trimmed_text(row.get("interval"))
			plans.append(
				{
					"name": plan_name,
					"title": title,
					"interval": interval,
					"price_inr": _clean_price(row.get("price_inr", 0)),
					"price_usd": _clean_price(row.get("price_usd", 0)),
				}
			)
		return plans

	def install_app(
		self,
		*,
		app: object,
		plan: object = None,
		confirm: object = False,
	) -> dict[str, object]:
		_user, current_site = self.check_permission()
		cleaned_app = _clean_record_name(app, error_message="Enter a valid application name.")
		cleaned_plan = _clean_optional_plan(plan)
		confirm_flag = _clean_confirm(confirm)
		reply = self._press_client.install_app(
			site=current_site,
			app=cleaned_app,
			plan=cleaned_plan,
			confirm=confirm_flag,
		)
		if reply.get("site") != current_site or reply.get("app") != cleaned_app:
			raise MarketplaceUnavailableError("Press reply did not match the requested tenant site or app.")
		reported_plan = reply.get("plan")
		if reported_plan is not None and not isinstance(reported_plan, str):
			raise MarketplaceUnavailableError("Press reply carried a non-string plan identifier.")
		if not confirm_flag:
			if reply.get("preview") is not True:
				raise MarketplaceUnavailableError("Press reply missed the required preview marker.")
			next_step = reply.get("next_step")
			return {
				"action": "install_app",
				"site": current_site,
				"app": cleaned_app,
				"plan": reported_plan,
				"preview": True,
				"requires_confirm": True,
				"next_step": (
					next_step
					if isinstance(next_step, str) and next_step
					else "Call again with confirm=true to run this action."
				),
			}
		install_status = reply.get("status")
		if install_status not in {"triggered", "already_installed"}:
			raise MarketplaceUnavailableError("Press reply carried an unexpected installation status.")
		raw_job = reply.get("job")
		job_name = raw_job if isinstance(raw_job, str) and raw_job else None
		return {
			"action": "install_app",
			"site": current_site,
			"app": cleaned_app,
			"plan": reported_plan,
			"preview": False,
			"status": install_status,
			"job": job_name,
		}


class FrappeMarketplaceController:
	"""Adapts `MarketplaceService` to Frappe permission, validation and 503 exceptions."""

	def __init__(self, service: MarketplaceService) -> None:
		if service is None:
			raise MissingServiceError("FrappeMarketplaceController requires a MarketplaceService.")
		self._service = service

	def check_permission(self) -> None:
		try:
			self._service.check_permission()
		except MarketplaceAccessDeniedError as denial:
			raise frappe.PermissionError(
				frappe._(
					"Only a company administrator may manage marketplace applications.",
					context=TRANSLATION_CONTEXT,
				)
			) from denial

	def list_apps(self, *, limit: object = DEFAULT_LIMIT) -> list[dict[str, object]]:
		return self._execute(lambda: self._service.list_apps(limit=limit))

	def get_app_plans(self, *, app: object, limit: object = DEFAULT_LIMIT) -> list[dict[str, object]]:
		return self._execute(lambda: self._service.get_app_plans(app=app, limit=limit))

	def install_app(
		self,
		*,
		app: object,
		plan: object = None,
		confirm: object = False,
	) -> dict[str, object]:
		return self._execute(lambda: self._service.install_app(app=app, plan=plan, confirm=confirm))

	@staticmethod
	def _execute(operation: Callable[[], Any]) -> Any:
		try:
			return operation()
		except MarketplaceAccessDeniedError as denial:
			raise frappe.PermissionError(
				frappe._(
					"Only a company administrator may manage marketplace applications.",
					context=TRANSLATION_CONTEXT,
				)
			) from denial
		except MarketplaceRequestError as invalid:
			frappe.throw(
				frappe._(invalid.message_key, context=TRANSLATION_CONTEXT),
				frappe.ValidationError,
			)
		except MarketplaceUnavailableError as unavailable:
			raise MarketplaceServiceUnavailableError(
				frappe._(
					"The marketplace service is temporarily unavailable.",
					context=TRANSLATION_CONTEXT,
				)
			) from unavailable


def marketplace_service(
	*,
	user_reader: Callable[[], str] | None = None,
	press_client: PressMarketplaceClient | None = None,
) -> MarketplaceService:
	"""Compose the production `MarketplaceService` for the active tenant site."""
	return MarketplaceService(
		site_context=FrappeMarketplaceSiteContext(user_reader=user_reader),
		authorizer=FrappeMarketplaceAuthorizer(),
		press_client=press_client or PressMcpMarketplaceGateway(),
	)


def marketplace_controller(
	*,
	user_reader: Callable[[], str] | None = None,
	press_client: PressMarketplaceClient | None = None,
) -> FrappeMarketplaceController:
	"""Compose the Frappe controller wrapping the production `MarketplaceService`."""
	return FrappeMarketplaceController(
		marketplace_service(user_reader=user_reader, press_client=press_client)
	)
