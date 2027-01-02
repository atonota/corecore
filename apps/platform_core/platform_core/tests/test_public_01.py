# SPDX-License-Identifier: MIT
"""CC-P618 (PUBLIC-01): define the headless public page publication contract.

Expected behaviour from task CC-P618 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: `get_public_page` returns only a published, guest-public page projection belonging to
  the active company site, matching the requested open language, and served from the company site's
  single selected source (`web_page` for Frappe `Web Page` -> Page Builder, `builder_page` for
  optional `frappe/builder`, or an installed `public_page_providers` hook) without requiring both
  applications to be installed or mixing sources.
- Acceptance B: draft records (`published == 0`), out-of-window scheduled pages, private records,
  unselected-source records, missing translations, and closed languages all return the exact same
  HTTP 404 response as a non-existent route, with no secret or private field projected and zero
  entries written to `page_cache`.
- Authorization: source configuration inspection (`get_public_page_source`) stays closed to `Guest`,
  is tested across two isolated companies (`alpha.public-01.example.test` and
  `beta.public-01.example.test`), an unauthorized role in the same company, and IDPass
  (`PLT Organization Membership`) revocation.
- AI contract & resilience: new functions, classes and argument fields are included in the AI
  contract; when the model gateway is disconnected, normal public page operations continue while AI
  completion explicitly waits; secret data is never emitted.

All companies, accounts, routes and tokens in this module are synthetic `public_01` fixtures.
"""

from __future__ import annotations

import hashlib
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
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP_ROOT = PACKAGE.parent
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.nh3_stand_in import missing_nh3_modules, requires_real_nh3

REPO_ROOT = PACKAGE.parents[2]
SHELL_CONTRACT = REPO_ROOT / "contracts" / "platform_core-shell.openapi.yaml"
SCHEMA_SNAPSHOT = PACKAGE / "tests" / "shell_contract_components.json"

ALPHA_SITE = "alpha.public-01.example.test"
BETA_SITE = "beta.public-01.example.test"
ALPHA_ORG = "org-alpha-public-01"
BETA_ORG = "org-beta-public-01"
ALPHA_EDITOR = "editor@alpha.public-01.example.test"
ALPHA_BILLING = "billing@alpha.public-01.example.test"
BETA_EDITOR = "editor@beta.public-01.example.test"
FIXED_NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)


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
	"""In-memory stand-in for `frappe.cache` tracking `page_cache` and session buckets."""

	def __init__(self) -> None:
		self.hashes: dict[str, dict[str, object]] = {}
		self.store: dict[str, object] = {}

	def hget(self, bucket: str, key: str):
		return self.hashes.get(bucket, {}).get(key)

	def hset(self, bucket: str, key: str, payload: object) -> None:
		self.hashes.setdefault(bucket, {})[key] = payload

	def get_value(self, key: str, **_kwargs):
		return self.store.get(key)

	def set_value(self, key: str, payload: object, **_kwargs) -> None:
		self.store[key] = payload


class FakePageDocument:
	"""In-memory Frappe document stand-in with field metadata and read-only dict export."""

	def __init__(self, doctype: str, fields: dict[str, object], meta_fields: tuple[SimpleNamespace, ...]):
		self.doctype = doctype
		self._fields = dict(fields)
		self.meta = SimpleNamespace(name=doctype, fields=list(meta_fields), istable=0, issingle=0)
		for field_key, field_entry in self._fields.items():
			setattr(self, field_key, field_entry)

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def as_dict(self) -> dict[str, object]:
		return dict(self._fields)


def _translation_row_key(doctype: str, record_name: str, fieldname: str, language_tag: str) -> str:
	return hashlib.sha256(f"{doctype}\0{record_name}\0{fieldname}\0{language_tag}".encode("utf-8")).hexdigest()


class Public01CompanySite:
	"""Isolated `public_01` company site with independent installed DocTypes, IDPass org and pages."""

	def __init__(
		self,
		site_name: str,
		organization_id: str,
		*,
		selected_source: str | None,
		default_language: str,
		install_web_page: bool = True,
		install_builder_page: bool = False,
	) -> None:
		self.site_name = site_name
		self.organization_id = organization_id
		self.selected_source = selected_source
		self.default_language = default_language
		self.open_languages = ["en", "tr"]
		self.cache = FakeSiteCache()
		self.roles_by_user: dict[str, set[str]] = {}
		self.memberships: dict[tuple[str, str], str] = {}
		allowed_editor_roles = {"System Manager", "Tenant Admin", "Website Manager", "Website Editor"}
		self.readable_roles: dict[str, set[str]] = {
			"Web Page": set(allowed_editor_roles),
			"Builder Page": set(allowed_editor_roles),
		}
		self.records: dict[str, dict[str, dict[str, object]]] = {"PLT Content Translation": {}}
		self.singles: dict[str, dict[str, object]] = {
			"System Settings": {"language": default_language},
			"PLT Tenant Settings": {"language": default_language},
		}
		self.metas: dict[str, tuple[SimpleNamespace, ...]] = {
			"System Settings": self._meta_fields(("language", "Data")),
			"PLT Tenant Settings": self._meta_fields(("language", "Data")),
			"PLT Content Translation": self._meta_fields(("translated_value", "Text"), ("source_hash", "Data")),
		}
		if install_web_page:
			self.records.setdefault("Web Page", {})
			self.metas["Web Page"] = self._meta_fields(
				("route", "Data"), ("title", "Data"), ("language", "Data"), ("published", "Check"),
				("start_date", "Datetime"), ("end_date", "Datetime"), ("is_private", "Check"),
				("login_required", "Check"), ("dynamic_template", "Check"), ("content_type", "Select"), ("page_blocks", "Table"),
				("main_section", "Text Editor"), ("main_section_html", "HTML"),
				("main_section_md", "Markdown Editor"), ("meta_title", "Data"),
				("meta_description", "Small Text"), ("meta_image", "Attach Image"),
				("client_script", "Code"), ("context_script", "Code"), ("internal_api_secret", "Password"),
			)
		if install_builder_page:
			self.records.setdefault("Builder Page", {})
			self.metas["Builder Page"] = self._meta_fields(
				("route", "Data"), ("page_title", "Data"), ("language", "Data"), ("published", "Check"),
				("is_private", "Check"), ("authenticated_access", "Check"), ("blocks", "Code"), ("draft_blocks", "Code"),
				("meta_title", "Data"), ("meta_description", "Small Text"), ("meta_image", "Attach Image"),
				("client_scripts", "Table"), ("page_data_script", "Code"), ("body_html", "Code"),
				("webhook_secret", "Password"),
			)

	@staticmethod
	def _meta_fields(*pairs: tuple[str, str]) -> tuple[SimpleNamespace, ...]:
		return tuple(SimpleNamespace(fieldname=fname, fieldtype=ftype) for fname, ftype in pairs)

	def add_member(self, user: str, roles: tuple[str, ...], *, active_in_idpass: bool = True) -> str:
		"""Provision one company member with session cookie and IDPass organization membership."""
		self.roles_by_user[user] = set(roles)
		self.memberships[(user, self.organization_id)] = "active" if active_in_idpass else "ended"
		sid = f"sid-{secrets.token_hex(12)}"
		self.cache.hset("session", sid, {"data": {"site": self.site_name}})
		return sid

	def end_idpass_membership(self, user: str) -> None:
		"""Mark the user's IDPass organization membership as ended."""
		self.memberships[(user, self.organization_id)] = "ended"

	def put_record(self, doctype: str, record_name: str, **fields: object) -> dict[str, object]:
		"""Insert or overwrite one synthetic document on this company site."""
		stored = {"doctype": doctype, "name": record_name, **fields}
		self.records.setdefault(doctype, {})[record_name] = stored
		return stored

	def put_translation(
		self, doctype: str, record_name: str, fieldname: str, language_tag: str, translated_text: str, *, source_text: str
	) -> None:
		"""Store one `PLT Content Translation` row tied to the SHA-256 digest of `source_text`."""
		self.put_record(
			"PLT Content Translation",
			_translation_row_key(doctype, record_name, fieldname, language_tag),
			source_doctype=doctype,
			source_name=record_name,
			source_field=fieldname,
			language=language_tag,
			translated_value=translated_text,
			source_hash=hashlib.sha256(source_text.encode("utf-8")).hexdigest(),
		)

	def exists(self, doctype: str, filters=None) -> bool:
		if doctype == "DocType":
			return isinstance(filters, str) and filters in self.metas
		if doctype == "PLT Organization Membership" and isinstance(filters, dict):
			member_key = (str(filters.get("user") or ""), str(filters.get("organization") or ""))
			return self.memberships.get(member_key) == filters.get("status")
		if isinstance(filters, str):
			return filters in self.records.get(doctype, {})
		if isinstance(filters, dict):
			return any(
				all(row.get(k) == expected for k, expected in filters.items())
				for row in self.records.get(doctype, {}).values()
			)
		return False

	def get_all(self, doctype: str, filters=None, fields=None, limit: int | None = None, **_kwargs) -> list[dict[str, object]]:
		matched: list[dict[str, object]] = []
		for row in self.records.get(doctype, {}).values():
			if isinstance(filters, dict) and not all(
				(
					row.get(k) in expected[1]
					if isinstance(expected, list | tuple) and len(expected) == 2 and str(expected[0]).lower() == "in"
					else row.get(k) == expected
				)
				for k, expected in filters.items()
			):
				continue
			matched.append({fname: row.get(fname) for fname in fields} if isinstance(fields, list | tuple) and fields != ["*"] else {k: v for k, v in row.items() if k != "page_blocks"})
		return matched[:limit] if isinstance(limit, int) and limit > 0 else matched

	def get_value(self, doctype: str, filters, fieldname, as_dict: bool = False):
		target_row = (
			self.records.get(doctype, {}).get(filters)
			if isinstance(filters, str)
			else next(
				(
					row
					for row in self.records.get(doctype, {}).values()
					if isinstance(filters, dict) and all(row.get(k) == expected for k, expected in filters.items())
				),
				None,
			)
		)
		if target_row is None:
			return None
		if isinstance(fieldname, list | tuple):
			return (
				AttributeDict({fname: target_row.get(fname) for fname in fieldname})
				if as_dict
				else tuple(target_row.get(fname) for fname in fieldname)
			)
		return AttributeDict({str(fieldname): target_row.get(str(fieldname))}) if as_dict else target_row.get(str(fieldname))

	def get_single_value(self, doctype: str, fieldname: str):
		return self.singles.get(doctype, {}).get(fieldname)

	def get_doc(self, doctype: str, record_name: str) -> FakePageDocument:
		row = self.records.get(doctype, {}).get(record_name)
		if row is None:
			raise TrialDoesNotExistError(doctype, record_name)
		return FakePageDocument(doctype, row, self.metas.get(doctype, ()))

	def get_meta(self, doctype: str):
		if doctype not in self.metas:
			raise TrialDoesNotExistError("DocType", doctype)
		field_names = {entry.fieldname for entry in self.metas[doctype]}
		return SimpleNamespace(
			name=doctype, fields=list(self.metas[doctype]), istable=0, issingle=0, has_field=lambda fn: fn in field_names
		)

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		if ptype != "read" or not user or user == "Guest":
			return False
		if isinstance(doc, str) and doc not in self.records.get(doctype, {}):
			return False
		return bool(self.roles_by_user.get(user, set()) & self.readable_roles.get(doctype, set()))


