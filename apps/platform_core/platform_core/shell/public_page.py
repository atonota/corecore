# SPDX-License-Identifier: MIT
"""CC-P618 (PUBLIC-01): headless publication contract for public pages.

Frappe 16 (`Frappe 16.56.0` in `frappe/erpnext:v16.55.0`) renders server-side `Web Page` (including
`Page Builder` blocks) and optional `frappe/builder` (`Builder Page`), while raw document RPC routes
stay closed to guests and expose draft or internal fields to editors. This thin adapter projects
only published, guest-public, permitted fields for the active company site, open language and single
selected source (`web_page`, `builder_page`, or `public_page_providers` hook), returning a uniform
non-cached 404 for draft, scheduled, private, unselected-source or wrong-language records, and
protecting `get_public_page_source` with session, `SiteGuard`, IDPass membership and role checks.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import NoReturn, Protocol

import frappe

from platform_core.locale_chain import DEFAULT_LANGUAGE_TAG, OPEN_LANGUAGES, parse_language_tag
from platform_core.shell.http import no_store, require_session
from platform_core.shell.public_html import (
	holds_template_code,
	is_safe_named_value,
	plain_public_text,
	sanitize_public_html,
	sanitize_public_text,
	sanitize_public_url,
	snake_name,
)
from platform_core.site_guard import normalize_site_name, verify_current_request

TRANSLATION_CONTEXT = "platform_core.shell.public_page"
WEB_PAGE_SOURCE = "web_page"
BUILDER_PAGE_SOURCE = "builder_page"
WEB_PAGE_DOCTYPE = "Web Page"
BUILDER_PAGE_DOCTYPE = "Builder Page"
CONTENT_TRANSLATION_DOCTYPE = "PLT Content Translation"
ACCESS_RULE_DOCTYPE = "PLT Access Rule"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
TENANT_SETTINGS_DOCTYPE = "PLT Tenant Settings"
SYSTEM_SETTINGS_DOCTYPE = "System Settings"
WEBSITE_SETTINGS_DOCTYPE = "Website Settings"

PUBLIC_PAGE_SOURCE_CONFIG_KEY = "public_page_source"
PUBLIC_PAGE_PROVIDER_HOOK = "public_page_providers"
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
KEYCLOAK_ONLY_KEY = "identity_keycloak_only"
OTHER_ISSUER_KEY = "identity_oidc_issuer"

AUTHORIZED_SOURCE_ROLES: frozenset[str] = frozenset(
	{"System Manager", "Tenant Admin", "Website Manager", "Website Editor"}
)
ALLOWED_BUILDER_TAGS: frozenset[str] = frozenset(
	{"article", "aside", "div", "footer", "h1", "h2", "h3", "h4", "header", "main", "nav", "p", "section", "span"}
)

# `authenticated_access` is the frappe/builder field. Frappe 16 `Web Page` has no such field. The other
# names cover custom fields of a site.
PRIVATE_RECORD_FLAGS = ("authenticated_access", "is_private", "private", "login_required", "authenticated_only")

# Only these record fields may reach the projection. New and custom fields stay out until they are listed.
PROJECTED_RECORD_FIELDS = frozenset({
	"name", "route", "language", "locale", "title", "page_title", "content_type", "dynamic_template", "page_blocks",
	"main_section", "main_section_html", "main_section_md", "blocks", "meta_title", "meta_description", "meta_image",
})

MAX_ROUTE_LENGTH = 255
MAX_BLOCK_ID_LENGTH = 140
MAX_ROUTE_CANDIDATES = 50
ROUTE_SEGMENT_SHAPE = re.compile(r"[A-Za-z0-9._~-]+")
SOURCE_KEY_SHAPE = re.compile(r"[a-z][a-z0-9_]{1,63}")
BLOCK_IDENTIFIER_SHAPE = re.compile(r"[A-Za-z0-9_.:-]{1,140}")
BLOCK_PROPERTY_NAME_SHAPE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")

SECRET_FIELD_PATTERN = re.compile(
	r"(^|_|-)(password|passwd|pwd|passphrase|secret|secrets|secretkey|clientsecret|token|accesstoken"
	r"|key|keys|apikey|credential|credentials|authorization|otp|signature|salt|cookie|sid|pem)($|_|-)"
)

PUBLIC_PAGE_CACHE_HEADERS: dict[str, str] = {
	"Cache-Control": "public, max-age=60, must-revalidate",
	"Vary": "Accept-Language",
	"X-Content-Type-Options": "nosniff",
}
NOT_FOUND_HEADERS: dict[str, str] = {
	"Cache-Control": "private, no-store",
	"Vary": "Accept-Language",
	"X-Content-Type-Options": "nosniff",
}

NOT_FOUND_MESSAGE = "Page not found."
DENIED_SOURCE_MESSAGE = "No permission to read public page publication settings."
INVALID_ROUTE_MESSAGE = "Enter a valid public page route."
INVALID_LANGUAGE_MESSAGE = "Enter a valid language tag."
INVALID_SOURCE_MESSAGE = "The configured public page source is not valid."

PublicScalar = str | int | float | bool | None
URL_PROPERTY_SUFFIXES = ("_url", "_image", "_path", "_href", "_src")
URL_PROPERTY_NAMES = frozenset({"url", "href", "src", "image"})


def is_secret_public_field(fieldname: str, fieldtype: str | None = None) -> bool:
	"""Return True when a field name or Frappe fieldtype carries credentials or internal secrets."""
	if fieldtype == "Password":
		return True
	lowered = (fieldname or "").strip().lower()
	return not lowered or lowered.startswith("_") or bool(SECRET_FIELD_PATTERN.search(lowered))


def strip_secret_document_fields(raw_fields: Mapping[str, object], meta: object = None) -> dict[str, object]:
	"""Return the listed fields of `raw_fields` without `Password`, hidden-level and secret keys."""
	excluded_names: set[str] = set()
	fieldtypes: dict[str, str] = {}
	for field_meta in getattr(meta, "fields", None) or ():
		fname = getattr(field_meta, "fieldname", None)
		if isinstance(fname, str):
			fieldtypes[fname] = str(getattr(field_meta, "fieldtype", "") or "")
			permlevel = getattr(field_meta, "permlevel", 0) or 0
			if isinstance(permlevel, int) and permlevel > 0:
				excluded_names.add(fname)
	return {
		field_key: field_entry
		for field_key, field_entry in raw_fields.items()
		if field_key in PROJECTED_RECORD_FIELDS
		and field_key not in excluded_names
		and not is_secret_public_field(field_key, fieldtypes.get(field_key))
	}


def _is_url_property(prop_name: str) -> bool:
	name = snake_name(prop_name)
	return name.endswith(URL_PROPERTY_SUFFIXES) or name in URL_PROPERTY_NAMES


def sanitize_block_properties(raw_properties: Mapping[str, object]) -> dict[str, PublicScalar]:
	"""Project only safe public scalar block properties, omitting secrets, handlers and private URLs."""
	projected: dict[str, PublicScalar] = {}
	for prop_name, prop_entry in raw_properties.items():
		if not isinstance(prop_name, str) or not BLOCK_PROPERTY_NAME_SHAPE.fullmatch(prop_name):
			continue
		lowered_name = prop_name.lower()
		if lowered_name.startswith("on") or lowered_name in {"script", "style", "raw_script"}:
			continue
		if is_secret_public_field(prop_name) or is_secret_public_field(snake_name(prop_name)):
			continue
		if prop_entry is None or isinstance(prop_entry, bool | int):
			projected[prop_name] = prop_entry
		elif isinstance(prop_entry, float) and math.isfinite(prop_entry):
			projected[prop_name] = prop_entry
		elif isinstance(prop_entry, str):
			if not is_safe_named_value(prop_name, prop_entry):
				continue
			if _is_url_property(prop_name):
				safe_target = sanitize_public_url(prop_entry)
				if safe_target is not None:
					projected[prop_name] = safe_target
			else:
				projected[prop_name] = sanitize_public_text(prop_entry)
	return projected


def normalize_public_route(raw_route: object) -> str | None:
	"""Normalize a public route slug (`/` -> `index`, `/a/b/` -> `a/b`) or return None when invalid."""
	if not isinstance(raw_route, str):
		return None
	trimmed = raw_route.strip()
	if not trimmed or len(trimmed) > MAX_ROUTE_LENGTH or any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed):
		return None
	if any(bad in trimmed for bad in ("\\", "?", "#", ":", "//")):
		return None
	stripped = trimmed.strip("/")
	if not stripped:
		return "index"
	segments = stripped.split("/")
	if any(not seg or seg in {".", ".."} or not ROUTE_SEGMENT_SHAPE.fullmatch(seg) for seg in segments):
		return None
	return "/".join(segments)


def _clean_block_identifier(raw_identifier: object, fallback_index: int) -> str:
	if isinstance(raw_identifier, str):
		candidate = raw_identifier.strip()
		if candidate and len(candidate) <= MAX_BLOCK_ID_LENGTH and BLOCK_IDENTIFIER_SHAPE.fullmatch(candidate):
			return candidate
	return f"block-{fallback_index}"


def _clean_block_kind(raw_kind: object, default_kind: str = "section") -> str:
	if isinstance(raw_kind, str):
		candidate = raw_kind.strip().replace(" ", "_")
		if candidate and len(candidate) <= MAX_BLOCK_ID_LENGTH and BLOCK_IDENTIFIER_SHAPE.fullmatch(candidate):
			return candidate.lower()
	return default_kind


def _truthy_flag(raw_flag: object) -> bool:
	if isinstance(raw_flag, bool):
		return raw_flag
	if isinstance(raw_flag, int | float):
		return bool(int(raw_flag))
	return isinstance(raw_flag, str) and raw_flag.strip().lower() in {"1", "true", "yes"}


def _translation_key(doctype: str, record_name: str, fieldname: str, language_tag: str) -> str:
	return hashlib.sha256(f"{doctype}\0{record_name}\0{fieldname}\0{language_tag}".encode("utf-8")).hexdigest()


def _source_digest(source_text: str) -> str:
	return hashlib.sha256(source_text.encode("utf-8")).hexdigest()


def apply_public_page_headers() -> None:
	"""Let shared caches keep a 200 reply of the HTTP endpoint, but only when the caller is a guest."""
	headers = getattr(getattr(frappe, "local", None), "response_headers", None)
	if not isinstance(headers, dict):
		return
	headers.update(PUBLIC_PAGE_CACHE_HEADERS)
	if frappe.session.user != "Guest":
		no_store()


def apply_not_found_headers() -> None:
	"""Mark a 404 public page reply non-cacheable and disable Frappe website `page_cache`."""
	local_ctx = getattr(frappe, "local", None)
	headers = getattr(local_ctx, "response_headers", None)
	if isinstance(headers, dict):
		headers.pop("ETag", None)
		headers.update(NOT_FOUND_HEADERS)
	flags = getattr(local_ctx, "flags", None)
	if isinstance(flags, dict):
		flags["no_cache"] = True
	elif flags is not None:
		setattr(flags, "no_cache", True)


@dataclass(frozen=True, slots=True)
class PublicPageBlock:
	"""One published, sanitized content block projected for headless rendering."""

	block_id: str
	kind: str
	values: Mapping[str, PublicScalar]

	def to_dict(self) -> dict[str, object]:
		"""Serialize the block matching `PublicPageBlock` in the shell OpenAPI contract."""
		return {"block_id": self.block_id, "kind": self.kind, "values": dict(self.values)}


@dataclass(frozen=True, slots=True)
class PublicPageSeo:
	"""Allowlisted public SEO metadata of one published page."""

	meta_title: str | None
	meta_description: str | None
	meta_image: str | None
	canonical_path: str

	def to_dict(self) -> dict[str, object]:
		"""Serialize the SEO object matching `PublicPageSeo` in the shell OpenAPI contract."""
		return {"meta_title": self.meta_title, "meta_description": self.meta_description, "meta_image": self.meta_image, "canonical_path": self.canonical_path}


@dataclass(frozen=True, slots=True)
class PublicPage:
	"""Published, company-scoped and language-matched public page projection (CC-P618)."""

	source: str
	route: str
	language: str
	title: str
	html: str
	blocks: tuple[PublicPageBlock, ...]
	seo: PublicPageSeo

	def to_dict(self) -> dict[str, object]:
		"""Serialize the projection matching `PublicPage` in the shell OpenAPI contract."""
		return {"source": self.source, "route": self.route, "language": self.language, "title": self.title, "html": self.html, "blocks": [block_entry.to_dict() for block_entry in self.blocks], "seo": self.seo.to_dict(), "published": True}


@dataclass(frozen=True, slots=True)
class PublicPageSourceConfig:
	"""Authenticated inspection summary of the company site's single selected page source."""

	selected_source: str
	selected_doctype: str
	source_installed: bool
	available_sources: tuple[str, ...]
	open_languages: tuple[str, ...]
	default_language: str

	def to_dict(self) -> dict[str, object]:
		"""Serialize the summary matching `PublicPageSourceConfig` in the shell OpenAPI contract."""
		return {"selected_source": self.selected_source, "selected_doctype": self.selected_doctype, "source_installed": self.source_installed, "available_sources": list(self.available_sources), "open_languages": list(self.open_languages), "default_language": self.default_language}


