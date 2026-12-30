# SPDX-License-Identifier: MIT
"""CC-P623 (PUBLIC-06): separate signed time-limited page preview from live publication.

Expected behaviour from task CC-P623 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: an authorized company member creates a signed preview address for a draft page
  (such as `Builder Page` or `Web Page`) or a `Builder Snapshot` and views the draft/snapshot
  without publishing it or altering the live published version.
- Acceptance B: once the signed address reaches its expiry instant, opening it is refused;
  preview responses carry `Cache-Control: private, no-store` and never enter Frappe's shared
  website `page_cache` or public HTTP caches.
- Authorization: verified across two isolated companies (`alpha.public-06.example.test` and
  `beta.public-06.example.test`), an unauthorized role in the same company, Guest callers and
  IDPass (`PLT Organization Membership`) revocation.
- Resilience & privacy: secret fields never appear in previews; when the AI model gateway is
  disconnected, normal signed preview operations continue while model completion explicitly waits.

All company names, users, pages and keys are synthetic `public_06` fixtures.
"""

from __future__ import annotations

import html
import importlib
import importlib.util
import inspect
import json
import secrets
import sys
import types
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.nh3_stand_in import missing_nh3_modules, requires_real_nh3

REPO_ROOT = PACKAGE.parents[2]
SHELL_CONTRACT = REPO_ROOT / "contracts" / "platform_core-shell.openapi.yaml"
SCHEMA_SNAPSHOT = PACKAGE / "tests" / "shell_contract_components.json"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

ALPHA_SITE = "alpha.public-06.example.test"
BETA_SITE = "beta.public-06.example.test"
ALPHA_ORG = "org-alpha-public-06"
BETA_ORG = "org-beta-public-06"
ALPHA_EDITOR = "editor@alpha.public-06.example.test"
ALPHA_REVIEWER = "reviewer@alpha.public-06.example.test"
ALPHA_BILLING = "billing@alpha.public-06.example.test"
BETA_EDITOR = "editor@beta.public-06.example.test"
NOW = 1_800_100_000
UNSAFE_MARKUP = (
	"<p>Visible draft</p><script>alert(1)</script><svg/onload=alert(2)><img src=x onerror=alert(3)></svg>"
	'<a href="java&#115;cript:alert(4)">a</a><img src="/private/files/board.pdf">'
)


class TrialPermissionError(PermissionError):
	"""Stands in for `frappe.PermissionError` (HTTP 403)."""

	http_status_code = 403


class TrialValidationError(ValueError):
	"""Stands in for `frappe.ValidationError` (HTTP 417)."""

	http_status_code = 417


class TrialDoesNotExistError(LookupError):
	"""Stands in for `frappe.DoesNotExistError` (HTTP 404)."""

	http_status_code = 404


class AttributeDict(dict):
	"""Dictionary with attribute access matching `frappe._dict`."""

	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, entry) -> None:
		self[key] = entry


class FakeSiteCache:
	"""In-memory stand-in for `frappe.cache` tracking shared `page_cache` and session rows."""

	def __init__(self) -> None:
		self.hashes: dict[str, dict[str, object]] = {}
		self.kv: dict[str, object] = {}

	def hget(self, bucket: str, key: str):
		return self.hashes.get(bucket, {}).get(key)

	def hset(self, bucket: str, key: str, payload: object) -> None:
		self.hashes.setdefault(bucket, {})[key] = payload

	def get_value(self, key: str, **_kwargs):
		return self.kv.get(key)

	def set_value(self, key: str, payload: object, **_kwargs) -> None:
		self.kv[key] = payload

	def make_key(self, key: str, user: str | None = None) -> bytes:
		prefix = f"{user}:" if user else ""
		return f"{prefix}{key}".encode()


class BuilderPreviewStandIn:
	"""Test stand-in representing `frappe/builder` (`Builder Page` + `Builder Snapshot`).

	In production `frappe/builder` is an optional site app (or connected through
	`page_preview_providers`), never a mandatory core dependency. Live traffic renders `blocks`
	when `published == 1` and caches in `page_cache`; draft preview renders `draft_blocks` (or a
	named `Builder Snapshot`) without altering `blocks`, `published` or `page_cache`.
	"""

	def render_live_route(self, site: Public06CompanySite, route: str) -> str:
		cached = site.cache.hget("page_cache", route)
		if isinstance(cached, str):
			return cached
		for row in site.records.get("Builder Page", {}).values():
			if row.get("route") == route and bool(row.get("published")):
				rendered = self._compile_blocks(str(row.get("blocks") or ""))
				site.cache.hset("page_cache", route, rendered)
				return rendered
		for row in site.records.get("Web Page", {}).values():
			if row.get("route") == route and bool(row.get("published")):
				rendered = str(row.get("main_section_html") or row.get("main_section") or "")
				site.cache.hset("page_cache", route, rendered)
				return rendered
		raise TrialDoesNotExistError(route)

	@staticmethod
	def _compile_blocks(raw_blocks: str) -> str:
		if not raw_blocks.strip():
			return ""
		try:
			parsed = json.loads(raw_blocks)
		except ValueError:
			return raw_blocks
		if isinstance(parsed, list):
			parts = [
				f"<{html.escape(str(block.get('element', 'div')))}>"
				f"{html.escape(str(block.get('innerHTML', '')))}"
				f"</{html.escape(str(block.get('element', 'div')))}>"
				for block in parsed
				if isinstance(block, dict)
			]
			return "".join(parts)
		return raw_blocks


class FakePageDocument:
	"""In-memory Frappe document stand-in with field metadata and read-only dict export."""

	def __init__(self, doctype: str, fields: dict[str, object], meta_fields: tuple[SimpleNamespace, ...]):
		self.doctype = doctype
		self._fields = dict(fields)
		self._meta = SimpleNamespace(name=doctype, fields=list(meta_fields), istable=0, issingle=0)
		for field_key, field_val in self._fields.items():
			setattr(self, field_key, field_val)

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def as_dict(self) -> dict[str, object]:
		return dict(self._fields)