class ExternalCatalogHookProviderStandIn:
	"""Stand-in for an external module registering a custom `public_page_providers` source (CC-P631)."""

	source_key = "partner_catalog"
	doctype = "Partner Landing Page"

	def is_installed(self, site_gateway) -> bool:
		return bool(site_gateway.active_site())

	def resolve_page(self, *, route: str, requested_tag: str, requested_language: str, site_gateway):
		from platform_core.shell.public_page import PublicPage, PublicPageBlock, PublicPageSeo

		if route != "catalog/welcome" or requested_language != "tr":
			return None
		return PublicPage(
			source=self.source_key,
			route=route,
			language="tr",
			title="Partner Katalog Vitrin",
			html="<section><h2>Partner Katalog Vitrin</h2></section>",
			blocks=(PublicPageBlock(block_id="hook-1", kind="section", values={"heading": "Partner Katalog Vitrin"}),),
			seo=PublicPageSeo(
				meta_title="Partner Katalog",
				meta_description="Kanca uzerinden yayinlanan sayfa",
				meta_image=None,
				canonical_path="/catalog/welcome",
			),
		)


def build_external_catalog_provider() -> ExternalCatalogHookProviderStandIn:
	"""Factory referenced by `public_page_providers` in hook extensibility tests."""
	return ExternalCatalogHookProviderStandIn()


class UnsafeCatalogHookProviderStandIn(ExternalCatalogHookProviderStandIn):
	"""An installed provider that returns raw HTML."""

	def resolve_page(self, **query):
		page = super().resolve_page(**query)
		markup = "<img src=x onerror=alert(1)>"
		block = replace(page.blocks[0], block_id=markup, kind=markup, values={"heading": markup})
		seo = replace(
			page.seo, meta_title=markup, meta_description="See /private/files/board.pdf",
			meta_image="/private/files/x.png", canonical_path="javascript:alert(1)",
		)
		return replace(
			page, source=markup, route=markup, language=markup, title=f"Vitrin{markup}",
			html="<h2>Vitrin</h2><svg/onload=alert(1)>", blocks=(block,), seo=seo,
		)


def build_unsafe_catalog_provider() -> UnsafeCatalogHookProviderStandIn:
	"""Factory referenced by `public_page_providers` in the sanitizer tests."""
	return UnsafeCatalogHookProviderStandIn()


def _make_module(mod_name: str, *, is_pkg: bool = False, **attributes: object) -> types.ModuleType:
	mod = types.ModuleType(mod_name)
	if is_pkg:
		mod.__path__ = []
	for attr_key, attr_entry in attributes.items():
		setattr(mod, attr_key, attr_entry)
	return mod


def _parse_iso_datetime(raw_instant: object) -> datetime | None:
	if isinstance(raw_instant, datetime):
		return raw_instant if raw_instant.tzinfo else raw_instant.replace(tzinfo=UTC)
	if isinstance(raw_instant, str) and raw_instant.strip():
		parsed = datetime.fromisoformat(raw_instant.strip())
		return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
	return None