class PublicPageSiteGateway(Protocol):
	"""Site isolation, locale, authorization and storage port for `PublicPageService`."""

	def verify_site_request(self) -> str:
		"""Verify `SiteGuard` consistency and return the normalized active company site."""
	def active_site(self) -> str:
		"""Return the normalized active company site identifier."""
	def active_organization(self) -> str:
		"""Return the configured IDPass organization identifier of the active site, if any."""
	def open_languages(self) -> tuple[str, ...]:
		"""Return open base language codes configured for public pages on the active site."""
	def default_language_tag(self) -> str:
		"""Return the normalized default open BCP 47 tag of the active company site."""
	def configured_source(self) -> str:
		"""Return the active single public page source key configured on the site."""
	def now_utc(self) -> datetime:
		"""Return the current UTC timestamp for publication schedule checks."""
	def doctype_exists(self, doctype: str) -> bool:
		"""Return True when `doctype` is installed on the active company site."""
	def has_restrictive_access_rule(self, doctype: str) -> bool:
		"""Return True when an active `PLT Access Rule` narrows reads on `doctype`."""
	def list_records(self, doctype: str, route: str | None = None) -> list[dict[str, object]]:
		"""Return bounded candidate page records for `doctype` on the active company site."""
	def doctype_meta(self, doctype: str) -> object:
		"""Return Frappe metadata for `doctype`."""
	def read_translation(self, doctype: str, record_name: str, fieldname: str, language_candidates: Sequence[str], source_text: str) -> str | None:
		"""Return a non-stale `PLT Content Translation` for `fieldname`, or None."""
	def require_authorized_source_reader(self, target_doctype: str) -> str:
		"""Require authenticated session, IDPass company membership, management role and DocType read right."""
	def deny(self, message: str = DENIED_SOURCE_MESSAGE) -> NoReturn:
		"""Abort with HTTP 403 `PermissionError`."""
	def reject_input(self, message: str) -> NoReturn:
		"""Abort with HTTP 417 `ValidationError`."""