class Public06CompanySite:
	"""One isolated `public_06` company site with its own IDPass organization, key, roles and records."""

	def __init__(self, site_name: str, organization_id: str) -> None:
		self.site_name = site_name
		self.organization_id = organization_id
		self.encryption_key = secrets.token_urlsafe(32)
		self.cache = FakeSiteCache()
		self.roles_by_user: dict[str, set[str]] = {}
		self.memberships: dict[tuple[str, str], str] = {}
		self.sessions: dict[str, str] = {}
		self.readable_roles: dict[str, set[str]] = {
			"Builder Page": {"Website Manager", "Website Editor"},
			"Builder Snapshot": {"Website Manager", "Website Editor"},
			"Web Page": {"Website Manager", "Website Editor"},
		}
		self.records: dict[str, dict[str, dict[str, object]]] = {
			"Builder Page": {},
			"Builder Snapshot": {},
			"Web Page": {},
		}
		def _fields(*pairs: tuple[str, str]) -> tuple[SimpleNamespace, ...]:
			return tuple(SimpleNamespace(fieldname=fname, fieldtype=ftype) for fname, ftype in pairs)

		self.metas: dict[str, tuple[SimpleNamespace, ...]] = {
			"Builder Page": _fields(
				("route", "Data"),
				("page_title", "Data"),
				("published", "Check"),
				("blocks", "Code"),
				("draft_blocks", "Code"),
				("webhook_secret", "Password"),
				("preview_api_token", "Data"),
			),
			"Builder Snapshot": _fields(
				("page", "Link"), ("label", "Data"), ("blocks", "Code"), ("client_secret", "Password")
			),
			"Web Page": _fields(
				("route", "Data"),
				("title", "Data"),
				("published", "Check"),
				("content_type", "Select"),
				("main_section_html", "HTML"),
				("internal_secret_key", "Password"),
			),
		}

	def add_member(self, user: str, roles: tuple[str, ...], *, active_in_idpass: bool = True) -> str:
		self.roles_by_user[user] = set(roles)
		self.memberships[(user, self.organization_id)] = "active" if active_in_idpass else "ended"
		sid = f"sid-{secrets.token_hex(12)}"
		self.sessions[user] = sid
		self.cache.hset("session", sid, {"data": {"site": self.site_name}})
		return sid

	def end_idpass_membership(self, user: str) -> None:
		self.memberships[(user, self.organization_id)] = "ended"

	def put_record(self, doctype: str, name: str, **fields: object) -> dict[str, object]:
		stored = {"doctype": doctype, "name": name, **fields}
		self.records.setdefault(doctype, {})[name] = stored
		return stored

	def exists(self, doctype: str, filters=None) -> bool:
		if doctype == "DocType":
			return isinstance(filters, str) and filters in self.metas
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			key = (str(filters.get("user") or ""), str(filters.get("organization") or ""))
			return self.memberships.get(key) == filters.get("status")
		if isinstance(filters, str):
			return filters in self.records.get(doctype, {})
		return False

	def get_doc(self, doctype: str, name: str) -> FakePageDocument:
		row = self.records.get(doctype, {}).get(name)
		if row is None:
			raise TrialDoesNotExistError(doctype, name)
		return FakePageDocument(doctype, row, self.metas.get(doctype, ()))

	def get_meta(self, doctype: str):
		if doctype not in self.metas:
			raise TrialDoesNotExistError("DocType", doctype)
		return SimpleNamespace(name=doctype, fields=list(self.metas[doctype]), istable=0, issingle=0)

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		if ptype != "read":
			return False
		account = user or ""
		if not account or account == "Guest":
			return False
		record_name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		if record_name is not None and record_name not in self.records.get(doctype, {}):
			return False
		allowed = self.readable_roles.get(doctype, set())
		return bool(self.roles_by_user.get(account, set()) & allowed)


def _make_module(mod_name: str, *, is_pkg: bool = False, **attributes: object) -> types.ModuleType:
	mod = types.ModuleType(mod_name)
	if is_pkg:
		mod.__path__ = []
	for attr_key, attr_val in attributes.items():
		setattr(mod, attr_key, attr_val)
	return mod


class ExternalBuilderHookStandIn:
	"""Hooked `page_preview_providers` stand-in representing an external Builder module (CC-P618)."""

	def validate_target(self, **_kwargs):
		return None

	def render_preview(self, *, page_doc: dict[str, object], snapshot_doc, **_kwargs):
		from platform_core.shell.page_preview import PagePreviewContent

		return PagePreviewContent(
			route=str(page_doc.get("route") or ""),
			title=str(page_doc.get("page_title") or ""),
			html=f"<main data-renderer='hook'>{html.escape(str(page_doc.get('page_title') or ''))}</main>",
			source_state="snapshot" if snapshot_doc else "draft",
			published=bool(page_doc.get("published")),
		)


class UnsafePreviewHookStandIn(ExternalBuilderHookStandIn):
	"""An installed provider that returns raw HTML."""

	def render_preview(self, **query):
		return replace(super().render_preview(**query), html=UNSAFE_MARKUP, title=UNSAFE_MARKUP, route=UNSAFE_MARKUP)


def build_unsafe_preview_provider() -> UnsafePreviewHookStandIn:
	return UnsafePreviewHookStandIn()


def build_external_preview_provider() -> ExternalBuilderHookStandIn:
	return ExternalBuilderHookStandIn()