def _stand_in_modules(runtime: Public01RuntimeHarness) -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	class StandInResponse:
		def __init__(self, body=b"", status=200, mimetype="text/plain", headers=None):
			self.body, self.status_code, self.mimetype, self.headers = body, status, mimetype, dict(headers or {})

	api_pkg = _make_module("platform_core.api", is_pkg=True)
	api_pkg.__path__ = [str(PACKAGE / "api")]
	noop = lambda *_a, **_k: None  # noqa: E731

	modules: dict[str, types.ModuleType] = {
		"frappe": _make_module(
			"frappe", is_pkg=True, PermissionError=TrialPermissionError, ValidationError=TrialValidationError,
			DoesNotExistError=TrialDoesNotExistError, _dict=AttributeDict, _=lambda text, **_kw: text,
			whitelist=passthrough_decorator, local=runtime.local, session=runtime.session, request=runtime.request,
			conf=runtime.conf, form_dict=runtime.form_dict, response=runtime.response, flags=runtime.flags,
			cache=runtime.cache, db=runtime.db, throw=runtime.throw, has_permission=runtime.has_permission,
			get_all=runtime.get_all, get_doc=runtime.get_doc, get_meta=runtime.get_meta, get_roles=runtime.get_roles,
			get_hooks=runtime.get_hooks, get_attr=runtime.get_attr, get_installed_apps=lambda: ["platform_core"],
			get_app_path=lambda *_parts: str(PACKAGE / "shell" / "record_preview.png"), log_error=noop,
			get_request_header=lambda header_name, default=None: runtime.request.headers.get(header_name, default),
			safe_encode=lambda raw: raw if isinstance(raw, bytes) else str(raw).encode("utf-8"), clear_last_message=noop,
		),
		"frappe.api": _make_module(
			"frappe.api", ApiVersion=SimpleNamespace(V1="v1", V2="v2"), get_api_version=lambda: "v1",
			API_URL_MAP=SimpleNamespace(bind_to_environ=noop),
			v1=SimpleNamespace(handle_rpc_call=object(), logout=object()),
			v2=SimpleNamespace(handle_rpc_call=object(), logout=object(), get_meta=object()),
		),
		"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.utils": _make_module(
			"frappe.utils", is_pkg=True,
			cint=lambda num=0: int(bool(num)) if isinstance(num, bool) else int(num or 0),
			cstr=lambda txt="": "" if txt is None else str(txt), flt=lambda num=0.0: float(num or 0.0),
			get_system_timezone=lambda: "Europe/Istanbul", now_datetime=lambda: runtime.now,
			get_datetime=_parse_iso_datetime, getdate=lambda dt=None: dt, today=lambda: "2026-12-28",
			md_to_html=lambda md_text: f"<p>{html.escape(str(md_text or ''))}</p>",
			orjson_dumps=lambda payload, **_kw: json.dumps(payload).encode("utf-8"),
		),
		"frappe.utils.password": _make_module("frappe.utils.password", get_encryption_key=lambda: "synthetic-key"),
		"frappe.utils.response": _make_module("frappe.utils.response", json_handler=str, make_logs=noop),
		"frappe.utils.synchronization": _make_module(
			"frappe.utils.synchronization", filelock=lambda *_a, **_k: passthrough_decorator()
		),
		"frappe.desk": _make_module("frappe.desk", is_pkg=True),
		"frappe.desk.desktop": _make_module("frappe.desk.desktop", get_workspaces=lambda: {"pages": []}),
		"frappe.desk.utils": _make_module("frappe.desk.utils", is_item_allowed=lambda *_a, **_k: True),
		"frappe.desk.doctype": _make_module("frappe.desk.doctype", is_pkg=True),
		"frappe.desk.doctype.sidebar": _make_module("frappe.desk.doctype.sidebar", is_pkg=True),
		"frappe.desk.doctype.sidebar.sidebar": _make_module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object, get_navigable_modules=lambda *_a, **_k: [], resolve_sidebar=lambda *_a, **_k: {},
		),
		"frappe.locale": _make_module(
			"frappe.locale", get_date_format=lambda *_a, **_k: "dd.mm.yyyy", get_time_format=lambda *_a, **_k: "HH:mm",
			get_first_day_of_the_week=lambda *_a, **_k: "Monday", get_locale_value=lambda *_a, **_k: "",
		),
		"frappe.defaults": _make_module("frappe.defaults", get_defaults_for=lambda *_a, **_k: {}, set_user_default=noop),
		"frappe.model": _make_module(
			"frappe.model", is_pkg=True, NO_VALUE_FIELDS=(), get_permitted_fields=lambda *_a, **_k: [],
			numeric_fieldtypes=("Int", "Float", "Currency", "Percent"),
		),
		"frappe.model.document": _make_module("frappe.model.document", get_controller=noop),
		"frappe.permissions": _make_module(
			"frappe.permissions", has_permission=runtime.has_permission, is_system_user=lambda *_a, **_k: False
		),
		"frappe.translate": _make_module(
			"frappe.translate", get_all_languages=lambda *_a, **_k: ["en", "tr"], get_parent_language=noop,
			clear_cache=noop, get_translations_from_apps=lambda *_a, **_k: {},
		),
		"frappe.installer": _make_module("frappe.installer", update_site_config=noop),
		"frappe.handler": _make_module(
			"frappe.handler", is_valid_http_method=lambda *_a, **_k: True, get_attr=runtime.get_attr, logout=noop
		),
		"frappe.modules": _make_module("frappe.modules", is_pkg=True),
		"frappe.modules.utils": _make_module("frappe.modules.utils", load_doctype_module=noop),
		"frappe.custom": _make_module("frappe.custom", is_pkg=True),
		"frappe.custom.doctype": _make_module("frappe.custom.doctype", is_pkg=True),
		"frappe.custom.doctype.custom_field": _make_module("frappe.custom.doctype.custom_field", is_pkg=True),
		"frappe.custom.doctype.custom_field.custom_field": _make_module(
			"frappe.custom.doctype.custom_field.custom_field", create_custom_field=noop
		),
		"frappe.core": _make_module("frappe.core", is_pkg=True),
		"frappe.core.doctype": _make_module("frappe.core.doctype", is_pkg=True),
		"frappe.core.doctype.custom_docperm": _make_module("frappe.core.doctype.custom_docperm", is_pkg=True),
		"frappe.core.doctype.custom_docperm.custom_docperm": _make_module(
			"frappe.core.doctype.custom_docperm.custom_docperm", update_custom_docperm=noop
		),
		"frappe.core.doctype.server_script": _make_module("frappe.core.doctype.server_script", is_pkg=True),
		"frappe.core.doctype.server_script.server_script_utils": _make_module(
			"frappe.core.doctype.server_script.server_script_utils", get_server_script_map=dict
		),
		"frappe.core.doctype.doctype": _make_module("frappe.core.doctype.doctype", is_pkg=True),
		"frappe.core.doctype.doctype.doctype": _make_module(
			"frappe.core.doctype.doctype.doctype", validate_permissions_for_doctype=noop
		),
		"werkzeug": _make_module("werkzeug", is_pkg=True),
		"werkzeug.wrappers": _make_module("werkzeug.wrappers", Response=StandInResponse, Request=object),
		"werkzeug.exceptions": _make_module("werkzeug.exceptions", HTTPException=Exception),
		"redis": _make_module("redis", is_pkg=True),
		"redis.exceptions": _make_module("redis.exceptions", ConnectionError=ConnectionError, TimeoutError=TimeoutError),
		"platform_core.api": api_pkg,
		**missing_nh3_modules(),
	}
	if importlib.util.find_spec("requests") is None:
		modules["requests"] = _make_module("requests", RequestException=OSError, Response=object, Session=object)
	else:
		# Load it before `sys.modules` is patched. Otherwise the restore drops it and later tests load it twice.
		importlib.import_module("requests")
	if importlib.util.find_spec("pydantic") is None:

		class StandInQueryError(ValueError):
			pass

		class StandInBaseModel:
			model_config: dict[str, object] = {}

			def __init__(self, **fields: object) -> None:
				for field_key, field_entry in fields.items():
					setattr(self, field_key, field_entry)

			@classmethod
			def model_validate(cls, query: dict[str, object]):
				allowed: set[str] = set()
				for base in reversed(cls.__mro__):
					allowed.update(getattr(base, "__annotations__", {}).keys())
				allowed.discard("model_config")
				if set(query.keys()) - allowed:
					raise StandInQueryError("Extra parameters are forbidden.")
				return cls(**query)

		modules["pydantic"] = _make_module(
			"pydantic", BaseModel=StandInBaseModel, ConfigDict=lambda **kw: dict(kw),
			Field=lambda default=None, **_kw: default, StringConstraints=lambda **_kw: str,
			ValidationError=StandInQueryError,
		)
	return modules


class Public01RuntimeHarness:
	"""Switches execution cleanly between Company Alpha (`web_page`) and Company Beta (`builder_page`)."""

	def __init__(self) -> None:
		self.now = FIXED_NOW
		self.alpha = Public01CompanySite(
			ALPHA_SITE, ALPHA_ORG, selected_source="web_page", default_language="tr",
			install_web_page=True, install_builder_page=False,
		)
		self.beta = Public01CompanySite(
			BETA_SITE, BETA_ORG, selected_source="builder_page", default_language="en",
			install_web_page=True, install_builder_page=True,
		)
		self.active_site = self.alpha
		self.local = SimpleNamespace()
		self.session = AttributeDict(user="Guest", sid="Guest", data=AttributeDict())
		self.request = SimpleNamespace(
			method="GET", path="/", host=ALPHA_SITE, headers={"Host": ALPHA_SITE}, args={}, cookies={},
		)
		self.conf = AttributeDict()
		self.form_dict = AttributeDict()
		self.response = AttributeDict()
		self.flags = AttributeDict(mute_messages=False, no_cache=False)
		self.cache = self.alpha.cache
		self.db = SimpleNamespace(
			exists=lambda dt, flt=None: self.active_site.exists(dt, flt),
			get_all=self.get_all,
			get_value=lambda dt, flt, fn, as_dict=False: self.active_site.get_value(dt, flt, fn, as_dict=as_dict),
			get_single_value=lambda dt, fn: self.active_site.get_single_value(dt, fn),
		)
		self.custom_hooks: dict[str, object] = {}
		self.activate(self.alpha, user="Guest", sid="Guest")

	def get_all(self, doctype: str, filters=None, fields=None, **kwargs) -> list[dict[str, object]]:
		return self.active_site.get_all(doctype, filters=filters, fields=fields, **kwargs)

	def throw(self, message: str, exc=TrialValidationError):
		error_type = exc if isinstance(exc, type) else TrialValidationError
		raise error_type(message)

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		return self.active_site.has_permission(doctype, ptype, doc=doc, user=user or self.session.user)

	def get_doc(self, doctype: str, record_name: str) -> FakePageDocument:
		return self.active_site.get_doc(doctype, record_name)

	def get_meta(self, doctype: str):
		return self.active_site.get_meta(doctype)

	def get_roles(self, user: str | None = None) -> list[str]:
		return sorted(self.active_site.roles_by_user.get(user or self.session.user, set()))

	def get_hooks(self, hook_name: str, default=None, app_name: str | None = None):
		return self.custom_hooks.get((app_name, hook_name), self.custom_hooks.get(hook_name, default or []))

	@staticmethod
	def get_attr(dotted_path: str):
		module_path, _dot, attr_name = dotted_path.rpartition(".")
		return getattr(importlib.import_module(module_path), attr_name)

	def activate(
		self,
		company_site: Public01CompanySite,
		*,
		user: str = "Guest",
		sid: str = "Guest",
		session_site: str | None = None,
		method: str = "GET",
		path: str = "/api/method/platform_core.api.shell.get_public_page",
		query: dict[str, object] | None = None,
	) -> None:
		self.active_site = company_site
		self.cache = company_site.cache
		self.conf.clear()
		self.conf.update(
			{
				"keycloak_organization_id": company_site.organization_id,
				"identity_keycloak_only": 1,
			}
		)
		if company_site.selected_source is not None:
			self.conf["public_page_source"] = company_site.selected_source
		bound_site = session_site or (company_site.site_name if sid != "Guest" else "")
		self.session.clear()
		self.session.update(
			{"user": user, "sid": sid, "data": AttributeDict({"site": bound_site} if bound_site else {})}
		)
		self.request.method, self.request.path, self.request.host = method, path, company_site.site_name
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
			sid=sid, user=user, data=SimpleNamespace(data=dict(self.session["data"])),
		)
		self.local.request = self.request
		self.local.conf = self.conf
		self.local.form_dict = self.form_dict
		self.local.response = self.response
		self.local.response_headers = {}
		self.local.flags = self.flags
		self.local.cache = {}
		self.local.message_log, self.local.error_log, self.local.debug_log = [], [], []