class PublicPageProvider(Protocol):
	"""Adapter port resolving one published public page projection from a selected source."""

	def doctype_for_source(self, source_key: str) -> str:
		"""Return the backing document type name for `source_key`."""
	def available_sources(self, site_gateway: PublicPageSiteGateway) -> tuple[str, ...]:
		"""Return all public page sources currently installed on `site_gateway`."""
	def is_source_installed(self, source_key: str, site_gateway: PublicPageSiteGateway) -> bool:
		"""Return True when `source_key` is installed and usable on `site_gateway`."""
	def resolve_published_page(self, *, source_key: str, route: str, requested_tag: str, requested_language: str, site_gateway: PublicPageSiteGateway) -> PublicPage | None:
		"""Return the published `PublicPage` for `(source_key, route, requested_language)`, or None."""


@contextmanager
def _muted_messages():
	flags = getattr(frappe, "flags", None)
	if flags is None:
		yield
		return
	previous = getattr(flags, "mute_messages", False)
	if isinstance(flags, dict):
		flags["mute_messages"] = True
	else:
		setattr(flags, "mute_messages", True)
	try:
		yield
	finally:
		if isinstance(flags, dict):
			flags["mute_messages"] = previous
		else:
			setattr(flags, "mute_messages", previous)


def _as_utc_datetime(raw_moment: object) -> datetime | None:
	if raw_moment is None or raw_moment == "":
		return None
	if isinstance(raw_moment, datetime):
		return raw_moment.astimezone(UTC) if raw_moment.tzinfo else raw_moment.replace(tzinfo=UTC)
	converter = getattr(getattr(frappe, "utils", None), "get_datetime", None)
	if callable(converter):
		try:
			converted = converter(raw_moment)
			if isinstance(converted, datetime):
				return converted.astimezone(UTC) if converted.tzinfo else converted.replace(tzinfo=UTC)
		except (TypeError, ValueError):
			return None
	if isinstance(raw_moment, str):
		try:
			parsed = datetime.fromisoformat(raw_moment.strip())
			return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
		except ValueError:
			return None
	return None