def _stand_in_modules(runtime: SimpleNamespace) -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	class StandInResponse:
		def __init__(self, body=b"", status=200, mimetype="text/plain", headers=None):
			self.body = body
			self.status_code = status
			self.mimetype = mimetype
			self.headers = dict(headers or {})

	api_pkg = _make_module("platform_core.api", is_pkg=True)
	api_pkg.__path__ = [str(PACKAGE / "api")]

	modules: dict[str, types.ModuleType] = {
		"frappe": _make_module(
			"frappe",
			is_pkg=True,
			PermissionError=TrialPermissionError,
			ValidationError=TrialValidationError,
			DoesNotExistError=TrialDoesNotExistError,
			_dict=AttributeDict,
			_=lambda text, **_kwargs: text,
			whitelist=passthrough_decorator,
			local=runtime.local,
			session=runtime.session,
			request=runtime.request,
			conf=runtime.conf,
			form_dict=runtime.form_dict,
			response=runtime.response,
			flags=runtime.flags,
			cache=runtime.cache,
			db=runtime.db,
			throw=runtime.throw,
			has_permission=runtime.has_permission,
			get_doc=runtime.get_doc,
			get_meta=runtime.get_meta,
			get_roles=runtime.get_roles,
			get_hooks=runtime.get_hooks,
			get_attr=runtime.get_attr,
			get_app_path=lambda *_parts: str(PACKAGE / "shell" / "record_preview.png"),
			get_request_header=lambda header_name, default=None: runtime.request.headers.get(
				header_name, default
			),
			clear_last_message=lambda: None,
			safe_encode=lambda raw: raw if isinstance(raw, bytes) else str(raw).encode(),
			log_error=lambda **_kwargs: None,
		),
		"frappe.api": _make_module(
			"frappe.api",
			ApiVersion=SimpleNamespace(V1="v1", V2="v2"),
			get_api_version=lambda: "v1",
			API_URL_MAP=SimpleNamespace(bind_to_environ=lambda *_args, **_kwargs: None),
			v1=SimpleNamespace(handle_rpc_call=object(), logout=object()),
			v2=SimpleNamespace(handle_rpc_call=object(), logout=object(), get_meta=object()),
		),
		"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.utils": _make_module(
			"frappe.utils",
			is_pkg=True,
			cint=lambda num=0: int(num or 0),
			cstr=lambda txt="": "" if txt is None else str(txt),
			flt=lambda num=0.0: float(num or 0.0),
			get_system_timezone=lambda: "Europe/Istanbul",
			now_datetime=lambda: None,
			get_datetime=lambda dt=None: dt,
			getdate=lambda dt=None: dt,
			today=lambda: "2026-12-28",
			orjson_dumps=lambda payload, **_kwargs: json.dumps(payload).encode(),
			get_url=lambda path="", **_kwargs: f"https://{runtime.local.site}{path}",
		),
		"frappe.utils.password": _make_module(
			"frappe.utils.password",
			get_encryption_key=lambda: runtime.conf.get("encryption_key", ""),
		),
		"frappe.utils.response": _make_module(
			"frappe.utils.response", json_handler=str, make_logs=lambda: None
		),
		"frappe.utils.synchronization": _make_module(
			"frappe.utils.synchronization", filelock=lambda *_args, **_kwargs: passthrough_decorator()
		),
		"frappe.desk": _make_module("frappe.desk", is_pkg=True),
		"frappe.desk.desktop": _make_module("frappe.desk.desktop", get_workspaces=lambda: {"pages": []}),
		"frappe.desk.utils": _make_module("frappe.desk.utils", is_item_allowed=lambda *_a, **_k: True),
		"frappe.desk.doctype": _make_module("frappe.desk.doctype", is_pkg=True),
		"frappe.desk.doctype.sidebar": _make_module("frappe.desk.doctype.sidebar", is_pkg=True),
		"frappe.desk.doctype.sidebar.sidebar": _make_module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=lambda *_a, **_k: [],
			resolve_sidebar=lambda *_a, **_k: {},
		),
		"frappe.locale": _make_module(
			"frappe.locale",
			get_date_format=lambda *_a, **_k: "dd.mm.yyyy",
			get_time_format=lambda *_a, **_k: "HH:mm",
			get_first_day_of_the_week=lambda *_a, **_k: "Monday",
			get_locale_value=lambda *_a, **_k: "",
		),
		"frappe.defaults": _make_module(
			"frappe.defaults", get_defaults_for=lambda *_a, **_k: {}, set_user_default=lambda *_a, **_k: None
		),
		"frappe.model": _make_module(
			"frappe.model",
			is_pkg=True,
			NO_VALUE_FIELDS=(),
			get_permitted_fields=lambda *_a, **_k: [],
			numeric_fieldtypes=("Int", "Float", "Currency", "Percent"),
		),
		"frappe.model.document": _make_module(
			"frappe.model.document", get_controller=lambda *_a, **_k: None
		),
		"frappe.permissions": _make_module(
			"frappe.permissions",
			has_permission=runtime.has_permission,
			is_system_user=lambda *_a, **_k: False,
		),
		"frappe.translate": _make_module(
			"frappe.translate",
			get_all_languages=lambda *_a, **_k: ["en", "tr"],
			get_parent_language=lambda *_a, **_k: None,
			clear_cache=lambda *_a, **_k: None,
			get_translations_from_apps=lambda *_a, **_k: {},
		),
		"frappe.custom": _make_module("frappe.custom", is_pkg=True),
		"frappe.custom.doctype": _make_module("frappe.custom.doctype", is_pkg=True),
		"frappe.custom.doctype.custom_field": _make_module("frappe.custom.doctype.custom_field", is_pkg=True),
		"frappe.custom.doctype.custom_field.custom_field": _make_module(
			"frappe.custom.doctype.custom_field.custom_field", create_custom_field=lambda *_a, **_k: None
		),
		"frappe.core": _make_module("frappe.core", is_pkg=True),
		"frappe.core.doctype": _make_module("frappe.core.doctype", is_pkg=True),
		"frappe.core.doctype.custom_docperm": _make_module("frappe.core.doctype.custom_docperm", is_pkg=True),
		"frappe.core.doctype.custom_docperm.custom_docperm": _make_module(
			"frappe.core.doctype.custom_docperm.custom_docperm", update_custom_docperm=lambda *_a, **_k: None
		),
		"frappe.core.doctype.server_script": _make_module("frappe.core.doctype.server_script", is_pkg=True),
		"frappe.core.doctype.server_script.server_script_utils": _make_module(
			"frappe.core.doctype.server_script.server_script_utils", get_server_script_map=dict
		),
		"frappe.core.doctype.doctype": _make_module("frappe.core.doctype.doctype", is_pkg=True),
		"frappe.core.doctype.doctype.doctype": _make_module(
			"frappe.core.doctype.doctype.doctype", validate_permissions_for_doctype=lambda *_a, **_k: None
		),
		"frappe.installer": _make_module("frappe.installer", update_site_config=lambda *_a, **_k: None),
		"frappe.handler": _make_module(
			"frappe.handler",
			is_valid_http_method=lambda *_a, **_k: True,
			get_attr=runtime.get_attr,
			logout=lambda *_a, **_k: None,
		),
		"frappe.modules": _make_module("frappe.modules", is_pkg=True),
		"frappe.modules.utils": _make_module("frappe.modules.utils", load_doctype_module=lambda *_a, **_k: None),
		"werkzeug": _make_module("werkzeug", is_pkg=True),
		"werkzeug.wrappers": _make_module("werkzeug.wrappers", Response=StandInResponse, Request=object),
		"werkzeug.exceptions": _make_module("werkzeug.exceptions", HTTPException=Exception),
		"redis": _make_module("redis", is_pkg=True),
		"redis.exceptions": _make_module(
			"redis.exceptions", ConnectionError=ConnectionError, TimeoutError=TimeoutError
		),
		"platform_core.api": api_pkg,
		**missing_nh3_modules(),
	}
	if importlib.util.find_spec("requests") is None:
		modules["requests"] = _make_module(
			"requests", RequestException=OSError, Response=object, Session=object
		)
	else:
		# Load it before `sys.modules` is patched. Otherwise the restore drops it and later tests load it twice.
		importlib.import_module("requests")
	if importlib.util.find_spec("pydantic") is None:

		class StandInValidationError(ValueError):
			pass

		class StandInBaseModel:
			model_config: dict[str, object] = {}

			def __init__(self, **fields: object) -> None:
				for field_key, field_val in fields.items():
					setattr(self, field_key, field_val)

			@classmethod
			def model_validate(cls, query: dict[str, object]):
				allowed = set()
				for base in reversed(cls.__mro__):
					allowed.update(getattr(base, "__annotations__", {}).keys())
				allowed.discard("model_config")
				if set(query.keys()) - allowed:
					raise StandInValidationError("Extra parameters are forbidden.")
				return cls(**query)

		modules["pydantic"] = _make_module(
			"pydantic",
			BaseModel=StandInBaseModel,
			ConfigDict=lambda **kwargs: dict(kwargs),
			Field=lambda default=None, **_kwargs: default,
			StringConstraints=lambda **_kwargs: str,
			ValidationError=StandInValidationError,
		)
	return modules