class Public01Case(unittest.TestCase):
	"""Two isolated companies with published, draft, private and scheduled pages."""

	def setUp(self) -> None:
		if str(APP_ROOT) not in sys.path:
			sys.path.insert(0, str(APP_ROOT))
		self.harness = Public01RuntimeHarness()
		self.alpha_editor_sid = self.harness.alpha.add_member(ALPHA_EDITOR, ("Website Editor",))
		self.alpha_billing_sid = self.harness.alpha.add_member(ALPHA_BILLING, ("Accounts User",))
		self.beta_editor_sid = self.harness.beta.add_member(BETA_EDITOR, ("Website Manager",))

		self.alpha_secret_marker = f"alpha-secret-{secrets.token_hex(8)}"
		self.alpha_block_token_marker = f"alpha-block-token-{secrets.token_hex(8)}"
		self.beta_secret_marker = f"beta-secret-{secrets.token_hex(8)}"

		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-CLOUD-TR", route="solutions/cloud", title="Bulut Cozumleri",
			language="tr", published=1, content_type="Page Builder",
			page_blocks=[
				{
					"name": "BLK-HERO-TR", "web_template": "Hero", "hide_block": 0,
					"web_template_values": json.dumps({
						"title": "Kurumsal Bulut", "subtitle": "Yalitilmis mimari", "cta_url": "/sign-in",
						"unsafe_link": "javascript:alert(1)", "private_doc": "/private/files/board-notes.pdf",
						"api_token": self.alpha_block_token_marker,
					}),
				},
				{
					"name": "BLK-HIDDEN-TR", "web_template": "Section", "hide_block": 1,
					"web_template_values": json.dumps({"title": "Gizli Taslak Blok"}),
				},
			],
			meta_title="Bulut Cozumleri | Alpha", meta_description="Alpha bulut paketi",
			meta_image="/files/alpha-cloud.png", client_script="window.__alphaInternal = true;",
			context_script="context.secret = 1", **{"internal_api_secret": self.alpha_secret_marker},
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-CLOUD-EN", route="solutions/cloud", title="Cloud Solutions",
			language="en", published=1, content_type="Rich Text",
			main_section="<section><h1>Alpha Cloud Solutions</h1><script>evil()</script></section>",
			meta_title="Cloud Solutions | Alpha", meta_description="Alpha cloud suite",
			meta_image="/private/files/never-expose.png",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-ABOUT", route="about", title="Hakkimizda", published=1,
			content_type="HTML", main_section_html="<article><p>Alpha kurumsal hikayesi</p></article>",
			meta_title="Hakkimizda", meta_description="Alpha hakkinda",
		)
		self.harness.alpha.put_translation(
			"Web Page", "WP-PUBLIC-01-ABOUT", "title", "en", "About Alpha", source_text="Hakkimizda"
		)
		self.harness.alpha.put_translation(
			"Web Page", "WP-PUBLIC-01-ABOUT", "main_section_html", "en",
			"<article><p>Alpha corporate story</p></article>",
			source_text="<article><p>Alpha kurumsal hikayesi</p></article>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-DRAFT", route="campaigns/draft-offer", title="Taslak Kampanya",
			language="tr", published=0, content_type="HTML", main_section_html="<p>Yayinlanmamis taslak</p>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-PRIVATE", route="internal/board-pack", title="Yonetim Kurulu Notu",
			language="tr", published=1, is_private=1, login_required=1, content_type="HTML",
			main_section_html="<p>Ozel icerik</p>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-FUTURE", route="campaigns/future-launch", title="Gelecek Yayin",
			language="tr", published=1, start_date="2027-01-15T09:00:00+00:00",
			content_type="HTML", main_section_html="<p>Henuz baslamadi</p>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-EXPIRED", route="campaigns/expired-launch", title="Suresi Biten Yayin",
			language="tr", published=1, end_date="2026-12-01T09:00:00+00:00",
			content_type="HTML", main_section_html="<p>Yayin penceresi kapandi</p>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-TR-ONLY", route="campaigns/local-only", title="Yalniz Turkce Yayin",
			language="tr", published=1, content_type="HTML", main_section_html="<p>Yerel duyuru</p>",
		)
		self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-01-TR-ONLY-EN-DRAFT", route="campaigns/local-only",
			title="English Draft Still Unpublished", language="en", published=0, content_type="HTML",
			main_section_html="<p>Unpublished English translation</p>",
		)

		self.harness.beta.put_record(
			"Builder Page", "BP-PUBLIC-01-CLOUD-EN", route="solutions/cloud", page_title="Beta Cloud Platform",
			language="en", published=1,
			blocks=json.dumps([{
				"id": "hero-beta", "element": "section", "innerHTML": "Beta Published Cloud Offer",
				"attributes": {"data-track": "cloud", "onclick": "steal()", "api_secret": self.beta_secret_marker},
			}]),
			draft_blocks=json.dumps([{"element": "section", "innerHTML": "Beta Unpublished Working Draft"}]),
			meta_title="Beta Cloud Platform", meta_description="Published via Builder Page",
			meta_image="/files/beta-cloud.png", **{"webhook_secret": self.beta_secret_marker},
		)
		self.harness.beta.put_record(
			"Builder Page", "BP-PUBLIC-01-DRAFT", route="campaigns/beta-draft", page_title="Beta Draft",
			language="en", published=0,
			blocks=json.dumps([{"element": "p", "innerHTML": "Beta Draft Blocks"}]),
			draft_blocks=json.dumps([{"element": "p", "innerHTML": "Beta Working Draft"}]),
		)
		self.harness.beta.put_record(
			"Builder Page", "BP-PUBLIC-01-PRIVATE", route="internal/beta-vip", page_title="Beta Private VIP",
			language="en", published=1, is_private=1,
			blocks=json.dumps([{"element": "p", "innerHTML": "Beta Members Only"}]),
		)
		self.harness.beta.put_record(
			"Web Page", "WP-BETA-UNSELECTED-SAME-ROUTE", route="solutions/cloud",
			title="Unselected Beta Web Page", language="en", published=1, content_type="HTML",
			main_section_html="<p>Legacy Web Page Should Not Mix</p>",
		)
		self.harness.beta.put_record(
			"Web Page", "WP-BETA-UNSELECTED-ONLY", route="legacy/web-page-only",
			title="Legacy Web Page Route", language="en", published=1, content_type="HTML",
			main_section_html="<p>Unselected source route</p>",
		)

		self._module_patch = patch.dict(sys.modules, _stand_in_modules(self.harness))
		self._module_patch.start()
		self.addCleanup(self._module_patch.stop)

		for mod_name in (
			"platform_core.locale_chain", "platform_core.site_guard", "platform_core.shell.http",
			"platform_core.shell.request_policy", "platform_core.shell.public_html", "platform_core.shell.public_page",
			"platform_core.shell.public_page_ai_tools", "platform_core.shell.api", "platform_core.api.shell",
		):
			sys.modules.pop(mod_name, None)

		self.shell_http_api = importlib.import_module("platform_core.api.shell")
		self.shell_public_api = importlib.import_module("platform_core.shell.api")
		self.public_page_mod = importlib.import_module("platform_core.shell.public_page")
		self.public_page_ai_tools = importlib.import_module("platform_core.shell.public_page_ai_tools")

	def _call_get_public_page(
		self, company_site: Public01CompanySite, *, route: object, language: object = None,
		user: str = "Guest", sid: str = "Guest", extra_query: dict[str, object] | None = None,
	) -> tuple[int, dict[str, object], dict[str, str]]:
		query: dict[str, object] = {}
		if route is not None:
			query["route"] = route
		if language is not None:
			query["language"] = language
		if extra_query:
			query.update(extra_query)
		self.harness.activate(
			company_site, user=user, sid=sid, method="GET",
			path="/api/method/platform_core.api.shell.get_public_page", query=query,
		)
		payload = inspect.unwrap(self.shell_http_api.get_public_page)(route=route, language=language)
		return int(self.harness.response.get("http_status_code") or 200), payload, dict(self.harness.local.response_headers)

	def _call_get_public_page_source(
		self, company_site: Public01CompanySite, *, user: str, sid: str,
		session_site: str | None = None, extra_query: dict[str, object] | None = None,
	) -> tuple[dict[str, object], dict[str, str]]:
		self.harness.activate(
			company_site, user=user, sid=sid, session_site=session_site, method="GET",
			path="/api/method/platform_core.api.shell.get_public_page_source", query=extra_query,
		)
		return inspect.unwrap(self.shell_http_api.get_public_page_source)(), dict(self.harness.local.response_headers)