class FrappePublicPageSiteGateway:
	"""Production `PublicPageSiteGateway` backed by Frappe 16, `SiteGuard` and IDPass memberships."""

	def active_site(self) -> str:
		"""Return the normalized active company site name from `frappe.local.site`."""
		return normalize_site_name(getattr(frappe.local, "site", None))

	def verify_site_request(self) -> str:
		"""Run `SiteGuard` verification and ensure a non-empty company site is bound."""
		verify_current_request(after_auth=True)
		site_name = self.active_site()
		if not site_name:
			self.deny()
		return site_name

	def active_organization(self) -> str:
		"""Return the trimmed `keycloak_organization_id` configured for the active company site."""
		raw_org = (getattr(frappe, "conf", None) or {}).get(SITE_ORGANIZATION_KEY)
		return raw_org.strip() if isinstance(raw_org, str) else ""

	def open_languages(self) -> tuple[str, ...]:
		"""Return open base languages from `platform_core.locale_chain.OPEN_LANGUAGES`."""
		return tuple(OPEN_LANGUAGES)

	def default_language_tag(self) -> str:
		"""Resolve the active site's default open BCP 47 tag without reading caller session state."""
		open_set = frozenset(self.open_languages())
		candidates: list[object] = []
		if self.doctype_exists(TENANT_SETTINGS_DOCTYPE):
			candidates.append(frappe.db.get_single_value(TENANT_SETTINGS_DOCTYPE, "language"))
		if self.doctype_exists(SYSTEM_SETTINGS_DOCTYPE):
			candidates.append(frappe.db.get_single_value(SYSTEM_SETTINGS_DOCTYPE, "language"))
		for candidate in candidates:
			parsed = parse_language_tag(candidate)
			if parsed is not None and parsed[1] in open_set:
				return parsed[0]
		fallback = parse_language_tag(DEFAULT_LANGUAGE_TAG)
		return fallback[0] if fallback is not None and fallback[1] in open_set else next(iter(self.open_languages()), "en")

	def configured_source(self) -> str:
		"""Read the company site's single selected public page source, defaulting to `web_page`."""
		conf = getattr(frappe, "conf", None) or {}
		raw_source = conf.get(PUBLIC_PAGE_SOURCE_CONFIG_KEY)
		if raw_source is None:
			get_default = getattr(getattr(frappe, "db", None), "get_default", None)
			if callable(get_default):
				raw_source = get_default(PUBLIC_PAGE_SOURCE_CONFIG_KEY)
		if raw_source is None and self.doctype_exists(WEBSITE_SETTINGS_DOCTYPE):
			has_field = getattr(self.doctype_meta(WEBSITE_SETTINGS_DOCTYPE), "has_field", None)
			if callable(has_field) and has_field(PUBLIC_PAGE_SOURCE_CONFIG_KEY):
				raw_source = frappe.db.get_single_value(WEBSITE_SETTINGS_DOCTYPE, PUBLIC_PAGE_SOURCE_CONFIG_KEY)
		if raw_source is None or (isinstance(raw_source, str) and not raw_source.strip()):
			return WEB_PAGE_SOURCE
		if not isinstance(raw_source, str):
			self.reject_input(INVALID_SOURCE_MESSAGE)
		cleaned = raw_source.strip().lower()
		if not SOURCE_KEY_SHAPE.fullmatch(cleaned):
			self.reject_input(INVALID_SOURCE_MESSAGE)
		return cleaned

	def now_utc(self) -> datetime:
		"""Return the current UTC instant from `frappe.utils.now_datetime` or system UTC clock."""
		now_fn = getattr(getattr(frappe, "utils", None), "now_datetime", None)
		parsed = _as_utc_datetime(now_fn() if callable(now_fn) else None)
		return parsed if parsed is not None else datetime.now(tz=UTC)

	def doctype_exists(self, doctype: str) -> bool:
		"""Check whether `doctype` exists on the active company site."""
		return bool(frappe.db.exists("DocType", doctype))

	def has_restrictive_access_rule(self, doctype: str) -> bool:
		"""Check whether an active `PLT Access Rule` narrows read visibility on `doctype`."""
		return self.doctype_exists(ACCESS_RULE_DOCTYPE) and bool(
			frappe.db.exists(ACCESS_RULE_DOCTYPE, {"document_type": doctype, "is_active": 1})
		)

	def list_records(self, doctype: str, route: str | None = None) -> list[dict[str, object]]:
		"""Load bounded candidate page records of `doctype` matching `route` on the active site."""
		if not self.doctype_exists(doctype):
			return []
		variants = sorted({route, f"/{route}", f"/{route}/", *(["/", "index/", "/index", "/index/"] if route == "index" else [])}) if route else []
		filters = {"route": ["in", variants]} if variants else None
		loaded: list[dict[str, object]] = []
		for row in frappe.get_all(doctype, filters=filters, fields=["*"], limit=MAX_ROUTE_CANDIDATES) or ():
			if not isinstance(row, Mapping):
				continue
			record_name = row.get("name")
			if isinstance(record_name, str) and record_name and "page_blocks" not in row:
				try:
					as_dict_fn = getattr(frappe.get_doc(doctype, record_name), "as_dict", None)
					loaded.append(dict(as_dict_fn()) if callable(as_dict_fn) else dict(row))
					continue
				except frappe.DoesNotExistError:
					continue
			loaded.append(dict(row))
		return loaded

	def doctype_meta(self, doctype: str) -> object:
		"""Return `frappe.get_meta(doctype)`."""
		return frappe.get_meta(doctype)

	def read_translation(
		self, doctype: str, record_name: str, fieldname: str, language_candidates: Sequence[str], source_text: str
	) -> str | None:
		"""Return a non-stale `PLT Content Translation` value matching `source_text`."""
		if not self.doctype_exists(CONTENT_TRANSLATION_DOCTYPE):
			return None
		expected_hash = _source_digest(source_text)
		for lang_tag in dict.fromkeys(language_candidates):
			if not lang_tag:
				continue
			row = frappe.db.get_value(
				CONTENT_TRANSLATION_DOCTYPE,
				_translation_key(doctype, record_name, fieldname, lang_tag),
				["translated_value", "source_hash"],
				as_dict=True,
			)
			if isinstance(row, Mapping):
				translated_text = row.get("translated_value")
				if isinstance(translated_text, str) and translated_text.strip() and row.get("source_hash") == expected_hash:
					return translated_text
		return None

	def _has_active_idpass_membership(self, user: str) -> bool:
		if user == "Administrator":
			return True
		organization = self.active_organization()
		conf = getattr(frappe, "conf", None) or {}
		try:
			keycloak_only = bool(int(float(conf.get(KEYCLOAK_ONLY_KEY) or 0)))
		except (TypeError, ValueError):
			keycloak_only = False
		other_issuer = conf.get(OTHER_ISSUER_KEY)
		has_other_provider = isinstance(other_issuer, str) and bool(other_issuer.strip())
		if not organization:
			return not keycloak_only or has_other_provider
		return bool(frappe.db.exists(MEMBERSHIP_DOCTYPE, {"user": user, "organization": organization, "status": "active"}))

	def require_authorized_source_reader(self, target_doctype: str) -> str:
		"""Verify browser session, site guard, IDPass membership, management role and DocType read right."""
		no_store()
		self.verify_site_request()
		user = require_session()
		if not user or user == "Guest" or not self._has_active_idpass_membership(user):
			self.deny()
		if not (set(frappe.get_roles(user) or ()) & AUTHORIZED_SOURCE_ROLES):
			self.deny()
		with _muted_messages():
			if self.doctype_exists(target_doctype) and not frappe.has_permission(target_doctype, "read", user=user):
				self.deny()
		return user

	def deny(self, message: str = DENIED_SOURCE_MESSAGE) -> NoReturn:
		"""Abort with localized HTTP 403 `PermissionError`."""
		no_store()
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str) -> NoReturn:
		"""Abort with localized HTTP 417 `ValidationError`."""
		apply_not_found_headers()
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), frappe.ValidationError)