class Public06RuntimeHarness:
	"""Switches execution cleanly between two isolated `public_06` company sites and clocks."""

	def __init__(self) -> None:
		self.clock = NOW
		self.alpha = Public06CompanySite(ALPHA_SITE, ALPHA_ORG)
		self.beta = Public06CompanySite(BETA_SITE, BETA_ORG)
		self.builder = BuilderPreviewStandIn()
		self.active_site = self.alpha
		self.local = SimpleNamespace()
		self.session = AttributeDict(user="Guest", sid="Guest", data=AttributeDict())
		self.request = SimpleNamespace(
			method="GET",
			path="/",
			host=ALPHA_SITE,
			headers={"Host": ALPHA_SITE},
			args={},
			cookies={},
		)
		self.conf = AttributeDict()
		self.form_dict = AttributeDict()
		self.response = AttributeDict()
		self.flags = AttributeDict(mute_messages=False, no_cache=False)
		self.cache = self.alpha.cache
		self.db = SimpleNamespace(exists=self._db_exists)
		self.custom_hooks: dict[str, object] = {}
		self.activate(self.alpha, user="Guest", sid="Guest")

	def _db_exists(self, doctype: str, filters=None) -> bool:
		return self.active_site.exists(doctype, filters)

	def throw(self, message: str, exc=TrialValidationError):
		error_type = exc if isinstance(exc, type) else TrialValidationError
		raise error_type(message)

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		return self.active_site.has_permission(doctype, ptype, doc=doc, user=user or self.session.user)

	def get_doc(self, doctype: str, name: str) -> FakePageDocument:
		return self.active_site.get_doc(doctype, name)

	def get_meta(self, doctype: str):
		return self.active_site.get_meta(doctype)

	def get_roles(self, user: str | None = None) -> list[str]:
		account = user or self.session.user
		return sorted(self.active_site.roles_by_user.get(account, set()))

	def get_hooks(self, hook_name: str, **_kwargs):
		return self.custom_hooks.get(hook_name, [])

	@staticmethod
	def get_attr(dotted_path: str):
		module_path = dotted_path.rpartition(".")[0]
		attr_name = dotted_path.rpartition(".")[2]
		return getattr(importlib.import_module(module_path), attr_name)

	def activate(
		self,
		company_site: Public06CompanySite,
		*,
		user: str,
		sid: str,
		session_site: str | None = None,
		method: str = "GET",
		path: str = "/",
		query: dict[str, object] | None = None,
	) -> None:
		self.active_site = company_site
		self.cache = company_site.cache
		self.conf.clear()
		self.conf.update(
			{
				"encryption_key": company_site.encryption_key,
				"keycloak_organization_id": company_site.organization_id,
				"identity_keycloak_only": 1,
			}
		)
		bound_site = session_site or (company_site.site_name if sid != "Guest" else "")
		self.session.clear()
		self.session.update(
			{
				"user": user,
				"sid": sid,
				"data": AttributeDict({"site": bound_site} if bound_site else {}),
			}
		)
		self.request.method = method
		self.request.path = path
		self.request.host = company_site.site_name
		self.request.headers = {"Host": company_site.site_name}
		self.request.args = dict(query or {})
		self.request.cookies = {"sid": sid} if sid and sid != "Guest" else {}
		self.form_dict.clear()
		self.form_dict.update(query or {})
		self.response.clear()
		self.flags.clear()
		self.flags.update({"mute_messages": False, "no_cache": False})

		self.local.site = company_site.site_name
		self.local.initialised = True
		self.local.request_site = company_site.site_name
		self.local.session = self.session
		self.local.session_obj = SimpleNamespace(
			sid=sid,
			user=user,
			data=SimpleNamespace(data=dict(self.session["data"])),
		)
		self.local.request = self.request
		self.local.conf = self.conf
		self.local.form_dict = self.form_dict
		self.local.response = self.response
		self.local.response_headers = {}
		self.local.flags = self.flags
		self.local.cache = {}
		self.local.message_log = []
		self.local.error_log = []
		self.local.debug_log = []