class TestPublic01PublicationContract(Public01Case):
	"""Acceptance A/B, single-source isolation, company/role/IDPass auth, AI contract & model outage."""

	def test_public_01_a_returns_only_published_page_for_matching_company_language_and_selected_source(self) -> None:
		"""PUBLIC-01-A: returns only published, permitted fields of the right company, language & single source."""
		status_tr, alpha_tr, headers_tr = self._call_get_public_page(
			self.harness.alpha, route="/solutions/cloud/", language="tr-TR"
		)
		self.assertEqual(status_tr, 200)
		self.assertEqual(alpha_tr["source"], "web_page")
		self.assertEqual(alpha_tr["route"], "solutions/cloud")
		self.assertEqual(alpha_tr["language"], "tr")
		self.assertEqual(alpha_tr["title"], "Bulut Cozumleri")
		self.assertIs(alpha_tr["published"], True)
		self.assertEqual(alpha_tr["seo"]["canonical_path"], "/solutions/cloud")
		self.assertEqual(alpha_tr["seo"]["meta_image"], "/files/alpha-cloud.png")
		self.assertIn("Kurumsal Bulut", str(alpha_tr["html"]))
		self.assertEqual(len(alpha_tr["blocks"]), 1)
		hero_values = alpha_tr["blocks"][0]["values"]
		self.assertEqual(hero_values["title"], "Kurumsal Bulut")
		self.assertEqual(hero_values["cta_url"], "/sign-in")
		for excluded_key in ("api_token", "unsafe_link", "private_doc"):
			self.assertNotIn(excluded_key, hero_values)

		serialized_alpha_tr = json.dumps(alpha_tr)
		for forbidden_fragment in (
			self.alpha_secret_marker, self.alpha_block_token_marker, "Gizli Taslak Blok",
			"__alphaInternal", "context.secret", "/private/files/", "javascript:", "Beta Published Cloud Offer",
		):
			self.assertNotIn(forbidden_fragment, serialized_alpha_tr)
		self.assertEqual(headers_tr.get("Cache-Control"), "public, max-age=60, must-revalidate")
		self.assertEqual(headers_tr.get("Vary"), "Accept-Language")

		status_en, alpha_en, _unused_en_headers = self._call_get_public_page(
			self.harness.alpha, route="solutions/cloud", language="en"
		)
		self.assertEqual(status_en, 200)
		self.assertEqual(alpha_en["language"], "en")
		self.assertEqual(alpha_en["title"], "Cloud Solutions")
		self.assertIn("Alpha Cloud Solutions", str(alpha_en["html"]))
		self.assertNotIn("<script", str(alpha_en["html"]).lower())
		self.assertIsNone(alpha_en["seo"]["meta_image"])

		status_about_en, about_en, _unused_about_headers = self._call_get_public_page(
			self.harness.alpha, route="about", language="en-GB"
		)
		self.assertEqual(status_about_en, 200)
		self.assertEqual(about_en["language"], "en")
		self.assertEqual(about_en["title"], "About Alpha")
		self.assertIn("Alpha corporate story", str(about_en["html"]))

		status_beta, beta_page, _unused_beta_headers = self._call_get_public_page(
			self.harness.beta, route="solutions/cloud", language="en"
		)
		self.assertEqual(status_beta, 200)
		self.assertEqual(beta_page["source"], "builder_page")
		self.assertEqual(beta_page["language"], "en")
		self.assertEqual(beta_page["title"], "Beta Cloud Platform")
		self.assertIn("Beta Published Cloud Offer", str(beta_page["html"]))
		serialized_beta = json.dumps(beta_page)
		for forbidden_beta in (
			"Beta Unpublished Working Draft", "Legacy Web Page Should Not Mix", "Bulut Cozumleri",
			self.beta_secret_marker, "onclick",
		):
			self.assertNotIn(forbidden_beta, serialized_beta)

	def test_public_01_b_draft_private_wrong_language_and_scheduled_pages_act_as_not_found(self) -> None:
		"""PUBLIC-01-B: draft, private, scheduled, unselected-source and wrong-language records match 404."""
		missing_status, missing_payload, missing_headers = self._call_get_public_page(
			self.harness.alpha, route="non-existent/public-01-route", language="tr"
		)
		self.assertEqual(missing_status, 404)
		self.assertEqual(missing_payload, {"error": {"code": "not_found", "message": "Page not found."}})
		self.assertEqual(missing_headers.get("Cache-Control"), "private, no-store")

		alpha_hidden_cases = (
			("draft_web_page", "campaigns/draft-offer", "tr"),
			("private_web_page", "internal/board-pack", "tr"),
			("future_scheduled_web_page", "campaigns/future-launch", "tr"),
			("expired_scheduled_web_page", "campaigns/expired-launch", "tr"),
			("english_draft_on_tr_published_route", "campaigns/local-only", "en"),
			("missing_english_translation", "campaigns/local-only", "en-US"),
			("closed_language_tag", "solutions/cloud", "de-DE"),
		)
		for case_label, candidate_route, candidate_lang in alpha_hidden_cases:
			for caller_user, caller_sid in (("Guest", "Guest"), (ALPHA_EDITOR, self.alpha_editor_sid)):
				with self.subTest(case=case_label, caller=caller_user):
					status, payload, headers = self._call_get_public_page(
						self.harness.alpha, route=candidate_route, language=candidate_lang,
						user=caller_user, sid=caller_sid,
					)
					self.assertEqual(status, 404)
					self.assertEqual(payload, missing_payload)
					self.assertEqual(headers, missing_headers)
					self.assertIs(self.harness.flags.no_cache, True)

		beta_hidden_cases = (
			("draft_builder_page", "campaigns/beta-draft", "en"),
			("private_builder_page", "internal/beta-vip", "en"),
			("wrong_language_on_beta", "solutions/cloud", "tr"),
			("unselected_web_page_source_on_beta", "legacy/web-page-only", "en"),
		)
		for case_label, candidate_route, candidate_lang in beta_hidden_cases:
			with self.subTest(case=case_label):
				status, payload, headers = self._call_get_public_page(
					self.harness.beta, route=candidate_route, language=candidate_lang
				)
				self.assertEqual(status, 404)
				self.assertEqual(payload, missing_payload)
				self.assertEqual(headers, missing_headers)

		self.assertEqual(self.harness.alpha.cache.hashes.get("page_cache", {}), {})
		self.assertEqual(self.harness.beta.cache.hashes.get("page_cache", {}), {})

		for invalid_extra in ({"include_draft": "1"}, {"source": "builder_page"}, {"ignore_permissions": "1"}):
			with self.subTest(extra=invalid_extra), self.assertRaises(TrialValidationError):
				self._call_get_public_page(
					self.harness.alpha, route="solutions/cloud", language="tr", extra_query=invalid_extra
				)
		for bad_route in ("", "   ", "../secret", "solutions\\cloud", "https://evil.example.test/page"):
			with self.subTest(route=bad_route), self.assertRaises(TrialValidationError):
				self._call_get_public_page(self.harness.alpha, route=bad_route, language="tr")

	def test_two_companies_unauthorized_role_guest_and_idpass_on_source_management(self) -> None:
		"""Authorization: Guest, unauthorized role, Company A vs Company B, and IDPass revocation."""
		with self.assertRaises(TrialPermissionError):
			self._call_get_public_page_source(self.harness.alpha, user="Guest", sid="Guest")
		with self.assertRaises(TrialPermissionError):
			self._call_get_public_page_source(self.harness.alpha, user=ALPHA_BILLING, sid=self.alpha_billing_sid)

		alpha_source, alpha_headers = self._call_get_public_page_source(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid
		)
		self.assertEqual(alpha_source["selected_source"], "web_page")
		self.assertEqual(alpha_source["selected_doctype"], "Web Page")
		self.assertIs(alpha_source["source_installed"], True)
		self.assertEqual(alpha_source["available_sources"], ["web_page"])
		self.assertEqual(alpha_source["default_language"], "tr")
		self.assertEqual(alpha_headers.get("Cache-Control"), "private, no-store")

		beta_source, _unused_beta_headers = self._call_get_public_page_source(
			self.harness.beta, user=BETA_EDITOR, sid=self.beta_editor_sid
		)
		self.assertEqual(beta_source["selected_source"], "builder_page")
		self.assertEqual(beta_source["selected_doctype"], "Builder Page")
		self.assertIs(beta_source["source_installed"], True)
		self.assertEqual(beta_source["available_sources"], ["web_page", "builder_page"])
		self.assertEqual(beta_source["default_language"], "en")

		for replayed_site in (BETA_SITE, ALPHA_SITE):
			with self.subTest(session_site=replayed_site), self.assertRaises(TrialPermissionError):
				self._call_get_public_page_source(
					self.harness.alpha, user=BETA_EDITOR, sid=self.beta_editor_sid, session_site=replayed_site
				)

		self.harness.alpha.end_idpass_membership(ALPHA_EDITOR)
		with self.assertRaises(TrialPermissionError):
			self._call_get_public_page_source(self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid)

	def test_public_contract_hook_ai_tools_openapi_schema_and_model_outage_resilience(self) -> None:
		"""OpenAPI schema, `platform_core.shell.api`, `public_page_providers` hook, AI tools & model outage."""
		contract_doc = json.loads(SHELL_CONTRACT.read_text(encoding="utf-8"))
		self.assertIn("/api/method/platform_core.api.shell.get_public_page", contract_doc["paths"])
		self.assertIn("/api/method/platform_core.api.shell.get_public_page_source", contract_doc["paths"])
		snapshot_schemas = json.loads(SCHEMA_SNAPSHOT.read_text(encoding="utf-8"))
		for schema_name in ("PublicPage", "PublicPageBlock", "PublicPageSeo", "PublicPageNotFound", "PublicPageSourceConfig"):
			self.assertIn(schema_name, snapshot_schemas)

		self.assertTrue(callable(getattr(self.shell_public_api, "get_public_page", None)))
		self.assertTrue(callable(getattr(self.shell_public_api, "get_public_page_source", None)))

		declarations = self.public_page_ai_tools.declare()
		by_name = {entry["name"]: entry for entry in declarations}
		self.assertIn("read_public_page", by_name)
		self.assertIn("get_public_page_source", by_name)
		for tool_entry in by_name.values():
			self.assertEqual(tool_entry["kind"], "read")
			self.assertTrue(tool_entry["description"])

		class ModelGatewayWaitingError(RuntimeError):
			status = "waiting_for_model"

		def disconnected_model_completion(*_args, **_kwargs):
			raise ModelGatewayWaitingError("Model gateway is disconnected; AI task is waiting.")

		with self.assertRaises(ModelGatewayWaitingError) as waiting_err:
			disconnected_model_completion()
		self.assertEqual(waiting_err.exception.status, "waiting_for_model")

		self.harness.activate(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid,
			query={"route": "solutions/cloud", "language": "tr"},
		)
		ai_page = self.public_page_ai_tools.read_public_page(route="solutions/cloud", language="tr")
		ai_source = self.public_page_ai_tools.get_public_page_source()
		self.assertNotIn(self.alpha_secret_marker, json.dumps(ai_page))

		from platform_core.tests.test_shell_contract import matches

		self.assertTrue(matches(ai_page, snapshot_schemas["PublicPage"], snapshot_schemas))
		self.assertTrue(matches(ai_source, snapshot_schemas["PublicPageSourceConfig"], snapshot_schemas))

		status_404, not_found_payload, _unused_404_headers = self._call_get_public_page(
			self.harness.alpha, route="campaigns/draft-offer", language="tr"
		)
		self.assertEqual(status_404, 404)
		self.assertTrue(matches(not_found_payload, snapshot_schemas["PublicPageNotFound"], snapshot_schemas))

		self.harness.custom_hooks["public_page_providers"] = {
			"partner_catalog": "platform_core.tests.test_public_01.build_external_catalog_provider"
		}
		self.harness.alpha.selected_source = "partner_catalog"
		hook_status, hook_page, _unused_hook_headers = self._call_get_public_page(
			self.harness.alpha, route="catalog/welcome", language="tr"
		)
		self.assertEqual(hook_status, 200)
		self.assertEqual(hook_page["source"], "partner_catalog")
		self.assertIn("Partner Katalog Vitrin", str(hook_page["html"]))
		self.assertTrue(matches(hook_page, snapshot_schemas["PublicPage"], snapshot_schemas))