def _resolve_hooked_providers() -> dict[str, object]:
	"""Load optional site-installed `public_page_providers` factories without mandatory app dependencies."""
	configured = frappe.get_hooks(PUBLIC_PAGE_PROVIDER_HOOK)
	resolved: dict[str, object] = {}
	if isinstance(configured, Mapping):
		for source_key, target_spec in configured.items():
			if not isinstance(source_key, str) or not SOURCE_KEY_SHAPE.fullmatch(source_key):
				continue
			path_list = [target_spec] if isinstance(target_spec, str) else list(target_spec or ())
			if path_list and isinstance(path_list[-1], str):
				factory = frappe.get_attr(path_list[-1])
				resolved[source_key] = factory() if callable(factory) else factory
	elif isinstance(configured, list | tuple):
		for dotted_path in configured:
			if isinstance(dotted_path, str):
				factory = frappe.get_attr(dotted_path)
				provider = factory() if callable(factory) else factory
				key = getattr(provider, "source_key", None)
				if isinstance(key, str) and SOURCE_KEY_SHAPE.fullmatch(key):
					resolved[key] = provider
	return resolved


def _is_public_published_record(
	record: Mapping[str, object], *, normalized_route: str, now_utc: datetime, active_org: str
) -> bool:
	"""Return True only when `record` matches `normalized_route`, is currently published and is public."""
	if normalize_public_route(record.get("route")) != normalized_route or not _truthy_flag(record.get("published")):
		return False
	if record.get("docstatus") == 2:
		return False
	record_org = record.get("organization")
	if isinstance(record_org, str) and record_org.strip() and active_org and record_org.strip() != active_org:
		return False
	if any(_truthy_flag(record.get(flag)) for flag in PRIVATE_RECORD_FLAGS):
		return False
	if record.get("allow_guest") is not None and not _truthy_flag(record.get("allow_guest")):
		return False
	visibility = record.get("visibility")
	if isinstance(visibility, str) and visibility.strip().lower() not in {"", "public"}:
		return False
	start_instant = _as_utc_datetime(record.get("start_date"))
	end_instant = _as_utc_datetime(record.get("end_date"))
	if (start_instant is not None and now_utc < start_instant) or (end_instant is not None and now_utc > end_instant):
		return False
	return True


def _web_page_body(record: Mapping[str, object]) -> object:
	"""Return the stored body that Frappe renders for the content type of a `Web Page`."""
	content_kind = str(record.get("content_type") or "Rich Text").strip()
	if content_kind == "Page Builder":
		return None
	if content_kind == "HTML":
		return record.get("main_section_html")
	if content_kind == "Markdown":
		return record.get("main_section_md")
	return record.get("main_section") or record.get("main_section_html")


def _is_template_page(record: Mapping[str, object]) -> bool:
	"""Return True when Frappe renders the body with Jinja (`WebPage.render_dynamic`), so it is source code."""
	body = str(_web_page_body(record) or "")
	return _truthy_flag(record.get("dynamic_template")) or "{{" in body or "<!-- jinja -->" in body


def _is_builder_template_page(record: Mapping[str, object]) -> bool:
	"""Return True when a `Builder Page` holds Jinja in its blocks, title or meta fields."""
	blocks = str(record.get("blocks") or "")
	try:
		# A JSON escape such as \u007b must not hide a marker.
		blocks = json.dumps(json.loads(blocks))
	except ValueError:
		pass
	texts = (record.get(name) for name in ("title", "page_title", "meta_title", "meta_description"))
	return any(holds_template_code(text) for text in (blocks, *texts) if isinstance(text, str))


