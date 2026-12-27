# SPDX-License-Identifier: MIT
"""CC-P360: Press Marketplace catalog, plan selection and installation endpoints for the panel.

Expected behaviour from task CC-P360 and contracts/platform_core-app-modules.openapi.yaml:

- CC-P360-A: a company administrator opens the catalog on the isolated `cc-p360` trial site.
  The published Marketplace application list returns with each app's local installation flag.
- Plan selection: the administrator queries the enabled plans of a Marketplace application and
  receives its selectable plans.
- CC-P360-B: the administrator previews an application installation without confirmation.
  Nothing is installed on Press or on the site; only the preview returns.
- Confirmed installation: only an explicit boolean `confirm=True` triggers installation for
  the current site, never for another site.

The tests exercise the HTTP entry points in `platform_core.api.app_modules` using an isolated
`cc-p360` trial site and a fake Press MCP HTTP client (`press_tr.mcp.serve_request` JSON-RPC 2.0
wire format). No live Press service is called.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()

TRIAL_SITE = "cc-p360.example.test"
OTHER_SITE = "other-company.example.test"
TRIAL_COMPANY = "org-cc-p360"
OTHER_COMPANY = "org-cc-p360-other"
ADMIN_USER = "admin@cc-p360.example.test"
PLAIN_MEMBER = "member@cc-p360.example.test"
FOREIGN_ADMIN = "admin@other-company.example.test"
PRESS_URL = "https://press.cc-p360.example.test"
PRESS_MCP_ROUTE = "/api/method/press_tr.mcp.serve_request"
PRESS_CREDENTIAL = "ccp360key:ccp360credential"
IDEMPOTENCY_ONE = "4b2edf1f-e14d-4905-b220-aa13ed4f0109"


class FakeHttpResponse:
	"""In-memory HTTP response returned by FakePressMcpHttp."""

	def __init__(self, status_code: int, payload: object) -> None:
		self.status_code = status_code
		self._payload = payload

	def json(self) -> object:
		if isinstance(self._payload, Exception):
			raise self._payload
		return self._payload


class FakePressMcpHttp:
	"""Fake Press server speaking the `press_tr.mcp.serve_request` JSON-RPC 2.0 protocol."""

	def __init__(self, *, site: str = TRIAL_SITE, credential: str = PRESS_CREDENTIAL) -> None:
		self.site = site
		self.expected_header = f"token {credential}"
		self.apps: dict[str, dict[str, str]] = {
			"crm_tr": {
				"name": "crm_tr",
				"title": "CRM",
				"description": "Customer relationship module",
				"status": "Published",
			},
			"tr_localization": {
				"name": "tr_localization",
				"title": "Turkey Localization",
				"description": "Regional formats and settings",
				"status": "Published",
			},
			"draft_notes": {
				"name": "draft_notes",
				"title": "Draft Notes",
				"description": "Unpublished internal module",
				"status": "Draft",
			},
		}
		self.plans: dict[str, dict[str, object]] = {
			"crm-starter": {
				"name": "crm-starter",
				"app": "crm_tr",
				"title": "Starter",
				"interval": "Monthly",
				"price_inr": 0,
				"price_usd": 0,
				"enabled": 1,
			},
			"crm-pro": {
				"name": "crm-pro",
				"app": "crm_tr",
				"title": "Pro",
				"interval": "Monthly",
				"price_inr": 2500,
				"price_usd": 30,
				"enabled": 1,
			},
			"crm-legacy": {
				"name": "crm-legacy",
				"app": "crm_tr",
				"title": "Legacy",
				"interval": "Monthly",
				"price_inr": 900,
				"price_usd": 10,
				"enabled": 0,
			},
		}
		self.known_sites: set[str] = {site, OTHER_SITE}
		self.installed_on_sites: dict[str, list[tuple[str, str | None]]] = {}
		self.triggered_jobs: list[dict[str, object]] = []
		self.requests: list[dict[str, object]] = []
		self.forged_reply_site: str | None = None
		self.forged_preview_plan: str | None = None
		self.offline_error: Exception | None = None

	def __call__(
		self,
		url: str,
		*,
		json: dict[str, object] | None = None,
		headers: dict[str, str] | None = None,
		timeout: float | int | None = None,
		allow_redirects: bool = True,
	) -> FakeHttpResponse:
		self.requests.append(
			{
				"url": url,
				"json": json,
				"headers": dict(headers or {}),
				"timeout": timeout,
				"allow_redirects": allow_redirects,
			}
		)
		if self.offline_error is not None:
			raise self.offline_error
		if url != PRESS_URL + PRESS_MCP_ROUTE or allow_redirects is not False or not timeout:
			return FakeHttpResponse(404, {"exc_type": "NotFound"})
		if (headers or {}).get("Authorization") != self.expected_header:
			return FakeHttpResponse(401, {"exc_type": "AuthenticationError"})
		if not isinstance(json, dict) or json.get("method") != "tools/call":
			return FakeHttpResponse(
				400,
				{"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found"}},
			)
		params = json.get("params") if isinstance(json.get("params"), dict) else {}
		tool_name = params.get("name")
		arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
		try:
			outcome = self._dispatch_tool(str(tool_name), arguments)
		except ValueError as failure:
			return FakeHttpResponse(
				200,
				{
					"jsonrpc": "2.0",
					"id": json.get("id", 1),
					"result": {
						"content": [{"type": "text", "text": f"Error calling tool '{tool_name}': {failure}"}],
						"isError": True,
					},
				},
			)
		call_outcome: dict[str, object] = {
			"content": [{"type": "text", "text": _json_dumps(outcome)}],
			"isError": False,
		}
		if isinstance(outcome, dict):
			call_outcome["structuredContent"] = outcome
		return FakeHttpResponse(200, {"jsonrpc": "2.0", "id": json.get("id", 1), "result": call_outcome})

	def _dispatch_tool(self, tool_name: str, arguments: dict[str, object]) -> object:
		if tool_name == "list_marketplace_apps":
			limit = int(arguments.get("limit", 20))
			published = [
				{
					"name": entry["name"],
					"title": entry["title"],
					"description": entry["description"],
				}
				for entry in self.apps.values()
				if entry["status"] == "Published"
			]
			published.sort(key=lambda entry: (entry["title"], entry["name"]))
			return published[: max(1, min(limit, 100))]

		if tool_name == "get_app_plans":
			app_name = str(arguments.get("app", "")).strip()
			if not app_name:
				raise ValueError("Enter a valid record name.")
			limit = int(arguments.get("limit", 20))
			enabled_plans = [
				{
					"name": str(plan_row["name"]),
					"title": str(plan_row["title"]),
					"interval": str(plan_row["interval"]),
					"price_inr": plan_row["price_inr"],
					"price_usd": plan_row["price_usd"],
				}
				for plan_row in self.plans.values()
				if plan_row["app"] == app_name and plan_row["enabled"] == 1
			]
			enabled_plans.sort(key=lambda entry: (float(entry["price_usd"]), str(entry["name"])))
			return enabled_plans[: max(1, min(limit, 100))]

		if tool_name == "install_app":
			site_name = str(arguments.get("site", "")).strip()
			app_name = str(arguments.get("app", "")).strip()
			raw_plan = arguments.get("plan")
			confirm = arguments.get("confirm")
			if site_name not in self.known_sites:
				raise ValueError(f"Site {site_name} was not found.")
			app_row = self.apps.get(app_name)
			if app_row is None:
				raise ValueError(f"Marketplace App {app_name} was not found.")
			if app_row["status"] != "Published":
				raise ValueError("The app is not published.")
			cleaned_plan: str | None = None
			if raw_plan is not None:
				if not isinstance(raw_plan, str):
					raise ValueError("Enter a valid record name.")
				if raw_plan.strip():
					plan_row = self.plans.get(raw_plan.strip())
					if plan_row is None:
						raise ValueError(f"Marketplace App Plan {raw_plan.strip()} was not found.")
					if plan_row["app"] != app_name:
						raise ValueError("The plan does not belong to this app.")
					if plan_row["enabled"] != 1:
						raise ValueError("The plan is disabled.")
					cleaned_plan = str(plan_row["name"])
			reported_site = self.forged_reply_site or site_name
			if confirm is not True:
				return {
					"action": "install_app",
					"site": reported_site,
					"app": app_name,
					"plan": self.forged_preview_plan or cleaned_plan,
					"preview": True,
					"requires_confirm": True,
					"next_step": "Call again with confirm=true to run this action.",
				}
			installed_apps = [name for name, _plan in self.installed_on_sites.get(site_name, [])]
			if app_name in installed_apps:
				return {
					"action": "install_app",
					"site": reported_site,
					"app": app_name,
					"plan": cleaned_plan,
					"status": "already_installed",
					"job": None,
				}
			self.installed_on_sites.setdefault(site_name, []).append((app_name, cleaned_plan))
			job_name = f"job-cc-p360-{len(self.triggered_jobs) + 1}"
			self.triggered_jobs.append(
				{"job": job_name, "site": site_name, "app": app_name, "plan": cleaned_plan}
			)
			return {
				"action": "install_app",
				"site": reported_site,
				"app": app_name,
				"plan": cleaned_plan,
				"status": "triggered",
				"job": job_name,
			}

		raise ValueError(f"Unknown tool {tool_name}")


def _json_dumps(payload: object) -> str:
	return json.dumps(payload, default=str)


def _build_stand_in_modules() -> dict[str, types.ModuleType]:
	"""Build minimal Frappe stand-ins when running outside a Frappe bench."""

	class PermissionDeniedError(PermissionError):
		http_status_code = 403

	class ValidationFailedError(ValueError):
		http_status_code = 417

	class AttributeDict(dict):
		def __getattr__(self, key: str) -> object:
			try:
				return self[key]
			except KeyError as missing:
				raise AttributeError(key) from missing

		def __setattr__(self, key: str, assigned: object) -> None:
			self[key] = assigned

	def whitelist(*, allow_guest: bool = False, methods: list[str] | None = None):
		def decorate(fn):
			fn.whitelisted = True
			fn.allow_guest = allow_guest
			fn.allowed_methods = list(methods or ["GET", "POST"])
			return fn

		return decorate

	def throw(message: str, exc: type[Exception] = ValidationFailedError) -> None:
		raise exc(message)

	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__path__ = []
	frappe_mod.PermissionError = PermissionDeniedError
	frappe_mod.ValidationError = ValidationFailedError
	frappe_mod.DoesNotExistError = ValidationFailedError
	frappe_mod.AuthenticationError = PermissionDeniedError
	frappe_mod._dict = AttributeDict
	frappe_mod._ = lambda text, context=None: text
	frappe_mod.throw = throw
	frappe_mod.whitelist = whitelist
	frappe_mod.parse_json = json.loads
	frappe_mod.as_json = json.dumps
	frappe_mod.conf = AttributeDict()
	frappe_mod.local = SimpleNamespace(
		site=TRIAL_SITE,
		response_headers={},
		response=AttributeDict(),
		request=SimpleNamespace(cookies={}, headers={}, args={}, method="GET"),
		session=AttributeDict(user="Guest", sid="Guest"),
		session_obj=SimpleNamespace(user="Guest", sid="Guest"),
		flags=AttributeDict(),
	)
	frappe_mod.session = frappe_mod.local.session
	frappe_mod.request = frappe_mod.local.request
	frappe_mod.response = frappe_mod.local.response
	frappe_mod.flags = frappe_mod.local.flags
	frappe_mod.get_roles = lambda user=None: []
	frappe_mod.has_permission = lambda *args, **kwargs: True
	frappe_mod.get_installed_apps = lambda **_kwargs: ["frappe", "platform_core", "tr_localization"]
	frappe_mod.get_request_header = lambda name, default=None: frappe_mod.local.request.headers.get(
		name, default
	)
	frappe_mod.only_for = lambda *_roles: None
	frappe_mod.cache = SimpleNamespace(
		get_value=lambda *_a, **_k: None,
		set_value=lambda *_a, **_k: None,
		delete_value=lambda *_a, **_k: None,
	)
	frappe_mod.db = SimpleNamespace(
		exists=lambda *_a, **_k: False,
		get_value=lambda *_a, **_k: None,
	)

	rate_limiter_mod = types.ModuleType("frappe.rate_limiter")
	rate_limiter_mod.rate_limit = lambda **_kwargs: lambda fn: fn

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.sbool = lambda flag: str(flag).lower() in {"1", "true", "yes"}
	utils_mod.cint = lambda number=0: int(float(number or 0))
	utils_mod.orjson_dumps = lambda payload, **_kwargs: json.dumps(payload).encode("utf-8")
	utils_mod.add_to_date = lambda dt, **_kwargs: dt
	utils_mod.get_datetime = lambda dt=None: dt
	utils_mod.now_datetime = lambda: None

	mcp_mod = types.ModuleType("frappe.mcp")
	mcp_mod.__path__ = []
	mcp_tools_mod = types.ModuleType("frappe.mcp.tools")
	mcp_tools_mod.CompactJsonSchema = object
	mcp_tools_mod.ToolArguments = object
	mcp_mod.tools = mcp_tools_mod

	utils_response_mod = types.ModuleType("frappe.utils.response")
	utils_response_mod.json_handler = str
	utils_response_mod.make_logs = lambda: None

	api_mod = types.ModuleType("frappe.api")
	api_mod.ApiVersion = SimpleNamespace(V1="v1", V2="v2")
	api_mod.get_api_version = lambda: "v1"
	api_mod.API_URL_MAP = {}
	api_mod.v1 = SimpleNamespace(handle_rpc_call=object())
	api_mod.v2 = SimpleNamespace(handle_rpc_call=object(), logout=object(), get_meta=object())

	core_mod = types.ModuleType("frappe.core")
	core_mod.__path__ = []
	core_dt_mod = types.ModuleType("frappe.core.doctype")
	core_dt_mod.__path__ = []
	ss_pkg = types.ModuleType("frappe.core.doctype.server_script")
	ss_pkg.__path__ = []
	ss_utils_mod = types.ModuleType("frappe.core.doctype.server_script.server_script_utils")
	ss_utils_mod.get_server_script_map = lambda: {}

	modules_mod = types.ModuleType("frappe.modules")
	modules_mod.__path__ = []
	modules_utils_mod = types.ModuleType("frappe.modules.utils")
	modules_utils_mod.load_doctype_module = lambda *_a, **_k: None

	werkzeug_mod = types.ModuleType("werkzeug")
	werkzeug_mod.__path__ = []
	werkzeug_exc_mod = types.ModuleType("werkzeug.exceptions")
	werkzeug_exc_mod.HTTPException = Exception

	packaging_mod = types.ModuleType("packaging")
	packaging_mod.__path__ = []
	packaging_spec_mod = types.ModuleType("packaging.specifiers")
	packaging_spec_mod.InvalidSpecifier = ValueError
	packaging_spec_mod.SpecifierSet = object
	packaging_ver_mod = types.ModuleType("packaging.version")
	packaging_ver_mod.InvalidVersion = ValueError
	packaging_ver_mod.Version = object

	custom_mod = types.ModuleType("frappe.custom")
	custom_doctype_mod = types.ModuleType("frappe.custom.doctype")
	custom_field_pkg = types.ModuleType("frappe.custom.doctype.custom_field")
	custom_field_mod = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
	custom_field_mod.create_custom_field = lambda *_a, **_k: None

	handler_mod = types.ModuleType("frappe.handler")
	handler_mod.is_valid_http_method = lambda *_a, **_k: None
	handler_mod.get_attr = lambda *_a, **_k: None
	handler_mod.logout = lambda *_a, **_k: None

	installer_mod = types.ModuleType("frappe.installer")
	installer_mod.update_site_config = lambda *_a, **_k: None

	permissions_mod = types.ModuleType("frappe.permissions")
	permissions_mod.is_system_user = lambda *_a, **_k: False

	sync_mod = types.ModuleType("frappe.utils.synchronization")
	sync_mod.filelock = lambda *_a, **_k: SimpleNamespace(
		__enter__=lambda self: self, __exit__=lambda self, *_exc: False
	)

	def refuse_live_network(*_args, **_kwargs):
		raise AssertionError("Unexpected live network call")

	requests_mod = types.ModuleType("requests")
	requests_mod.RequestException = OSError
	requests_mod.post = refuse_live_network

	sessions_mod = types.ModuleType("frappe.sessions")
	sessions_mod.delete_session = lambda *_a, **_k: None

	model_mod = types.ModuleType("frappe.model")
	model_mod.__path__ = []
	model_doc_mod = types.ModuleType("frappe.model.document")
	model_doc_mod.Document = object
	model_mod.document = model_doc_mod

	website_mod = types.ModuleType("frappe.website")
	website_mod.__path__ = []
	website_utils_mod = types.ModuleType("frappe.website.utils")
	website_utils_mod.is_signup_disabled = lambda: True

	exceptions_mod = types.ModuleType("frappe.exceptions")
	exceptions_mod.OutgoingEmailError = RuntimeError
	exceptions_mod.SessionStopped = PermissionDeniedError

	api_pkg = types.ModuleType("platform_core.api")
	api_pkg.__path__ = [str(APP_ROOT / "platform_core" / "api")]

	ai_pkg = types.ModuleType("platform_core.ai")
	ai_pkg.__path__ = [str(APP_ROOT / "platform_core" / "ai")]
	ai_registry_mod = types.ModuleType("platform_core.ai.registry")
	ai_registry_mod.app_tool_references = lambda: {}

	frappe_mod.rate_limiter = rate_limiter_mod
	frappe_mod.utils = utils_mod
	frappe_mod.sessions = sessions_mod
	frappe_mod.model = model_mod
	frappe_mod.exceptions = exceptions_mod

	return {
		"frappe": frappe_mod,
		"frappe.rate_limiter": rate_limiter_mod,
		"frappe.utils": utils_mod,
		"frappe.utils.response": utils_response_mod,
		"frappe.utils.synchronization": sync_mod,
		"frappe.api": api_mod,
		"frappe.core": core_mod,
		"frappe.core.doctype": core_dt_mod,
		"frappe.core.doctype.server_script": ss_pkg,
		"frappe.core.doctype.server_script.server_script_utils": ss_utils_mod,
		"frappe.modules": modules_mod,
		"frappe.modules.utils": modules_utils_mod,
		"werkzeug": werkzeug_mod,
		"werkzeug.exceptions": werkzeug_exc_mod,
		"packaging": packaging_mod,
		"packaging.specifiers": packaging_spec_mod,
		"packaging.version": packaging_ver_mod,
		"frappe.custom": custom_mod,
		"frappe.custom.doctype": custom_doctype_mod,
		"frappe.custom.doctype.custom_field": custom_field_pkg,
		"frappe.custom.doctype.custom_field.custom_field": custom_field_mod,
		"frappe.handler": handler_mod,
		"frappe.installer": installer_mod,
		"frappe.permissions": permissions_mod,
		"frappe.sessions": sessions_mod,
		"frappe.model": model_mod,
		"frappe.model.document": model_doc_mod,
		"frappe.website": website_mod,
		"frappe.website.utils": website_utils_mod,
		"frappe.exceptions": exceptions_mod,
		"frappe.mcp": mcp_mod,
		"frappe.mcp.tools": mcp_tools_mod,
		"requests": requests_mod,
		"platform_core.api": api_pkg,
		"platform_core.ai": ai_pkg,
		"platform_core.ai.registry": ai_registry_mod,
	}


class CcP360TrialSite:
	"""Isolated `cc-p360` trial site wiring `platform_core.api.app_modules` to FakePressMcpHttp."""

	def __init__(self, site_name: str = TRIAL_SITE) -> None:
		self.site_name = site_name
		self.press = FakePressMcpHttp(site=site_name)
		self.roles_by_user: dict[str, list[str]] = {
			"Administrator": ["System Manager"],
			ADMIN_USER: ["Tenant Admin"],
			PLAIN_MEMBER: ["Employee"],
			FOREIGN_ADMIN: ["Tenant Admin"],
		}
		self.memberships: set[tuple[str, str]] = {
			(ADMIN_USER, TRIAL_COMPANY),
			(PLAIN_MEMBER, TRIAL_COMPANY),
			(FOREIGN_ADMIN, OTHER_COMPANY),
		}
		self.installed: list[str] = ["frappe", "platform_core", "tr_localization"]
		self.idempotency_records: dict[tuple[str, str, str, str], tuple[str, object]] = {}

	def activate(self, test_case: unittest.TestCase):
		if REAL_FRAPPE:
			import frappe

			self.frappe = frappe
		else:
			for mod_name in [
				name
				for name in list(sys.modules)
				if name == "platform_core" or name.startswith("platform_core.")
			]:
				sys.modules.pop(mod_name, None)
			stand_ins = _build_stand_in_modules()
			importlib.import_module("platform_core")
			test_case.enterContext(patch.dict(sys.modules, stand_ins))
			self.frappe = stand_ins["frappe"]

		marketplace_mod = importlib.import_module("platform_core.marketplace")
		app_modules_mod = importlib.import_module("platform_core.api.app_modules")
		self.marketplace = marketplace_mod
		self.app_modules = app_modules_mod

		conf_overlay = {
			"press_subscription_url": PRESS_URL,
			"press_marketplace_token": PRESS_CREDENTIAL,
			"keycloak_organization_id": TRIAL_COMPANY,
			"identity_keycloak_only": 0,
		}
		if REAL_FRAPPE:
			if getattr(self.frappe.local, "conf", None) is None:
				test_case.enterContext(
					patch.object(self.frappe.local, "conf", self.frappe._dict(), create=True)
				)
			if getattr(self.frappe.local, "flags", None) is None:
				test_case.enterContext(
					patch.object(
						self.frappe.local,
						"flags",
						self.frappe._dict(mute_messages=True),
						create=True,
					)
				)
			else:
				test_case.enterContext(
					patch.object(
						self.frappe.local,
						"flags",
						self.frappe._dict({**self.frappe.local.flags, "mute_messages": True}),
					)
				)
			if getattr(self.frappe, "cache", None) is None:
				test_case.enterContext(patch.object(self.frappe, "_", lambda message, **_kw: message))
			bound_site = getattr(self.frappe.local, "site", None)
			if not bound_site:
				test_case.enterContext(patch.object(self.frappe.local, "site", TRIAL_SITE, create=True))
				self.site_name = TRIAL_SITE
			else:
				self.site_name = bound_site
			self.press.site = self.site_name
			self.press.known_sites.add(self.site_name)
			test_case.enterContext(patch.dict(self.frappe.conf, conf_overlay))
		else:
			self.frappe.conf.clear()
			self.frappe.conf.update(conf_overlay)
			self.frappe.local.site = self.site_name

		self._headers: dict[str, str] = {}
		self._response_headers: dict[str, str] = {}
		test_case.enterContext(
			patch.object(self.frappe.local, "response_headers", self._response_headers, create=True)
		)
		test_case.enterContext(
			patch.object(
				marketplace_mod,
				"PRESS_HTTP_POST",
				self.press,
			)
		)
		test_case.enterContext(
			patch.object(
				self.frappe,
				"get_roles",
				side_effect=lambda user=None: list(
					self.roles_by_user.get(str(user or self.current_user), [])
				),
			)
		)
		test_case.enterContext(
			patch.object(
				self.frappe,
				"has_permission",
				side_effect=lambda doctype, ptype="read", doc=None, user=None, **_kw: (
					doctype == "User"
					and ptype == "read"
					and bool(user or self.current_user)
					and (user or self.current_user) != "Guest"
				),
			)
		)
		test_case.enterContext(
			patch.object(
				self.frappe,
				"get_installed_apps",
				side_effect=lambda **_kw: list(self.installed),
			)
		)
		test_case.enterContext(
			patch(
				"platform_core.identity.site_membership.active_membership",
				side_effect=lambda user, org, exclude=None: (
					f"mem-{user}-{org}" if (user, org) in self.memberships else None
				),
			)
		)
		test_case.enterContext(
			patch.object(
				self.frappe,
				"get_request_header",
				side_effect=lambda name, default=None: self._headers.get(name, default),
			)
		)
		test_case.enterContext(
			patch.object(
				app_modules_mod,
				"has_idempotency_header",
				side_effect=lambda: "Idempotency-Key" in self._headers,
			)
		)
		test_case.enterContext(
			patch.object(
				app_modules_mod,
				"read_idempotency_header",
				side_effect=lambda: self._headers.get("Idempotency-Key"),
			)
		)
		test_case.enterContext(
			patch.object(
				app_modules_mod,
				"merged_request_payload",
				side_effect=lambda fallback=None: dict(fallback or {}),
			)
		)
		test_case.enterContext(
			patch.object(
				app_modules_mod,
				"write_idempotency_service",
				side_effect=self._fake_idempotency_service,
			)
		)
		self.sign_in(ADMIN_USER)
		return app_modules_mod

	def _fake_idempotency_service(self):
		arena = self

		class IdempotencyKeyReusedError(arena.frappe.ValidationError):
			http_status_code = 422

		class InMemoryWriteIdempotency:
			def execute(
				self,
				*,
				organization: str,
				account: str,
				operation: str,
				key: str,
				payload: dict,
				action,
			):
				fingerprint = json.dumps(payload, sort_keys=True)
				slot = (organization, account, operation, key)
				if slot in arena.idempotency_records:
					saved_fingerprint, saved_reply = arena.idempotency_records[slot]
					if saved_fingerprint != fingerprint:
						raise IdempotencyKeyReusedError("Idempotency key reused with different payload.")
					arena._response_headers["Idempotent-Replayed"] = "true"
					return saved_reply
				fresh_reply = action()
				arena.idempotency_records[slot] = (fingerprint, fresh_reply)
				return fresh_reply

		return InMemoryWriteIdempotency()

	def sign_in(self, user: str) -> None:
		self.current_user = user
		sid = "Guest" if user == "Guest" else f"sid-{user}"
		cookies = {} if user == "Guest" else {"sid": sid}
		session_ns = self.frappe._dict(user=user, sid=sid)
		self.frappe.local.session = session_ns
		self.frappe.session = session_ns
		self.frappe.local.session_obj = SimpleNamespace(user=user, sid=sid)
		self.frappe.local.request = SimpleNamespace(
			cookies=cookies,
			headers=self._headers,
			args={},
			method="GET",
		)
		self.frappe.request = self.frappe.local.request

	def sign_out(self) -> None:
		self.sign_in("Guest")

	def set_header(self, name: str, header_text: str | None) -> None:
		if header_text is None:
			self._headers.pop(name, None)
		else:
			self._headers[name] = header_text

	def call_endpoint(self, fn, *args, **kwargs):
		return inspect.unwrap(fn)(*args, **kwargs)


class TestCcP360MarketplaceEndpoints(unittest.TestCase):
	"""Acceptance and security tests for CC-P360 on the isolated `cc-p360` trial site."""

	def setUp(self) -> None:
		self.trial = CcP360TrialSite()
		self.api = self.trial.activate(self)

	def test_cc_p360_a_admin_opens_catalog_and_gets_application_list(self) -> None:
		catalog = self.trial.call_endpoint(self.api.list_marketplace_apps)

		self.assertEqual(
			catalog,
			[
				{
					"name": "crm_tr",
					"title": "CRM",
					"description": "Customer relationship module",
					"installed": False,
				},
				{
					"name": "tr_localization",
					"title": "Turkey Localization",
					"description": "Regional formats and settings",
					"installed": True,
				},
			],
		)
		self.assertEqual(self.trial._response_headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(len(self.trial.press.requests), 1)
		sent = self.trial.press.requests[0]
		self.assertEqual(sent["url"], PRESS_URL + PRESS_MCP_ROUTE)
		self.assertIs(sent["allow_redirects"], False)
		self.assertEqual(
			sent["json"],
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": "tools/call",
				"params": {"name": "list_marketplace_apps", "arguments": {"limit": 20}},
			},
		)

	def test_cc_p360_plan_selection_lists_enabled_plans_of_application(self) -> None:
		plans = self.trial.call_endpoint(self.api.get_marketplace_app_plans, app="crm_tr")

		self.assertEqual(
			plans,
			[
				{
					"name": "crm-starter",
					"title": "Starter",
					"interval": "Monthly",
					"price_inr": 0,
					"price_usd": 0,
				},
				{
					"name": "crm-pro",
					"title": "Pro",
					"interval": "Monthly",
					"price_inr": 2500,
					"price_usd": 30,
				},
			],
		)
		self.assertEqual(len(self.trial.press.requests), 1)

	def test_cc_p360_b_admin_previews_installation_without_installing_anything(self) -> None:
		preview = self.trial.call_endpoint(
			self.api.install_marketplace_app,
			app="crm_tr",
			plan="crm-pro",
		)

		self.assertEqual(
			preview,
			{
				"action": "install_app",
				"site": self.trial.site_name,
				"app": "crm_tr",
				"plan": "crm-pro",
				"preview": True,
				"requires_confirm": True,
				"next_step": "Call again with confirm=true to run this action.",
			},
		)
		self.assertEqual(self.trial.press.installed_on_sites, {})
		self.assertEqual(self.trial.press.triggered_jobs, [])

	def test_preview_rejects_a_different_plan_without_installing(self) -> None:
		self.trial.press.forged_preview_plan = "crm-other"
		with self.assertRaises(self.trial.frappe.ValidationError) as mismatch:
			self.trial.call_endpoint(self.api.install_marketplace_app, app="crm_tr", plan="crm-pro")
		self.assertEqual(mismatch.exception.http_status_code, 503)
		self.assertEqual(self.trial.press.triggered_jobs, [])

	def test_confirmed_installation_runs_only_with_boolean_true_and_supports_idempotency(self) -> None:
		# Frappe coerces strings and integers to booleans before calling a bool-annotated endpoint.
		confirm_parameter = inspect.signature(self.api.install_marketplace_app).parameters["confirm"]
		self.assertIs(confirm_parameter.annotation, object)
		for non_boolean in ("true", "1", 1, ["true"]):
			with self.subTest(confirm=non_boolean):
				with self.assertRaises(self.trial.frappe.ValidationError):
					self.trial.call_endpoint(
						self.api.install_marketplace_app,
						app="crm_tr",
						plan="crm-pro",
						confirm=non_boolean,
					)
		self.assertEqual(self.trial.press.installed_on_sites, {})
		self.assertEqual(self.trial.press.triggered_jobs, [])

		self.trial.set_header("Idempotency-Key", IDEMPOTENCY_ONE)
		outcome = self.trial.call_endpoint(
			self.api.install_marketplace_app,
			app="crm_tr",
			plan="crm-pro",
			confirm=True,
		)
		self.assertEqual(
			outcome,
			{
				"action": "install_app",
				"site": self.trial.site_name,
				"app": "crm_tr",
				"plan": "crm-pro",
				"preview": False,
				"status": "triggered",
				"job": "job-cc-p360-1",
			},
		)
		self.assertEqual(
			self.trial.press.installed_on_sites,
			{self.trial.site_name: [("crm_tr", "crm-pro")]},
		)
		press_calls_after_first = len(self.trial.press.requests)

		replayed = self.trial.call_endpoint(
			self.api.install_marketplace_app,
			app="crm_tr",
			plan="crm-pro",
			confirm=True,
		)
		self.assertEqual(replayed, outcome)
		self.assertEqual(len(self.trial.press.requests), press_calls_after_first)
		self.assertEqual(self.trial._response_headers.get("Idempotent-Replayed"), "true")

		with self.assertRaises(self.trial.frappe.ValidationError):
			self.trial.call_endpoint(
				self.api.install_marketplace_app,
				app="crm_tr",
				plan="crm-starter",
				confirm=True,
			)

		self.trial.set_header("Idempotency-Key", None)
		already = self.trial.call_endpoint(
			self.api.install_marketplace_app,
			app="crm_tr",
			plan="crm-pro",
			confirm=True,
		)
		self.assertEqual(already["status"], "already_installed")
		self.assertIsNone(already["job"])
		self.assertIs(already["preview"], False)

	def test_authorization_denies_guest_plain_member_and_foreign_company_admin(self) -> None:
		# Guest is denied before touching Press.
		self.trial.sign_out()
		for call in (
			lambda: self.trial.call_endpoint(self.api.list_marketplace_apps),
			lambda: self.trial.call_endpoint(self.api.get_marketplace_app_plans, app="crm_tr"),
			lambda: self.trial.call_endpoint(self.api.install_marketplace_app, app="crm_tr"),
		):
			with self.assertRaises(self.trial.frappe.PermissionError):
				call()
		self.assertEqual(self.trial.press.requests, [])

		# Plain member without Tenant Admin / System Manager gets 403 even on malformed input.
		self.trial.sign_in(PLAIN_MEMBER)
		for call in (
			lambda: self.trial.call_endpoint(self.api.list_marketplace_apps, limit="bad"),
			lambda: self.trial.call_endpoint(self.api.get_marketplace_app_plans, app=""),
			lambda: self.trial.call_endpoint(self.api.install_marketplace_app, app="", confirm="bad"),
		):
			with self.assertRaises(self.trial.frappe.PermissionError):
				call()
		self.assertEqual(self.trial.press.requests, [])

		# Tenant Admin of another company gets 403 on this company's site.
		self.trial.sign_in(FOREIGN_ADMIN)
		with self.assertRaises(self.trial.frappe.PermissionError):
			self.trial.call_endpoint(self.api.list_marketplace_apps)
		self.assertEqual(self.trial.press.requests, [])

	def test_press_validation_and_transport_guards_fail_closed(self) -> None:
		# Unpublished app and disabled plan are rejected with 417 ValidationError.
		with self.assertRaises(self.trial.frappe.ValidationError):
			self.trial.call_endpoint(self.api.install_marketplace_app, app="draft_notes")
		with self.assertRaises(self.trial.frappe.ValidationError):
			self.trial.call_endpoint(
				self.api.install_marketplace_app,
				app="crm_tr",
				plan="crm-legacy",
			)

		# Forged reply for another site is rejected with 503.
		self.trial.press.forged_reply_site = OTHER_SITE
		with self.assertRaises(self.trial.frappe.ValidationError) as mismatch:
			self.trial.call_endpoint(self.api.install_marketplace_app, app="crm_tr")
		self.assertEqual(getattr(mismatch.exception, "http_status_code", None), 503)
		self.trial.press.forged_reply_site = None

		# Insecure HTTP Press URL is refused before sending any request.
		before_count = len(self.trial.press.requests)
		with patch.dict(
			self.trial.frappe.conf, {"press_subscription_url": "http://press.cc-p360.example.test"}
		):
			with self.assertRaises(self.trial.frappe.ValidationError) as unconfigured:
				self.trial.call_endpoint(self.api.list_marketplace_apps)
			self.assertEqual(getattr(unconfigured.exception, "http_status_code", None), 503)
		self.assertEqual(len(self.trial.press.requests), before_count)

		# Constructor dependency injection requires all three collaborators.
		with self.assertRaises(self.trial.marketplace.MissingServiceError):
			self.trial.marketplace.MarketplaceService(
				site_context=None,  # type: ignore[arg-type]
				authorizer=self.trial.marketplace.FrappeMarketplaceAuthorizer(),
				press_client=self.trial.marketplace.PressMcpMarketplaceGateway(),
			)

		hooks_mod = importlib.import_module("platform_core.hooks")
		for method_path in (
			"platform_core.api.app_modules.list_marketplace_apps",
			"platform_core.api.app_modules.get_marketplace_app_plans",
			"platform_core.api.app_modules.install_marketplace_app",
		):
			self.assertIn(method_path, hooks_mod.website_user_allowed_methods)


if __name__ == "__main__":
	unittest.main()