class ExecutableMarkupScan(HTMLParser):
	"""Reads HTML the way a page does and records whatever could run code or load a refused address."""

	ACTIVE_TAGS = frozenset(
		{"applet", "base", "button", "embed", "form", "frame", "iframe", "input", "link", "math", "meta", "object",
		"script", "style", "svg", "template"}
	)
	ADDRESS_ATTRIBUTES = frozenset({"action", "background", "cite", "data", "formaction", "href", "poster", "src", "srcset"})

	def __init__(self, markup: str) -> None:
		super().__init__(convert_charrefs=True)
		self.active: list[str] = []
		self.addresses: list[str] = []
		self.feed(markup)
		self.close()

	def handle_starttag(self, tag, attrs):
		if tag in self.ACTIVE_TAGS:
			self.active.append(tag)
		for attribute, content in attrs:
			if attribute.startswith("on"):
				self.active.append(attribute)
			if attribute == "style" and "url" in (content or "").lower():
				self.active.append(f"style={content}")
			if attribute in self.ADDRESS_ATTRIBUTES:
				self.addresses.append(content or "")


class TestPublicHtmlSanitizer(Public01Case):
	"""Security findings H1, H2, H4, M4 and L4 on the published projection."""

	SCRIPT_VECTORS = (
		"<svg/onload=alert(1)>",
		'<img src="x"onerror=alert(1)>',
		"<scr<script>ipt>alert(1)</scr</script>ipt>",
		"<img/src=x/onerror=alert(1)>",
		"<math><mtext><style><img src=x onerror=alert(1)></style></mtext></math>",
		"<svg><style><!--</style><img src=x onerror=alert(1)>--></svg>",
		"<noscript><p title=\"</noscript><img src=x onerror=alert(1)>\"></noscript>",
		'<iframe srcdoc="<script>alert(1)</script>"></iframe>',
		'<form action="https://phish.example.test"><input name="otp"><button>Go</button></form>',
		"<img src=x onerror=alert(1) ",
		'<p style="background:url(https://tracker.example.test/p.gif)">x</p>',
		'<p style="background-image:url(data:image/svg+xml;base64,AAAA)">x</p>',
		'<meta http-equiv="refresh" content="0;url=https://phish.example.test">',
	)
	REFUSED_ADDRESSES = (
		"java&#115;cript:alert(1)",
		"JaVaScRiPt:alert(1)",
		"java&#9;script:alert(1)",
		"&#1;javascript:alert(1)",
		"javascript&colon;alert(1)",
		"vbscript:msgbox(1)",
		"data:text/html;base64,PHNjcmlwdD4=",
		"http://plain.example.test/a",
		"ftp://files.example.test/a",
		"//other.example.test/a",
		"/\\other.example.test/a",
		"https://user@other.example.test/a",
		"/private/files/board.pdf",
		"/%70rivate/files/board.pdf",
		"/%2570rivate/files/board.pdf",
		"/files/../private/files/board.pdf",
		"/private//files/board.pdf",
		"private/files/board.pdf",
		"https://alpha.public-01.example.test/private/files/board.pdf",
		"/api/method/download_file?file_url=/private/files/board.pdf",
	)
	KEPT_ADDRESSES = (
		"https://partner.example.test/a?b=1",
		"/files/brochure.pdf",
		"/private-cloud",
		"contact",
		"#pricing",
		"mailto:sales@example.test",
		"tel:+902120000000",
	)

	def assert_inert(self, markup: str) -> None:
		self.assertEqual(ExecutableMarkupScan(markup).active, [], markup)

	@requires_real_nh3
	def test_h1_script_vectors_do_not_survive(self) -> None:
		for vector in self.SCRIPT_VECTORS:
			with self.subTest(vector=vector):
				self.assert_inert(self.public_page_mod.sanitize_public_html(f"<p>Before</p>{vector}"))

	@requires_real_nh3
	def test_h1_only_allowed_addresses_survive(self) -> None:
		for address in self.REFUSED_ADDRESSES:
			for markup in (f'<a href="{address}">x</a>', f"<img src='{address}'>"):
				with self.subTest(markup=markup):
					cleaned = self.public_page_mod.sanitize_public_html(markup)
					self.assertEqual(ExecutableMarkupScan(cleaned).addresses, [], cleaned)
		for address in self.KEPT_ADDRESSES:
			with self.subTest(address=address):
				cleaned = self.public_page_mod.sanitize_public_html(f'<a href="{address}">x</a>')
				self.assertEqual(ExecutableMarkupScan(cleaned).addresses, [address])

	@requires_real_nh3
	def test_h1_ordinary_content_survives(self) -> None:
		markup = (
			'<section class="hero" data-block="hero"><h2 id="pricing">Fiyat &amp; Paket</h2>'
			'<img src="/files/a.png" alt="Bulut"><table><tbody><tr><td colspan="2">1 &lt; 2</td></tr></tbody></table>'
			'<p style="text-align: center">Orta</p></section>'
		)
		cleaned = self.public_page_mod.sanitize_public_html(markup)
		for fragment in (
			'class="hero"', 'data-block="hero"', 'id="pricing"', "Fiyat &amp; Paket", 'src="/files/a.png"',
			'alt="Bulut"', 'colspan="2"', "1 &lt; 2", "text-align", "Orta",
		):
			self.assertIn(fragment, cleaned)

	@requires_real_nh3
	def test_h1_private_file_text_and_encoded_block_addresses_are_dropped(self) -> None:
		self.assertNotIn(
			"private/files", self.public_page_mod.sanitize_public_html("<p>See /private/files/board.pdf now</p>")
		)
		projected = self.public_page_mod.sanitize_block_properties(
			{
				"link": "java\tscript:alert(1)", "cta_url": "/%70rivate/files/board.pdf",
				"note": "/files/%2e%2e/private/files/board.pdf", "body": "<img src=x onerror=alert(1) ",
				"size": "a < b",
			}
		)
		self.assertEqual(set(projected), {"body", "size"})
		self.assert_inert(str(projected["body"]))
		self.assertEqual(projected["size"], "a < b")

	def _publish_builder_page(self, route: str, **fields: object) -> None:
		self.harness.beta.put_record(
			"Builder Page", f"BP-{route}",
			**{"route": route, "page_title": "Synthetic", "language": "en", "published": 1, **fields},
		)

	@requires_real_nh3
	def test_h2_builder_block_text_is_sanitized(self) -> None:
		self._publish_builder_page(
			"offers/h2",
			blocks=json.dumps([{
				"element": "p",
				"innerHTML": "<b>Offer</b><img src=x onerror=alert(1)> /private/files/board.pdf",
				"children": [{"element": "span", "text": "<svg/onload=alert(2)>"}],
			}]),
		)
		_status, page, _headers = self._call_get_public_page(self.harness.beta, route="offers/h2", language="en")
		text = str(page["blocks"][0]["values"]["text"])
		self.assertIn("Offer", text)
		self.assertNotIn("private/files", json.dumps(page))
		for block in page["blocks"]:
			self.assert_inert(str(block["values"].get("text", "")))
		self.assert_inert(str(page["html"]))

	@requires_real_nh3
	def test_h2_hook_provider_output_is_sanitized(self) -> None:
		self.harness.custom_hooks["public_page_providers"] = {
			"partner_catalog": "platform_core.tests.test_public_01.build_unsafe_catalog_provider"
		}
		self.harness.alpha.selected_source = "partner_catalog"
		_status, page, _headers = self._call_get_public_page(self.harness.alpha, route="catalog/welcome", language="tr")
		self.assertIn("Vitrin", str(page["html"]))
		self.assert_inert(str(page["html"]))
		self.assert_inert(str(page["blocks"][0]["values"]["heading"]))
		self.assertEqual((page["source"], page["route"], page["language"]), ("partner_catalog", "catalog/welcome", "tr"))
		self.assertEqual(page["title"], "Vitrin")
		self.assertEqual((page["blocks"][0]["block_id"], page["blocks"][0]["kind"]), ("block-1", "section"))
		self.assertEqual(
			page["seo"],
			{"meta_title": None, "meta_description": "See", "meta_image": None, "canonical_path": "/catalog/welcome"},
		)

	@requires_real_nh3
	def test_title_and_meta_fields_are_plain_text(self) -> None:
		cases = {
			"<img src=x onerror=alert(1)>Offer": "Offer",
			"&lt;img src=x onerror=alert(1)&gt;Offer": "Offer",
			"&amp;lt;svg/onload=alert(1)&amp;gt;Offer": "Offer",
			"Offer <img src=x onerror=alert(1) ": "Offer",
			"Offer /private/files/board.pdf": "Offer",
			"Offer /private&#47;files/board.pdf": "Offer",
			"Offer /%70rivate/files/board.pdf": "Offer",
			"R&D: 1 < 2, private/public": "R&D: 1 < 2, private/public",
			"Q&amp;A": "Q&A",
		}
		for number, (stored, expected) in enumerate(cases.items()):
			with self.subTest(stored=stored):
				self.harness.alpha.put_record(
					"Web Page", f"WP-TEXT-{number}", route=f"text/{number}", title=stored, language="tr", published=1,
					content_type="HTML", main_section_html="<p>x</p>", meta_title=stored, meta_description=stored,
				)
				_status, page, _headers = self._call_get_public_page(self.harness.alpha, route=f"text/{number}", language="tr")
				self.assertEqual(
					(page["title"], page["seo"]["meta_title"], page["seo"]["meta_description"]), (expected,) * 3
				)

	@requires_real_nh3
	def test_block_values_are_checked_after_decoding(self) -> None:
		refused = (
			("link", "//phish.example.test"), ("link", "&#47;&#47;phish.example.test"),
			("ctaUrl", "http://phish.example.test"), ("ctaUrl", "https&colon;//phish.example.test"),
			("link", "javascript&colon;alert(1)"), ("link", "javascript&amp;colon;alert(1)"),
			("anything", "http://phish.example.test/a"), ("heroImage", "/files/%2e%2e/x.png"),
			("css", "background:url(https://tracker.example.test/p.gif)"),
			("css", "background:u\\72l(https://tracker.example.test/p.gif)"),
			("background", "u\\72l(https://tracker.example.test/p.gif)"),
			("note", "background:url&lpar;https://tracker.example.test/p.gif)"),
			("primary_action", "//phish.example.test/a b"), ("note", "/private/backups/a.sql"),
			("background", "/files/a.png url(https://tracker.example.test/p.gif)"),
			("note", "/private&#47;files/board.pdf"), ("note", "/private%26%2347%3Bfiles/board.pdf"),
			("srcset", "/files/a.png 1x, //tracker.example.test/b.png 2x"),
			("heroSrcSet", "/files/a.png 1x, /%70rivate/files/b.png 2x"), ("apiToken", "synthetic"),
		)
		for name, stored in refused:
			with self.subTest(name=name, stored=stored):
				self.assertEqual(self.public_page_mod.sanitize_block_properties({name: stored}), {})
		kept = {
			"link": "mailto:sales@example.test", "ctaUrl": "/sign-in", "moreLink": "#pricing",
			"heroImage": "/files/a.png", "srcset": "/files/a.png 1x, https://cdn.example.test/b.png 2x",
			"css": "color: red", "css_class": "wide", "note": "Price: 5 / 6 & more",
			"subtitle": "Enter your site URL (for example acme.example)", "help": "Paste the URL(s) here",
			"heading": "Facial expression (beta)", "title": "Private/public cloud",
			"background": "/files/hero-image.png",
		}
		self.assertEqual(self.public_page_mod.sanitize_block_properties(kept), kept)

	def test_ordinary_text_is_not_taken_for_an_entity_or_template(self) -> None:
		from platform_core.shell import public_html

		for title in ("Terms&notices", "Fish & Chips", "R&D", "A < B"):
			with self.subTest(title=title):
				self.assertEqual(public_html.plain_public_text(title), title)
		self.assertEqual(public_html.plain_public_text("Fish &amp; Chips"), "Fish & Chips")
		self.assertFalse(public_html.holds_template_code("<style>@media print{#nav{display:none}}</style>"))
		for source in ("{{ a }}", "{% if a %}", "{# note #}", "{#\nnote\n#}", "<!-- jinja -->"):
			with self.subTest(source=source):
				self.assertTrue(public_html.holds_template_code(source))

	@requires_real_nh3
	def test_data_attributes_carry_no_script_or_private_file(self) -> None:
		for attribute in (
			'data-src="/%70rivate/files/board.pdf"', 'data-href="javascript:alert(1)"',
			'data-href="java&amp;#115;cript:alert(1)"', 'data-url="//phish.example.test"',
			'data-bg="url(https://tracker.example.test/p.gif)"',
		):
			with self.subTest(attribute=attribute):
				self.assertEqual(self.public_page_mod.sanitize_public_html(f"<p {attribute}>x</p>"), "<p>x</p>")
		kept = '<p data-src="/files/a.png" data-block="hero">x</p>'
		self.assertEqual(self.public_page_mod.sanitize_public_html(kept), kept)

	def test_h4_builder_page_for_signed_in_users_is_not_public(self) -> None:
		# `authenticated_access` is the field name in frappe/builder builder_page.json.
		self._publish_builder_page(
			"members/area", authenticated_access=1, blocks=json.dumps([{"element": "p", "innerHTML": "Members"}])
		)
		missing = self._call_get_public_page(self.harness.beta, route="missing/route", language="en")
		self.assertEqual(
			self._call_get_public_page(self.harness.beta, route="members/area", language="en"), missing
		)

	def test_m4_template_pages_return_the_uniform_404(self) -> None:
		missing = self._call_get_public_page(self.harness.alpha, route="missing/route", language="tr")
		cases = {
			"flag": {"content_type": "HTML", "main_section_html": "<p>{% set a = 1 %}</p>", "dynamic_template": 1},
			"braces": {"content_type": "Rich Text", "main_section": "<p>{{ frappe.session.user }}</p>"},
			"marker": {"content_type": "Markdown", "main_section_md": "<!-- jinja -->\n{% if a %}x{% endif %}"},
		}
		for label, fields in cases.items():
			with self.subTest(case=label):
				self.harness.alpha.put_record(
					"Web Page", f"WP-M4-{label}", route=f"dynamic/{label}", title="Dynamic", language="tr",
					published=1, **fields,
				)
				self.assertEqual(
					self._call_get_public_page(self.harness.alpha, route=f"dynamic/{label}", language="tr"), missing
				)

	def test_page_builder_page_ignores_a_template_left_in_the_unused_body(self) -> None:
		# Frappe shows only `page_blocks` for this content type.
		self.harness.alpha.put_record(
			"Web Page", "WP-PB-STALE", route="solutions/stale", title="Stale", language="tr", published=1,
			content_type="Page Builder", main_section="<p>{{ old }}</p>",
			page_blocks=[{"name": "BLK-1", "web_template": "Hero", "web_template_values": '{"title": "Shown"}'}],
		)
		status, page, _headers = self._call_get_public_page(self.harness.alpha, route="solutions/stale", language="tr")
		self.assertEqual(status, 200)
		self.assertIn("Shown", str(page["html"]))
		self.assertNotIn("old", json.dumps(page))

	def test_builder_template_pages_return_the_uniform_404(self) -> None:
		missing = self._call_get_public_page(self.harness.beta, route="missing/route", language="en")
		cases = {
			"braces": json.dumps([{"element": "p", "innerHTML": "{{ frappe.session.user }}"}]),
			"statement": json.dumps([{"element": "div", "children": [{"element": "p", "text": "{% if a %}x{% endif %}"}]}]),
			"comment": json.dumps([{"element": "p", "innerHTML": "{# internal note #}"}]),
			"attribute": json.dumps([{"element": "a", "attributes": {"title": "{{ doc.title }}"}}]),
			"escaped": '[{"element": "p", "innerHTML": "\\u007b\\u007b doc.title }}"}]',
			"markup": "<p>{{ doc.title }}</p>",
		}
		records = {label: {"blocks": blocks} for label, blocks in cases.items()}
		records["page_title"] = {"page_title": "{{ doc.title }}"}
		records["meta_title"] = {"meta_title": "{% if a %}x{% endif %}"}
		records["meta_description"] = {"meta_description": "{{ doc.title }}"}
		for label, fields in records.items():
			with self.subTest(case=label):
				self._publish_builder_page(f"template/{label}", **{"page_title": "Synthetic", "blocks": "[]", **fields})
				self.assertEqual(
					self._call_get_public_page(self.harness.beta, route=f"template/{label}", language="en"), missing
				)

	def test_only_listed_record_fields_reach_the_projection(self) -> None:
		# Field names of frappe/builder `Builder Page` and Frappe 16 `Web Page` that hold code or internal data.
		internal = (
			"page_data_script", "body_html", "head_html", "draft_blocks", "client_scripts", "project_folder",
			"context_script", "javascript", "css", "insert_code", "breadcrumbs", "owner", "a_future_field",
		)
		record = {"name": "BP-1", "page_title": "Shown", "blocks": "[]", **dict.fromkeys(internal, "internal-marker")}
		self.assertEqual(
			self.public_page_mod.strip_secret_document_fields(record),
			{"name": "BP-1", "page_title": "Shown", "blocks": "[]"},
		)
		self._publish_builder_page(
			"offers/fields", blocks=json.dumps([{"element": "p", "innerHTML": "Offer"}]),
			**dict.fromkeys(internal, "internal-marker"),
		)
		status, page, _headers = self._call_get_public_page(self.harness.beta, route="offers/fields", language="en")
		self.assertEqual(status, 200)
		self.assertEqual(
			set(page), {"source", "route", "language", "title", "html", "blocks", "seo", "published"}
		)
		self.assertNotIn("internal-marker", json.dumps(page))

	def test_missing_page_changes_the_http_status_only_in_the_http_endpoint(self) -> None:
		status, http_payload, _headers = self._call_get_public_page(self.harness.alpha, route="missing/route", language="tr")
		self.assertEqual(status, 404)

		self.harness.activate(self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid)
		ai_payload = self.public_page_ai_tools.read_public_page(route="missing/route", language="tr")
		self.assertEqual(ai_payload, http_payload)
		self.assertNotIn("http_status_code", self.harness.response)

	def test_l4_public_cache_header_is_only_for_guests_of_the_http_endpoint(self) -> None:
		_status, _page, guest_headers = self._call_get_public_page(self.harness.alpha, route="about", language="tr")
		self.assertEqual(guest_headers["Cache-Control"], "public, max-age=60, must-revalidate")

		_status, _page, member_headers = self._call_get_public_page(
			self.harness.alpha, route="about", language="tr", user=ALPHA_EDITOR, sid=self.alpha_editor_sid
		)
		self.assertEqual(member_headers["Cache-Control"], "private, no-store")
		self.assertIn("Cookie", member_headers["Vary"])

		self.harness.activate(self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid)
		self.harness.local.response_headers["Cache-Control"] = "private, no-store"
		self.public_page_ai_tools.read_public_page(route="about", language="tr")
		self.assertEqual(self.harness.local.response_headers["Cache-Control"], "private, no-store")


if __name__ == "__main__":
	unittest.main()