def _compile_web_page_builder_blocks(raw_rows: object) -> tuple[tuple[PublicPageBlock, ...], str]:
	"""Project Frappe `Web Page` -> `Page Builder` rows (`page_blocks`) into blocks and safe HTML."""
	if not isinstance(raw_rows, list | tuple):
		return (), ""
	projected_blocks: list[PublicPageBlock] = []
	html_sections: list[str] = []
	for index, row in enumerate(raw_rows, start=1):
		row_dict = row.as_dict() if callable(getattr(row, "as_dict", None)) else (dict(row) if isinstance(row, Mapping) else {})
		if not row_dict or _truthy_flag(row_dict.get("hide_block")):
			continue
		raw_template_props = row_dict.get("web_template_values")
		parsed_props: Mapping[str, object] = {}
		if isinstance(raw_template_props, str) and raw_template_props.strip():
			try:
				loaded = json.loads(raw_template_props)
				if isinstance(loaded, Mapping):
					parsed_props = loaded
			except ValueError:
				parsed_props = {}
		elif isinstance(raw_template_props, Mapping):
			parsed_props = raw_template_props
		clean_props = sanitize_block_properties(parsed_props)
		kind = _clean_block_kind(row_dict.get("web_template"), "section")
		projected_blocks.append(PublicPageBlock(block_id=_clean_block_identifier(row_dict.get("name"), index), kind=kind, values=clean_props))
		text_parts = [
			f"<p>{html.escape(prop_text)}</p>"
			for prop_key, prop_text in clean_props.items()
			if isinstance(prop_text, str)
			and prop_text.strip()
			and not _is_url_property(prop_key)
		]
		html_sections.append(f'<section data-block="{html.escape(kind)}">{"".join(text_parts)}</section>')
	return tuple(projected_blocks), sanitize_public_html("".join(html_sections))


def _compile_frappe_builder_blocks(raw_blocks: object) -> tuple[tuple[PublicPageBlock, ...], str]:
	"""Project published `Builder Page` `blocks` JSON (never `draft_blocks`) into blocks and safe HTML."""
	if not isinstance(raw_blocks, str) or not raw_blocks.strip():
		return (), ""
	try:
		parsed = json.loads(raw_blocks)
	except ValueError:
		safe_html = sanitize_public_html(raw_blocks)
		return ((PublicPageBlock(block_id="block-1", kind="html", values={}),), safe_html) if safe_html else ((), "")
	nodes = [parsed] if isinstance(parsed, Mapping) else parsed
	if not isinstance(nodes, list):
		return (), ""

	projected_blocks: list[PublicPageBlock] = []

	def render_nodes(node_list: Sequence[object]) -> str:
		fragments: list[str] = []
		for node in node_list:
			if not isinstance(node, Mapping):
				continue
			raw_tag = str(node.get("element") or node.get("originalElement") or "div").strip().lower()
			tag = raw_tag if raw_tag in ALLOWED_BUILDER_TAGS else "div"
			raw_attrs = node.get("attributes")
			block_props: dict[str, PublicScalar] = dict(sanitize_block_properties(raw_attrs) if isinstance(raw_attrs, Mapping) else {})
			raw_text = node.get("innerHTML") if node.get("innerHTML") is not None else node.get("text")
			if isinstance(raw_text, str) and raw_text.strip():
				block_props["text"] = sanitize_public_text(raw_text)
			block_id = _clean_block_identifier(node.get("blockId") or node.get("id"), len(projected_blocks) + 1)
			projected_blocks.append(PublicPageBlock(block_id=block_id, kind=tag, values=block_props))
			children = node.get("children")
			child_html = render_nodes(children) if isinstance(children, list) else ""
			fragments.append(f"<{tag}>{html.escape(str(raw_text or ''))}{child_html}</{tag}>")
		return "".join(fragments)

	rendered_html = sanitize_public_html(render_nodes(nodes))
	return tuple(projected_blocks), rendered_html