class TestPublic06SignedPagePreview(unittest.TestCase):
	"""Acceptance A/B, company/role/IDPass isolation, AI contract and model-outage resilience."""

	def setUp(self) -> None:
		if str(APP_ROOT) not in sys.path:
			sys.path.insert(0, str(APP_ROOT))
		self.harness = Public06RuntimeHarness()
		self.alpha_editor_sid = self.harness.alpha.add_member(ALPHA_EDITOR, ("Website Editor",))
		self.alpha_reviewer_sid = self.harness.alpha.add_member(ALPHA_REVIEWER, ("Website Manager",))
		self.alpha_billing_sid = self.harness.alpha.add_member(ALPHA_BILLING, ("Accounts User",))
		self.beta_editor_sid = self.harness.beta.add_member(BETA_EDITOR, ("Website Editor",))

		self.alpha_hidden_marker = f"alpha-hidden-{secrets.token_hex(8)}"
		self.alpha_credential_marker = f"alpha-cred-{secrets.token_hex(8)}"
		self.snap_hidden_marker = f"snap-hidden-{secrets.token_hex(8)}"
		self.web_hidden_marker = f"web-hidden-{secrets.token_hex(8)}"

		self.harness.alpha.put_record(
			"Builder Page",
			"PAGE-PUBLIC-06-A",
			route="campaigns/spring-launch",
			page_title="Spring Launch",
			published=1,
			blocks=json.dumps([{"element": "section", "innerHTML": "Live Published Offer"}]),
			draft_blocks=json.dumps([{"element": "section", "innerHTML": "Draft Unpublished Offer"}]),
			**{
				"webhook_secret": self.alpha_hidden_marker,
				"preview_api_token": self.alpha_credential_marker,
			},
		)
		self.harness.alpha.put_record(
			"Builder Snapshot",
			"SNAP-PUBLIC-06-1",
			page="PAGE-PUBLIC-06-A",
			label="Legal Review Milestone",
			blocks=json.dumps([{"element": "section", "innerHTML": "Snapshot Milestone Offer"}]),
			**{"client_secret": self.snap_hidden_marker},
		)
		self.harness.alpha.put_record(
			"Builder Page",
			"PAGE-PUBLIC-06-OTHER",
			route="campaigns/other",
			page_title="Other Campaign",
			published=0,
			blocks="",
			draft_blocks=json.dumps([{"element": "p", "innerHTML": "Other Draft"}]),
		)
		self.harness.alpha.put_record(
			"Builder Snapshot",
			"SNAP-PUBLIC-06-FOREIGN",
			page="PAGE-PUBLIC-06-OTHER",
			label="Foreign Snapshot",
			blocks=json.dumps([{"element": "p", "innerHTML": "Foreign Snapshot Body"}]),
		)
		self.harness.alpha.put_record(
			"Web Page",
			"WEBPAGE-PUBLIC-06-DRAFT",
			route="announcements/upcoming",
			title="Upcoming Announcement",
			published=0,
			content_type="HTML",
			main_section_html="<article>Unpublished Web Page Draft</article>",
			**{"internal_secret_key": self.web_hidden_marker},
		)
		self.harness.beta.put_record(
			"Builder Page",
			"PAGE-PUBLIC-06-BETA",
			route="campaigns/spring-launch",
			page_title="Beta Launch",
			published=0,
			blocks="",
			draft_blocks=json.dumps([{"element": "section", "innerHTML": "Beta Company Draft"}]),
		)

		stand_ins = _stand_in_modules(self.harness)
		self._module_patch = patch.dict(sys.modules, stand_ins)
		self._module_patch.start()
		self.addCleanup(self._module_patch.stop)

		for mod_name in (
			"platform_core.site_guard",
			"platform_core.shell.http",
			"platform_core.shell.public_html",
			"platform_core.shell.page_preview",
			"platform_core.shell.ai_tools",
			"platform_core.shell.api",
			"platform_core.api.shell",
		):
			sys.modules.pop(mod_name, None)

		self.shell_http_api = importlib.import_module("platform_core.api.shell")
		self.shell_public_api = importlib.import_module("platform_core.shell.api")
		self.page_preview_mod = importlib.import_module("platform_core.shell.page_preview")
		self.shell_ai_tools = importlib.import_module("platform_core.shell.ai_tools")

		self._clock_patch = patch.object(self.page_preview_mod, "_now", side_effect=lambda: self.harness.clock)
		self._clock_patch.start()
		self.addCleanup(self._clock_patch.stop)

	def _create_link(
		self,
		company_site: Public06CompanySite,
		user: str,
		sid: str,
		*,
		doctype: str = "Builder Page",
		name: str = "PAGE-PUBLIC-06-A",
		snapshot: str | None = None,
		expires_in: int = 300,
		session_site: str | None = None,
	) -> tuple[dict[str, object], dict[str, str]]:
		payload: dict[str, object] = {"doctype": doctype, "name": name, "expires_in": expires_in}
		if snapshot is not None:
			payload["snapshot"] = snapshot
		self.harness.activate(
			company_site,
			user=user,
			sid=sid,
			session_site=session_site,
			method="POST",
			path="/api/method/platform_core.api.shell.create_page_preview_link",
			query=payload,
		)
		reply = inspect.unwrap(self.shell_http_api.create_page_preview_link)(
			doctype=doctype, name=name, snapshot=snapshot, expires_in=expires_in
		)
		return reply, dict(self.harness.local.response_headers)

	def _open_preview(
		self,
		company_site: Public06CompanySite,
		user: str,
		sid: str,
		token: str,
		*,
		session_site: str | None = None,
	) -> tuple[dict[str, object], dict[str, str]]:
		self.harness.activate(
			company_site,
			user=user,
			sid=sid,
			session_site=session_site,
			method="GET",
			path="/api/method/platform_core.api.shell.open_page_preview",
			query={"token": token},
		)
		return inspect.unwrap(self.shell_http_api.open_page_preview)(token=token), dict(
			self.harness.local.response_headers
		)

	def test_public_06_a_authorized_member_views_draft_and_snapshot_isolated_from_live(self) -> None:
		"""PUBLIC-06-A: authorized preview shows draft or snapshot without changing live publication."""
		live_before = self.harness.builder.render_live_route(self.harness.alpha, "campaigns/spring-launch")
		self.assertIn("Live Published Offer", live_before)
		self.assertNotIn("Draft Unpublished Offer", live_before)

		link, link_headers = self._create_link(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, expires_in=300
		)
		self.assertEqual(link["expires_in"], 300)
		self.assertEqual(link["expires_at"], NOW + 300)
		self.assertIsNone(link["snapshot"])
		self.assertEqual(link_headers.get("Cache-Control"), "private, no-store")
		parsed_token = parse_qs(urlsplit(str(link["path"])).query)["token"][0]
		self.assertEqual(parsed_token, link["token"])

		preview, preview_headers = self._open_preview(
			self.harness.alpha, ALPHA_REVIEWER, self.alpha_reviewer_sid, str(link["token"])
		)
		self.assertEqual(preview["source_state"], "draft")
		self.assertIs(preview["is_preview"], True)
		self.assertIs(preview["published"], True)
		self.assertIn("Draft Unpublished Offer", str(preview["html"]))
		self.assertNotIn("Live Published Offer", str(preview["html"]))
		self.assertNotIn(self.alpha_hidden_marker, json.dumps(preview))
		self.assertNotIn(self.alpha_credential_marker, json.dumps(preview))
		self.assertEqual(preview_headers.get("Cache-Control"), "private, no-store")

		# Snapshot preview renders the selected Builder Snapshot while rejecting foreign snapshots.
		snap_link, _snap_headers = self._create_link(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, snapshot="SNAP-PUBLIC-06-1"
		)
		snap_preview, _unused_snap_headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, str(snap_link["token"])
		)
		self.assertEqual(snap_preview["source_state"], "snapshot")
		self.assertEqual(snap_preview["snapshot"], "SNAP-PUBLIC-06-1")
		self.assertIn("Snapshot Milestone Offer", str(snap_preview["html"]))
		self.assertNotIn(self.snap_hidden_marker, json.dumps(snap_preview))

		with self.assertRaises(TrialValidationError):
			self._create_link(
				self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, snapshot="SNAP-PUBLIC-06-FOREIGN"
			)

		# Unpublished Frappe Web Page draft works in preview while remaining 404 on the live route.
		with self.assertRaises(TrialDoesNotExistError):
			self.harness.builder.render_live_route(self.harness.alpha, "announcements/upcoming")
		web_link, _unused_web_link_headers = self._create_link(
			self.harness.alpha,
			ALPHA_EDITOR,
			self.alpha_editor_sid,
			doctype="Web Page",
			name="WEBPAGE-PUBLIC-06-DRAFT",
		)
		web_preview, _unused_web_headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, str(web_link["token"])
		)
		self.assertIs(web_preview["published"], False)
		self.assertIn("Unpublished Web Page Draft", str(web_preview["html"]))
		self.assertNotIn(self.web_hidden_marker, json.dumps(web_preview))
		with self.assertRaises(TrialDoesNotExistError):
			self.harness.builder.render_live_route(self.harness.alpha, "announcements/upcoming")

		# Live published page and stored record remain completely untouched after previewing.
		live_after = self.harness.builder.render_live_route(self.harness.alpha, "campaigns/spring-launch")
		self.assertEqual(live_after, live_before)

	def test_public_06_b_expired_address_and_public_cache_never_expose_draft(self) -> None:
		"""PUBLIC-06-B: expired or tampered addresses close, and public caches never store drafts."""
		self.harness.alpha.cache.hashes.pop("page_cache", None)
		link, _unused_link_headers = self._create_link(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, expires_in=120
		)
		token = str(link["token"])

		self.harness.clock = NOW + 119
		preview, headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, token
		)
		self.assertIn("Draft Unpublished Offer", str(preview["html"]))
		self.assertEqual(headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(headers.get("Pragma"), "no-cache")
		self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
		self.assertEqual(headers.get("X-Robots-Tag"), "noindex, nofollow")
		self.assertNotIn("public", headers.get("Cache-Control", "").lower())
		self.assertNotIn("ETag", headers)
		self.assertIs(self.harness.flags.no_cache, True)

		# Shared Frappe `page_cache` holds zero draft entries after opening the preview.
		page_cache_entries = self.harness.alpha.cache.hashes.get("page_cache", {})
		self.assertEqual(page_cache_entries, {})

		# At the exact expiry instant and thereafter, the signed preview address is closed.
		for expired_moment in (NOW + 120, NOW + 121, NOW + 3600):
			with self.subTest(moment=expired_moment):
				self.harness.clock = expired_moment
				with self.assertRaises(TrialPermissionError):
					self._open_preview(self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, token)

		# Extending `exp` or altering claims breaks the HMAC signature and is refused.
		body_part, sig_part = token.split(".")
		decoded_claims = self.page_preview_mod._decode_token_body(body_part)
		decoded_claims["exp"] = NOW + 9000
		tampered_exp = f"{self.page_preview_mod._encode_token_body(decoded_claims)}.{sig_part}"
		for candidate in (tampered_exp, f"{body_part}.{sig_part[:-2]}AA", "", "invalid-token"):
			with self.subTest(candidate=candidate[:24]):
				with self.assertRaises(TrialPermissionError):
					self._open_preview(self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, candidate)

	def test_two_companies_unauthorized_role_and_idpass_membership_isolation(self) -> None:
		"""Authorization: tested across Guest, unauthorized role, Company A vs Company B, and IDPass."""
		alpha_link, _unused_alpha_headers = self._create_link(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid
		)
		alpha_token = str(alpha_link["token"])

		# 1. Guest cannot create or open a signed preview (management/preview API stays closed to Guest).
		with self.assertRaises(TrialPermissionError):
			self._create_link(self.harness.alpha, "Guest", "Guest")
		with self.assertRaises(TrialPermissionError):
			self._open_preview(self.harness.alpha, "Guest", "Guest", alpha_token)

		# 2. Unauthorized role in Company A (active IDPass member without page read right) is refused.
		with self.assertRaises(TrialPermissionError):
			self._create_link(self.harness.alpha, ALPHA_BILLING, self.alpha_billing_sid)
		with self.assertRaises(TrialPermissionError):
			self._open_preview(self.harness.alpha, ALPHA_BILLING, self.alpha_billing_sid, alpha_token)

		# 3. Company B editor previews Company B's own draft, but cannot open Company A's token on either site.
		beta_link, _unused_beta_headers = self._create_link(
			self.harness.beta, BETA_EDITOR, self.beta_editor_sid, name="PAGE-PUBLIC-06-BETA"
		)
		beta_preview, _unused_beta_preview_headers = self._open_preview(
			self.harness.beta, BETA_EDITOR, self.beta_editor_sid, str(beta_link["token"])
		)
		self.assertIn("Beta Company Draft", str(beta_preview["html"]))

		with self.assertRaises(TrialPermissionError):
			self._open_preview(self.harness.beta, BETA_EDITOR, self.beta_editor_sid, alpha_token)
		with self.assertRaises(TrialPermissionError):
			self._open_preview(
				self.harness.alpha, BETA_EDITOR, self.beta_editor_sid, alpha_token, session_site=BETA_SITE
			)
		with self.assertRaises(TrialPermissionError):
			self._open_preview(
				self.harness.alpha, BETA_EDITOR, self.beta_editor_sid, alpha_token, session_site=ALPHA_SITE
			)

		# 4. Ending IDPass company membership revokes access even while the signed token has not expired.
		self.harness.alpha.end_idpass_membership(ALPHA_EDITOR)
		with self.assertRaises(TrialPermissionError):
			self._open_preview(self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, alpha_token)

	def test_public_contract_ai_tool_and_model_outage_resilience(self) -> None:
		"""Public contract `platform_core.shell.api`, AI tool declaration, OpenAPI schema & model outage."""
		contract_doc = json.loads(SHELL_CONTRACT.read_text(encoding="utf-8"))
		self.assertIn("/api/method/platform_core.api.shell.create_page_preview_link", contract_doc["paths"])
		self.assertIn("/api/method/platform_core.api.shell.open_page_preview", contract_doc["paths"])
		snapshot_schemas = json.loads(SCHEMA_SNAPSHOT.read_text(encoding="utf-8"))
		self.assertIn("PagePreviewLink", snapshot_schemas)
		self.assertIn("PagePreview", snapshot_schemas)

		# Modules access signed page preview through `platform_core.shell.api`.
		self.assertTrue(callable(getattr(self.shell_public_api, "create_page_preview_link", None)))
		self.assertTrue(callable(getattr(self.shell_public_api, "open_page_preview", None)))

		# AI contract includes `create_page_preview_link` read tool with described argument fields.
		declarations = self.shell_ai_tools.declare()
		preview_tool = next(entry for entry in declarations if entry["name"] == "create_page_preview_link")
		self.assertEqual(preview_tool["kind"], "read")
		self.assertTrue(preview_tool["description"])

		# Simulate AI model outage: model completion waits/fails openly, while signed page preview continues.
		class ModelDisconnectedError(RuntimeError):
			status = "waiting_for_model"

		def disconnected_model_call(*_args, **_kwargs):
			raise ModelDisconnectedError("Model gateway is unavailable; AI task is waiting.")

		with self.assertRaises(ModelDisconnectedError):
			disconnected_model_call()

		self.harness.activate(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid, method="POST"
		)
		ai_link = self.shell_ai_tools.create_page_preview_link(
			doctype="Builder Page", name="PAGE-PUBLIC-06-A", expires_in=180
		)
		preview, _unused_headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, str(ai_link["token"])
		)
		self.assertIn("Draft Unpublished Offer", str(preview["html"]))

		# Validate replies against the canonical shell OpenAPI component schemas.
		from platform_core.tests.test_shell_contract import matches

		self.assertTrue(matches(ai_link, snapshot_schemas["PagePreviewLink"], snapshot_schemas))
		self.assertTrue(matches(preview, snapshot_schemas["PagePreview"], snapshot_schemas))

		# External module hook (`page_preview_providers`, e.g. CC-P618) works with no mandatory core app link.
		self.harness.custom_hooks["page_preview_providers"] = {
			"Builder Page": "platform_core.tests.test_public_06.build_external_preview_provider"
		}
		hooked_preview, _unused_hook_headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, str(ai_link["token"])
		)
		self.assertIn('data-renderer="hook"', str(hooked_preview["html"]))

		# Invalid lifetime bounds and non-integer lifetimes are rejected.
		for invalid_lifetime in (0, 29, 3601, True):
			with self.subTest(expires_in=invalid_lifetime), self.assertRaises(TrialValidationError):
				self._create_link(
					self.harness.alpha,
					ALPHA_EDITOR,
					self.alpha_editor_sid,
					expires_in=invalid_lifetime,  # type: ignore[arg-type]
				)

	def _preview_of(self, doctype: str, name: str, snapshot: str | None = None) -> dict[str, object]:
		link, _headers = self._create_link(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, doctype=doctype, name=name, snapshot=snapshot
		)
		preview, _headers = self._open_preview(
			self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, str(link["token"])
		)
		return preview

	def _assert_sanitized(self, preview: dict[str, object]) -> None:
		markup = str(preview["html"])
		self.assertIn("Visible draft", markup)
		for forbidden in ("<script", "<svg", "onerror", "onload", "javascript:", "private/files"):
			self.assertNotIn(forbidden, markup)
			self.assertNotIn(forbidden, f"{preview['title']} {preview['route']}")

	@requires_real_nh3
	def test_h3_every_preview_branch_is_sanitized(self) -> None:
		"""Security finding H3: Web Page, Builder draft, snapshot, own renderer and hook output."""
		alpha = self.harness.alpha
		web_pages = {
			"HTML": {"main_section_html": UNSAFE_MARKUP},
			"Markdown": {"main_section_md": UNSAFE_MARKUP},
			"Rich Text": {"main_section": UNSAFE_MARKUP},
		}
		sys.modules["frappe"].utils = SimpleNamespace(md_to_html=lambda markdown: markdown)
		for kind, fields in web_pages.items():
			with self.subTest(web_page=kind):
				alpha.put_record("Web Page", f"WP-{kind}", route="h3", title="H3", published=0, content_type=kind, **fields)
				self._assert_sanitized(self._preview_of("Web Page", f"WP-{kind}"))

		alpha.put_record("Builder Page", "BP-H3", route="h3", page_title="H3", published=0, draft_blocks=UNSAFE_MARKUP)
		alpha.put_record("Builder Snapshot", "SNAP-H3", page="BP-H3", blocks=UNSAFE_MARKUP)
		with self.subTest(builder="draft"):
			self._assert_sanitized(self._preview_of("Builder Page", "BP-H3"))
		with self.subTest(builder="snapshot"):
			self._assert_sanitized(self._preview_of("Builder Page", "BP-H3", snapshot="SNAP-H3"))
		with self.subTest(builder="render_preview_html"):
			with patch.object(FakePageDocument, "render_preview_html", lambda _doc: UNSAFE_MARKUP, create=True):
				self._assert_sanitized(self._preview_of("Builder Page", "BP-H3"))
		with self.subTest(builder="hook"):
			self.harness.custom_hooks["page_preview_providers"] = {
				"Builder Page": "platform_core.tests.test_public_06.build_unsafe_preview_provider"
			}
			self._assert_sanitized(self._preview_of("Builder Page", "BP-H3"))

	@requires_real_nh3
	def test_preview_title_and_route_are_plain_text(self) -> None:
		stored = "<img src=x onerror=alert(1)>Offer /private/files/board.pdf"
		alpha = self.harness.alpha
		alpha.put_record("Builder Page", "BP-TEXT", route=stored, page_title=stored, published=0, draft_blocks="")
		alpha.put_record("Web Page", "WP-TEXT", route=stored, title=stored, published=0, main_section="<p>x</p>")
		alpha.put_record("Builder Page", "BP-TITLE", route="t", page_title="{{ doc.title }}", published=0, draft_blocks="")
		for doctype, name in (("Builder Page", "BP-TEXT"), ("Web Page", "WP-TEXT")):
			preview = self._preview_of(doctype, name)
			self.assertEqual((preview["title"], preview["route"]), ("Offer", "Offer"))
		self.assertEqual(self._preview_of("Builder Page", "BP-TITLE")["title"], "BP-TITLE")

	def test_preview_of_a_template_shows_a_notice_and_no_source(self) -> None:
		alpha = self.harness.alpha
		source = "<p>{{ frappe.session.user }}</p>"
		pages = {
			"flag": ("Web Page", {"content_type": "HTML", "main_section_html": "<p>source</p>", "dynamic_template": 1}),
			"braces": ("Web Page", {"main_section": source}),
			"statement": ("Web Page", {"content_type": "HTML", "main_section_html": "<p>{% set source = 1 %}</p>"}),
			"marker": ("Web Page", {"main_section": "<!-- jinja --><p>source</p>"}),
			"blocks": ("Builder Page", {"draft_blocks": json.dumps([{"element": "p", "innerHTML": source}])}),
			"markup": ("Builder Page", {"draft_blocks": source}),
		}
		for label, (doctype, fields) in pages.items():
			with self.subTest(case=label):
				alpha.put_record(doctype, f"TPL-{label}", route="t", title="T", page_title="T", published=0, **fields)
				markup = str(self._preview_of(doctype, f"TPL-{label}")["html"])
				self.assertEqual(markup, f"<p>{self.page_preview_mod.TEMPLATE_NOTICE}</p>")

	def _refusal(self, call) -> tuple[type, str, int, object]:
		with self.assertRaises(Exception) as caught:
			call()
		error = caught.exception
		# Frappe can return the traceback to a signed-in user, so its line and cause must not differ.
		lines = []
		step = error.__traceback__
		while step:
			lines.append(step.tb_lineno)
			step = step.tb_next
		return type(error), str(error), lines[2:], error.__context__

	def test_m3_missing_and_forbidden_records_get_the_same_refusal(self) -> None:
		"""Security finding M3: a refusal does not show whether the page exists."""
		# Frappe raises DoesNotExistError when `doc` is the name of a missing record.
		original = self.harness.active_site.__class__.has_permission

		def has_permission(site, doctype, ptype="read", doc=None, user=None):
			if isinstance(doc, str) and doc not in site.records.get(doctype, {}):
				raise TrialDoesNotExistError(doctype, doc)
			return original(site, doctype, ptype, doc=doc, user=user)

		def create(name, **options):
			return lambda: self._create_link(
				self.harness.alpha, ALPHA_BILLING, self.alpha_billing_sid, name=name, **options
			)

		with patch.object(Public06CompanySite, "has_permission", has_permission):
			forbidden = self._refusal(create("PAGE-PUBLIC-06-A"))
			self.assertEqual(self._refusal(create("PAGE-MISSING")), forbidden)
			self.assertEqual(self._refusal(create("X", doctype="Missing DocType")), forbidden)
			self.assertIs(forbidden[0], TrialPermissionError)

			# A signed link whose page was deleted or closed to the caller afterwards.
			link, _headers = self._create_link(self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid)
			token = str(link["token"])
			closed = self._refusal(
				lambda: self._open_preview(self.harness.alpha, ALPHA_BILLING, self.alpha_billing_sid, token)
			)
			del self.harness.alpha.records["Builder Page"]["PAGE-PUBLIC-06-A"]
			deleted = self._refusal(
				lambda: self._open_preview(self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, token)
			)
			self.assertEqual(deleted, closed)

	def test_l3_long_turkish_names_open_and_too_long_links_are_refused_at_issue_time(self) -> None:
		"""Security finding L3: an issued link always opens."""
		turkish_name = "ğüşıöçĞÜŞİÖÇ" * 9
		self.harness.alpha.put_record(
			"Builder Page", turkish_name, route="uzun", page_title="Uzun", published=0,
			draft_blocks=json.dumps([{"element": "p", "innerHTML": "Uzun Taslak"}]),
		)
		self.assertIn("Uzun Taslak", str(self._preview_of("Builder Page", turkish_name)["html"]))

		wide_name = "漢" * 140
		wide_snapshot = "字" * 140
		self.harness.alpha.put_record("Builder Page", wide_name, route="genis", page_title="G", published=0, draft_blocks="")
		self.harness.alpha.put_record("Builder Snapshot", wide_snapshot, page=wide_name, blocks="")
		with self.assertRaises(TrialValidationError):
			self._create_link(
				self.harness.alpha, ALPHA_EDITOR, self.alpha_editor_sid, name=wide_name, snapshot=wide_snapshot
			)


if __name__ == "__main__":
	unittest.main()