class FrappePublicPageProvider:
	"""Thin adapter projecting Frappe `Web Page` -> Page Builder, `Builder Page` or hooked providers."""

	def doctype_for_source(self, source_key: str) -> str:
		"""Return the backing document type name of `source_key`."""
		if source_key == WEB_PAGE_SOURCE:
			return WEB_PAGE_DOCTYPE
		if source_key == BUILDER_PAGE_SOURCE:
			return BUILDER_PAGE_DOCTYPE
		hook_doctype = getattr(_resolve_hooked_providers().get(source_key), "doctype", None)
		return str(hook_doctype) if isinstance(hook_doctype, str) and hook_doctype else source_key

	def is_source_installed(self, source_key: str, site_gateway: PublicPageSiteGateway) -> bool:
		"""Check whether `source_key` is installed on the active company site."""
		if source_key == WEB_PAGE_SOURCE:
			return site_gateway.doctype_exists(WEB_PAGE_DOCTYPE)
		if source_key == BUILDER_PAGE_SOURCE:
			return site_gateway.doctype_exists(BUILDER_PAGE_DOCTYPE)
		hooked = _resolve_hooked_providers().get(source_key)
		if hooked is None:
			return False
		checker = getattr(hooked, "is_installed", None)
		return bool(checker(site_gateway)) if callable(checker) else True

	def available_sources(self, site_gateway: PublicPageSiteGateway) -> tuple[str, ...]:
		"""List installed public page sources in deterministic priority order."""
		found = [src for src in (WEB_PAGE_SOURCE, BUILDER_PAGE_SOURCE) if self.is_source_installed(src, site_gateway)]
		for hook_key in sorted(_resolve_hooked_providers()):
			if hook_key not in found and self.is_source_installed(hook_key, site_gateway):
				found.append(hook_key)
		return tuple(found)

	def resolve_published_page(
		self, *, source_key: str, route: str, requested_tag: str, requested_language: str, site_gateway: PublicPageSiteGateway
	) -> PublicPage | None:
		"""Resolve one published, public page from `source_key` ONLY, without mixing other sources."""
		hooked = _resolve_hooked_providers().get(source_key)
		if hooked is not None and callable(getattr(hooked, "resolve_page", None)):
			if not self.is_source_installed(source_key, site_gateway):
				return None
			hooked_page = hooked.resolve_page(
				route=route, requested_tag=requested_tag, requested_language=requested_language, site_gateway=site_gateway
			)
			if hooked_page is None:
				return None
			hooked_blocks = tuple(
				replace(block, values=sanitize_block_properties(block.values)) for block in hooked_page.blocks
			)
			return self._publish(
				replace(hooked_page, blocks=hooked_blocks), source_key=source_key, route=route, language=requested_language
			)
		if source_key not in {WEB_PAGE_SOURCE, BUILDER_PAGE_SOURCE}:
			return None
		doctype = self.doctype_for_source(source_key)
		if not site_gateway.doctype_exists(doctype) or site_gateway.has_restrictive_access_rule(doctype):
			return None

		now_utc = site_gateway.now_utc()
		active_org = site_gateway.active_organization()
		default_parsed = parse_language_tag(site_gateway.default_language_tag())
		site_default_lang = default_parsed[1] if default_parsed is not None else "en"
		meta = site_gateway.doctype_meta(doctype)
		candidates = [
			strip_secret_document_fields(row, meta)
			for row in site_gateway.list_records(doctype, route)
			if _is_public_published_record(row, normalized_route=route, now_utc=now_utc, active_org=active_org)
		]
		if not candidates:
			return None

		selected_record, apply_translations = self._select_language_record(
			candidates, doctype=doctype, requested_tag=requested_tag,
			requested_language=requested_language, site_default_language=site_default_lang, site_gateway=site_gateway,
		)
		if selected_record is None:
			return None
		localized = (
			self._overlay_translations(selected_record, doctype=doctype, language_candidates=(requested_tag, requested_language), site_gateway=site_gateway)
			if apply_translations
			else selected_record
		)
		is_template = _is_builder_template_page if source_key == BUILDER_PAGE_SOURCE else _is_template_page
		if is_template(localized):
			return None
		projected = self._project_record(localized, source_key=source_key, route=route, language=requested_language)
		return self._publish(projected, source_key=source_key, route=route, language=requested_language)

	@staticmethod
	def _publish(page: PublicPage, *, source_key: str, route: str, language: str) -> PublicPage:
		"""Clean one page on its way out. Every source ends here, and the address comes from the request."""
		return PublicPage(
			source=source_key,
			route=route,
			language=language,
			title=plain_public_text(page.title) or route,
			html=sanitize_public_html(page.html),
			blocks=tuple(
				PublicPageBlock(_clean_block_identifier(block.block_id, index), _clean_block_kind(block.kind), block.values)
				for index, block in enumerate(page.blocks, start=1)
			),
			seo=PublicPageSeo(
				meta_title=plain_public_text(page.seo.meta_title) or None,
				meta_description=plain_public_text(page.seo.meta_description) or None,
				meta_image=sanitize_public_url(page.seo.meta_image),
				canonical_path="/" if route == "index" else f"/{route}",
			),
		)

	@staticmethod
	def _translatable_fields(source_key_or_doctype: str) -> tuple[str, ...]:
		if source_key_or_doctype in {BUILDER_PAGE_SOURCE, BUILDER_PAGE_DOCTYPE}:
			return ("page_title", "title", "meta_title", "meta_description")
		return ("title", "main_section", "main_section_html", "main_section_md", "meta_title", "meta_description")

	def _select_language_record(
		self,
		candidates: Sequence[dict[str, object]],
		*,
		doctype: str,
		requested_tag: str,
		requested_language: str,
		site_default_language: str,
		site_gateway: PublicPageSiteGateway,
	) -> tuple[dict[str, object] | None, bool]:
		exact_match: dict[str, object] | None = None
		base_match: dict[str, object] | None = None
		untagged_records: list[dict[str, object]] = []
		for row in candidates:
			raw_lang = row.get("language") or row.get("locale")
			if raw_lang is None or (isinstance(raw_lang, str) and not raw_lang.strip()):
				untagged_records.append(row)
				continue
			parsed_row_lang = parse_language_tag(raw_lang)
			if parsed_row_lang is not None:
				if parsed_row_lang[0] == requested_tag and exact_match is None:
					exact_match = row
				elif parsed_row_lang[1] == requested_language and base_match is None:
					base_match = row
		if exact_match is not None:
			return exact_match, False
		if base_match is not None:
			return base_match, False
		for untagged in untagged_records:
			if requested_language == site_default_language or self._has_any_translation(
				untagged, doctype=doctype, language_candidates=(requested_tag, requested_language), site_gateway=site_gateway
			):
				return untagged, True
		return None, False

	def _has_any_translation(
		self, record: Mapping[str, object], *, doctype: str, language_candidates: Sequence[str], site_gateway: PublicPageSiteGateway
	) -> bool:
		record_name = record.get("name")
		if not isinstance(record_name, str) or not record_name:
			return False
		return any(
			isinstance(record.get(fname), str)
			and str(record.get(fname)).strip()
			and site_gateway.read_translation(doctype, record_name, fname, language_candidates, str(record[fname])) is not None
			for fname in self._translatable_fields(doctype)
		)

	def _overlay_translations(
		self, record: Mapping[str, object], *, doctype: str, language_candidates: Sequence[str], site_gateway: PublicPageSiteGateway
	) -> dict[str, object]:
		localized = dict(record)
		record_name = localized.get("name")
		if not isinstance(record_name, str) or not record_name:
			return localized
		for fieldname in self._translatable_fields(doctype):
			source_text = localized.get(fieldname)
			if isinstance(source_text, str) and source_text.strip():
				translated = site_gateway.read_translation(doctype, record_name, fieldname, language_candidates, source_text)
				if translated is not None:
					localized[fieldname] = translated
		return localized

	def _project_record(
		self, safe_record: Mapping[str, object], *, source_key: str, route: str, language: str
	) -> PublicPage:
		raw_meta_title = safe_record.get("meta_title")
		raw_meta_desc = safe_record.get("meta_description")
		seo = PublicPageSeo(
			meta_title=str(raw_meta_title).strip() if isinstance(raw_meta_title, str) and raw_meta_title.strip() else None,
			meta_description=str(raw_meta_desc).strip() if isinstance(raw_meta_desc, str) and raw_meta_desc.strip() else None,
			meta_image=sanitize_public_url(safe_record.get("meta_image")),
			canonical_path="/" if route == "index" else f"/{route}",
		)
		if source_key == BUILDER_PAGE_SOURCE:
			title = str(safe_record.get("page_title") or safe_record.get("title") or route).strip()
			blocks, rendered_html = _compile_frappe_builder_blocks(safe_record.get("blocks"))
			return PublicPage(source=source_key, route=route, language=language, title=title, html=rendered_html, blocks=blocks, seo=seo)

		title = str(safe_record.get("title") or route).strip()
		content_kind = str(safe_record.get("content_type") or "Rich Text").strip()
		if content_kind == "Page Builder":
			blocks, rendered_html = _compile_web_page_builder_blocks(safe_record.get("page_blocks"))
		elif content_kind == "HTML":
			rendered_html = sanitize_public_html(_web_page_body(safe_record))
			blocks = (PublicPageBlock(block_id="block-1", kind="html", values={}),) if rendered_html else ()
		elif content_kind == "Markdown":
			raw_md = str(_web_page_body(safe_record) or "")
			md_converter = getattr(getattr(frappe, "utils", None), "md_to_html", None)
			converted = str(md_converter(raw_md)) if callable(md_converter) else f"<p>{html.escape(raw_md)}</p>"
			rendered_html = sanitize_public_html(converted)
			blocks = (PublicPageBlock(block_id="block-1", kind="markdown", values={}),) if rendered_html else ()
		else:
			rendered_html = sanitize_public_html(_web_page_body(safe_record))
			blocks = (PublicPageBlock(block_id="block-1", kind="rich_text", values={}),) if rendered_html else ()
		return PublicPage(source=source_key, route=route, language=language, title=title, html=rendered_html, blocks=blocks, seo=seo)


class PublicPageService:
	"""Serve the public page publication projection and authenticated source inspection."""

	def __init__(self, site_gateway: PublicPageSiteGateway, provider: PublicPageProvider) -> None:
		self._site_gateway = site_gateway
		self._provider = provider

	def _resolve_requested_language(self, raw_language: object) -> tuple[str, str] | None:
		open_set = frozenset(self._site_gateway.open_languages())
		if raw_language is not None:
			if not isinstance(raw_language, str) or not raw_language.strip() or len(raw_language.strip()) > 35:
				self._site_gateway.reject_input(INVALID_LANGUAGE_MESSAGE)
			parsed = parse_language_tag(raw_language)
			if parsed is None:
				self._site_gateway.reject_input(INVALID_LANGUAGE_MESSAGE)
			return (parsed[0], parsed[1]) if parsed[1] in open_set else None

		raw_display_lang = (getattr(frappe, "form_dict", None) or {}).get("_lang")
		if isinstance(raw_display_lang, str) and raw_display_lang.strip():
			parsed_display = parse_language_tag(raw_display_lang)
			if parsed_display is not None and parsed_display[1] in open_set:
				return parsed_display[0], parsed_display[1]

		parsed_default = parse_language_tag(self._site_gateway.default_language_tag())
		return (parsed_default[0], parsed_default[1]) if parsed_default is not None and parsed_default[1] in open_set else None

	def find_published_page(self, *, route: object, language: object = None) -> PublicPage | None:
		"""Validate `(route, language)` and return the published `PublicPage` or None when absent/hidden."""
		self._site_gateway.verify_site_request()
		normalized_route = normalize_public_route(route)
		if normalized_route is None:
			self._site_gateway.reject_input(INVALID_ROUTE_MESSAGE)
		resolved_lang = self._resolve_requested_language(language)
		if resolved_lang is None:
			return None
		requested_tag, requested_base = resolved_lang
		return self._provider.resolve_published_page(
			source_key=self._site_gateway.configured_source(), route=normalized_route,
			requested_tag=requested_tag, requested_language=requested_base, site_gateway=self._site_gateway,
		)

	def read_source_config(self) -> PublicPageSourceConfig:
		"""Return the authenticated company site's public page source configuration."""
		source_key = self._site_gateway.configured_source()
		target_doctype = self._provider.doctype_for_source(source_key)
		self._site_gateway.require_authorized_source_reader(target_doctype)
		open_langs = self._site_gateway.open_languages()
		default_parsed = parse_language_tag(self._site_gateway.default_language_tag())
		default_base = default_parsed[1] if default_parsed is not None else open_langs[0]
		return PublicPageSourceConfig(
			selected_source=source_key, selected_doctype=target_doctype,
			source_installed=self._provider.is_source_installed(source_key, self._site_gateway),
			available_sources=self._provider.available_sources(self._site_gateway),
			open_languages=open_langs, default_language=default_base,
		)


def apply_not_found_response() -> None:
	"""Turn the current HTTP reply into a 404. Only the HTTP endpoint calls this, never the AI tool."""
	apply_not_found_headers()
	for target_resp in (getattr(frappe, "response", None), getattr(getattr(frappe, "local", None), "response", None)):
		if isinstance(target_resp, dict):
			target_resp["http_status_code"] = 404


def not_found_payload() -> dict[str, object]:
	"""Build the uniform not-found payload shared across missing, draft, private and non-matching pages."""
	return {"error": {"code": "not_found", "message": frappe._(NOT_FOUND_MESSAGE, context=TRANSLATION_CONTEXT)}}


def default_public_page_service() -> PublicPageService:
	"""Construct `PublicPageService` wired to Frappe 16's site gateway and page adapters."""
	return PublicPageService(site_gateway=FrappePublicPageSiteGateway(), provider=FrappePublicPageProvider())


def get_public_page(*, route: str, language: str | None = None) -> dict[str, object]:
	"""Public module contract function reading one published public page or uniform 404 payload."""
	published_page = default_public_page_service().find_published_page(route=route, language=language)
	if published_page is None:
		return not_found_payload()
	return published_page.to_dict()


def get_public_page_source() -> dict[str, object]:
	"""Public module contract function reading the active company site's page source configuration."""
	return default_public_page_service().read_source_config().to_dict()
