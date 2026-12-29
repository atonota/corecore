# SPDX-License-Identifier: MIT
"""CC-P623 (PUBLIC-06): signed time-limited draft and snapshot page preview separated from live publication.

Frappe 16 (`Web Page`) and optional Frappe Builder (`Builder Page` with `blocks`, `draft_blocks`
and `Builder Snapshot`) separate published and draft trees on the document, while published pages
are cached in Frappe's shared website `page_cache`. Neither provides a stateless, time-limited
signed preview address scoped to one company site and verified against IDPass membership.

This thin connector issues and opens short-lived HMAC-SHA256 preview tokens bound to the active
company site, page document type, page identifier, optional snapshot and expiry instant:

- Creating or opening a preview requires an active authenticated session on the company site,
  an active IDPass organization membership when configured, and `read` permission on the page
  (and snapshot, when requested).
- Secret fields (`Password` fieldtype or secret field names) are stripped before rendering.
- Preview responses carry `Cache-Control: private, no-store`, `Pragma: no-cache`,
  `Referrer-Policy: no-referrer` and `X-Robots-Tag: noindex, nofollow`, set `flags.no_cache = True`
  and never write to `page_cache` or alter `published` / live `blocks`.
- Installed apps (such as Builder integrations) may register custom renderers under the
  `page_preview_providers` hook without adding any mandatory dependency to `platform_core`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, NoReturn, Protocol
from urllib.parse import quote

import frappe
from frappe.utils.password import get_encryption_key

from platform_core.shell.http import require_session
from platform_core.shell.public_html import holds_template_code, plain_public_text, sanitize_public_html
from platform_core.site_guard import normalize_site_name, verify_current_request

TRANSLATION_CONTEXT = "platform_core.shell.page_preview"
OPEN_PREVIEW_METHOD = "platform_core.api.shell.open_page_preview"
PREVIEW_KEY_PURPOSE = b"platform_core.shell.page_preview"
PAGE_PREVIEW_PROVIDER_HOOK = "page_preview_providers"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
SITE_ORGANIZATION_KEY = "keycloak_organization_id"
KEYCLOAK_ONLY_KEY = "identity_keycloak_only"
OTHER_ISSUER_KEY = "identity_oidc_issuer"

BUILDER_PAGE_DOCTYPE = "Builder Page"
BUILDER_SNAPSHOT_DOCTYPES: tuple[str, ...] = ("Builder Snapshot", "Builder Page Snapshot")
WEB_PAGE_DOCTYPE = "Web Page"
ALLOWED_HTML_ELEMENTS = frozenset(
	{"article", "aside", "div", "footer", "h1", "h2", "h3", "h4", "header", "main", "nav", "p", "section", "span"}
)

MIN_PREVIEW_SECONDS = 30
MAX_PREVIEW_SECONDS = 3600
DEFAULT_PREVIEW_SECONDS = 300
MAX_IDENTIFIER_LENGTH = 140
TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,1024}\.[A-Za-z0-9_-]{43}")
SECRET_FIELD_PATTERN = re.compile(
	r"(^|_)(password|passwd|pwd|passphrase|secret|secrets|secretkey|clientsecret|token|accesstoken|key|keys"
	r"|apikey|credential|credentials|authorization|otp|signature|salt|cookie|sid|pem)(_|$)"
)

PREVIEW_RESPONSE_HEADERS: dict[str, str] = {
	"Cache-Control": "private, no-store",
	"Pragma": "no-cache",
	"Vary": "Cookie, Authorization",
	"Referrer-Policy": "no-referrer",
	"X-Robots-Tag": "noindex, nofollow",
}

DENIED_MESSAGE = "No permission to preview this page."
INVALID_ADDRESS_MESSAGE = "This preview address is not valid."
EXPIRED_ADDRESS_MESSAGE = "This preview address has expired."
TEMPLATE_NOTICE = "This page uses a template. The preview cannot show it."

PreviewSourceState = Literal["draft", "snapshot"]


def _now() -> int:
	return int(time.time())


def _encode_token_body(claims: Mapping[str, object]) -> str:
	# UTF-8 keeps non-ASCII names short. A six-character JSON escape per letter could exceed TOKEN_SHAPE.
	canonical = json.dumps(dict(claims), ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
	return base64.urlsafe_b64encode(canonical).rstrip(b"=").decode("ascii")


def _decode_token_body(encoded_body: str) -> dict[str, object]:
	padding = "=" * (-len(encoded_body) % 4)
	decoded = json.loads(base64.urlsafe_b64decode(encoded_body + padding))
	if not isinstance(decoded, dict):
		raise ValueError("Preview token payload must be a JSON object.")
	return decoded


def is_secret_preview_field(fieldname: str, fieldtype: str | None = None) -> bool:
	"""True when a field carries a password, secret, key or credential and must never enter a preview."""
	if fieldtype == "Password":
		return True
	return bool(SECRET_FIELD_PATTERN.search((fieldname or "").lower()))


def strip_secret_fields(raw_fields: Mapping[str, object], meta=None) -> dict[str, object]:
	"""Return a shallow copy of `raw_fields` with every secret field removed."""
	fieldtypes: dict[str, str] = {}
	for field_meta in getattr(meta, "fields", None) or ():
		fname = getattr(field_meta, "fieldname", None)
		ftype = getattr(field_meta, "fieldtype", None)
		if isinstance(fname, str):
			fieldtypes[fname] = str(ftype or "")
	return {
		field_key: field_entry
		for field_key, field_entry in raw_fields.items()
		if not field_key.startswith("_")
		and not is_secret_preview_field(field_key, fieldtypes.get(field_key))
	}


def apply_preview_no_store_headers() -> None:
	"""Mark the HTTP reply private/no-store and disable Frappe website page caching."""
	local_ctx = getattr(frappe, "local", None)
	headers = getattr(local_ctx, "response_headers", None)
	if isinstance(headers, dict):
		headers.pop("ETag", None)
		headers.update(PREVIEW_RESPONSE_HEADERS)
	flags = getattr(local_ctx, "flags", None)
	if flags is not None:
		if isinstance(flags, dict):
			flags["no_cache"] = True
		else:
			setattr(flags, "no_cache", True)


@dataclass(frozen=True, slots=True)
class PagePreviewLink:
	"""Signed time-limited preview locator matching `PagePreviewLink` in the shell OpenAPI contract."""

	path: str
	token: str
	doctype: str
	name: str
	snapshot: str | None
	expires_at: int
	expires_in: int

	def to_dict(self) -> dict[str, object]:
		return {
			"path": self.path,
			"token": self.token,
			"doctype": self.doctype,
			"name": self.name,
			"snapshot": self.snapshot,
			"expires_at": self.expires_at,
			"expires_in": self.expires_in,
		}


@dataclass(frozen=True, slots=True)
class PagePreviewContent:
	"""Draft or snapshot content of a `PagePreviewProvider`. `PagePreviewService` sanitizes its HTML."""

	route: str
	title: str
	html: str
	source_state: PreviewSourceState
	published: bool
	is_template: bool = False


@dataclass(frozen=True, slots=True)
class PagePreview:
	"""Rendered draft or snapshot preview isolated from live publication and shared caches."""

	doctype: str
	name: str
	route: str
	title: str
	html: str
	snapshot: str | None
	source_state: PreviewSourceState
	published: bool
	expires_at: int

	def to_dict(self) -> dict[str, object]:
		return {
			"doctype": self.doctype,
			"name": self.name,
			"route": self.route,
			"title": self.title,
			"html": self.html,
			"snapshot": self.snapshot,
			"source_state": self.source_state,
			"published": self.published,
			"is_preview": True,
			"expires_at": self.expires_at,
		}


class PagePreviewAccessGateway(Protocol):
	"""Authorization and site-key port for `PagePreviewService`."""

	def active_site(self) -> str:
		"""Return the normalized active company site identifier."""

	def require_authenticated_member(self) -> str:
		"""Verify browser session, site isolation and active IDPass company membership."""

	def signing_key(self) -> bytes:
		"""Return the site-specific HMAC key derived from the active company site's secret."""

	def authorize_page_read(self, *, doctype: str, name: str, user: str) -> object:
		"""Verify `user` may read `(doctype, name)` and return the loaded page document."""

	def deny(self, message: str = DENIED_MESSAGE) -> NoReturn:
		"""Abort with a permission error (HTTP 403)."""

	def reject_input(self, message: str) -> NoReturn:
		"""Abort with a validation error (HTTP 417)."""


class PagePreviewProvider(Protocol):
	"""Adapter port rendering draft or snapshot previews without touching live publication."""

	def validate_target(
		self,
		*,
		doctype: str,
		page_doc: object,
		snapshot: str | None,
		user: str,
		access_gateway: PagePreviewAccessGateway,
	) -> object | None:
		"""Verify `doctype` and optional `snapshot` belong together and are readable by `user`."""

	def render_preview(
		self,
		*,
		doctype: str,
		page_doc: object,
		snapshot_doc: object | None,
	) -> PagePreviewContent:
		"""Render the draft or snapshot preview without mutating live `blocks`, `published` or `page_cache`."""


def _clean_identifier(raw_text: object) -> str:
	if not isinstance(raw_text, str):
		return ""
	cleaned = raw_text.strip()
	if (
		not cleaned
		or len(cleaned) > MAX_IDENTIFIER_LENGTH
		or any(ord(character) < 32 or 0xD800 <= ord(character) <= 0xDFFF for character in cleaned)
		or cleaned in {".", ".."}
	):
		return ""
	return cleaned


@contextmanager
def _muted_messages():
	flags = getattr(frappe, "flags", None)
	if flags is None:
		yield
		return
	previous = getattr(flags, "mute_messages", False)
	flags.mute_messages = True
	try:
		yield
	finally:
		flags.mute_messages = previous


class FrappePagePreviewAccessGateway:
	"""Production `PagePreviewAccessGateway` backed by Frappe session, SiteGuard, IDPass and permissions."""

	def active_site(self) -> str:
		return normalize_site_name(getattr(frappe.local, "site", None))

	def deny(self, message: str = DENIED_MESSAGE) -> NoReturn:
		apply_preview_no_store_headers()
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), frappe.PermissionError)

	def reject_input(self, message: str) -> NoReturn:
		apply_preview_no_store_headers()
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), frappe.ValidationError)

	def _has_active_idpass_membership(self, user: str) -> bool:
		if user == "Administrator":
			return True
		conf = getattr(frappe, "conf", None) or {}
		raw_org = conf.get(SITE_ORGANIZATION_KEY)
		organization = raw_org.strip() if isinstance(raw_org, str) else ""
		try:
			keycloak_only = bool(int(float(conf.get(KEYCLOAK_ONLY_KEY) or 0)))
		except (TypeError, ValueError):
			keycloak_only = False
		other_issuer = conf.get(OTHER_ISSUER_KEY)
		has_other_provider = isinstance(other_issuer, str) and bool(other_issuer.strip())
		if not organization:
			return not keycloak_only or has_other_provider
		return bool(
			frappe.db.exists(
				MEMBERSHIP_DOCTYPE,
				{"user": user, "organization": organization, "status": "active"},
			)
		)

	def require_authenticated_member(self) -> str:
		apply_preview_no_store_headers()
		verify_current_request(after_auth=True)
		site_name = self.active_site()
		if not site_name:
			self.deny()
		user = require_session()
		if not user or user == "Guest" or not self._has_active_idpass_membership(user):
			self.deny()
		return user

	def signing_key(self) -> bytes:
		raw_key = get_encryption_key()
		if not isinstance(raw_key, str) or not raw_key.strip():
			self.deny()
		return hmac.new(raw_key.encode("utf-8"), PREVIEW_KEY_PURPOSE, hashlib.sha256).digest()

	def authorize_page_read(self, *, doctype: str, name: str, user: str) -> object:
		with _muted_messages():
			page_doc = self._find_readable_page(doctype, name, user)
		# One refusal for every reason. Its text, code line and cause do not show whether the page exists.
		if page_doc is None:
			self.deny()
		return page_doc

	def _find_readable_page(self, doctype: str, name: str, user: str) -> object | None:
		if not frappe.db.exists("DocType", doctype):
			return None
		meta = frappe.get_meta(doctype)
		if getattr(meta, "istable", 0) or getattr(meta, "issingle", 0):
			return None
		try:
			page_doc = frappe.get_doc(doctype, name)
		except frappe.DoesNotExistError:
			return None
		return page_doc if frappe.has_permission(doctype, "read", doc=page_doc, user=user) else None


def _compile_builder_blocks(raw_blocks: object) -> str:
	"""Render preview HTML from a Builder block JSON tree or HTML snippet. The service sanitizes it."""
	if not isinstance(raw_blocks, str) or not raw_blocks.strip():
		return ""
	try:
		parsed = json.loads(raw_blocks)
	except ValueError:
		return raw_blocks
	if isinstance(parsed, dict):
		parsed = [parsed]
	if not isinstance(parsed, list):
		return ""
	fragments: list[str] = []
	for block in parsed:
		if not isinstance(block, dict):
			continue
		raw_tag = str(block.get("element") or block.get("originalElement") or "div").strip().lower()
		tag = raw_tag if raw_tag in ALLOWED_HTML_ELEMENTS else "div"
		text_body = html.escape(str(block.get("innerHTML") or block.get("text") or ""))
		child_html = _compile_builder_blocks(json.dumps(block["children"])) if isinstance(block.get("children"), list) else ""
		fragments.append(f"<{tag}>{text_body}{child_html}</{tag}>")
	return "".join(fragments)


def _resolve_hook_provider(doctype: str):
	"""Return a site-installed preview provider registered via `page_preview_providers`, or None."""
	configured = frappe.get_hooks(PAGE_PREVIEW_PROVIDER_HOOK)
	if isinstance(configured, Mapping):
		candidates = configured.get(doctype) or configured.get("*")
		if isinstance(candidates, str):
			candidates = [candidates]
		if candidates:
			factory = frappe.get_attr(candidates[-1])
			return factory() if callable(factory) else factory
	elif isinstance(configured, list | tuple) and configured:
		factory = frappe.get_attr(configured[-1])
		return factory() if callable(factory) else factory
	return None


class FrappePagePreviewProvider:
	"""Thin adapter for optional `Builder Page` / `Builder Snapshot`, Frappe `Web Page` and hooked providers."""

	def validate_target(
		self,
		*,
		doctype: str,
		page_doc: object,
		snapshot: str | None,
		user: str,
		access_gateway: PagePreviewAccessGateway,
	) -> object | None:
		hooked = _resolve_hook_provider(doctype)
		if hooked is not None and callable(getattr(hooked, "validate_target", None)):
			return hooked.validate_target(
				doctype=doctype,
				page_doc=page_doc,
				snapshot=snapshot,
				user=user,
				access_gateway=access_gateway,
			)
		if doctype not in {BUILDER_PAGE_DOCTYPE, WEB_PAGE_DOCTYPE}:
			access_gateway.reject_input("Unsupported page document type for preview.")
		if snapshot is None:
			return None
		if doctype != BUILDER_PAGE_DOCTYPE:
			access_gateway.reject_input("Snapshots are supported only for Builder pages.")

		snapshot_doctype = next(
			(candidate for candidate in BUILDER_SNAPSHOT_DOCTYPES if frappe.db.exists("DocType", candidate)),
			None,
		)
		if snapshot_doctype is None:
			access_gateway.reject_input("No Builder snapshot document type is installed on this site.")
		snapshot_doc = access_gateway.authorize_page_read(doctype=snapshot_doctype, name=snapshot, user=user)
		owner_page = getattr(snapshot_doc, "page", None) or getattr(snapshot_doc, "builder_page", None)
		if isinstance(snapshot_doc, Mapping):
			owner_page = snapshot_doc.get("page") or snapshot_doc.get("builder_page")
		page_name = getattr(page_doc, "name", None)
		if owner_page != page_name:
			access_gateway.reject_input("The selected snapshot does not belong to this page.")
		return snapshot_doc

	def render_preview(
		self,
		*,
		doctype: str,
		page_doc: object,
		snapshot_doc: object | None,
	) -> PagePreviewContent:
		apply_preview_no_store_headers()
		meta = frappe.get_meta(doctype)
		raw_page = page_doc.as_dict() if callable(getattr(page_doc, "as_dict", None)) else dict(vars(page_doc))
		safe_page = strip_secret_fields(raw_page, meta)

		safe_snapshot: dict[str, object] | None = None
		if snapshot_doc is not None:
			snap_doctype = str(getattr(snapshot_doc, "doctype", BUILDER_SNAPSHOT_DOCTYPES[0]))
			snap_meta = frappe.get_meta(snap_doctype)
			raw_snap = (
				snapshot_doc.as_dict()
				if callable(getattr(snapshot_doc, "as_dict", None))
				else dict(vars(snapshot_doc))
			)
			safe_snapshot = strip_secret_fields(raw_snap, snap_meta)

		hooked = _resolve_hook_provider(doctype)
		if hooked is not None and callable(getattr(hooked, "render_preview", None)):
			return hooked.render_preview(
				doctype=doctype,
				page_doc=safe_page,
				snapshot_doc=safe_snapshot,
			)

		route = str(safe_page.get("route") or "").strip("/")
		published = bool(safe_page.get("published"))

		if doctype == BUILDER_PAGE_DOCTYPE:
			title = str(safe_page.get("page_title") or safe_page.get("title") or safe_page.get("name") or "")
			if safe_snapshot is not None:
				rendered_html = _compile_builder_blocks(safe_snapshot.get("blocks"))
				return PagePreviewContent(
					route=route,
					title=title,
					html=rendered_html,
					source_state="snapshot",
					published=published,
				)
			draft_renderer = getattr(page_doc, "render_preview_html", None)
			if callable(draft_renderer):
				rendered_html = str(draft_renderer())
			else:
				draft_tree = safe_page.get("draft_blocks")
				selected_blocks = draft_tree if isinstance(draft_tree, str) and draft_tree.strip() else safe_page.get("blocks")
				rendered_html = _compile_builder_blocks(selected_blocks)
			return PagePreviewContent(
				route=route,
				title=title,
				html=rendered_html,
				source_state="draft",
				published=published,
			)

		title = str(safe_page.get("title") or safe_page.get("name") or "")
		content_kind = str(safe_page.get("content_type") or "Rich Text")
		if content_kind == "HTML":
			rendered_html = str(safe_page.get("main_section_html") or "")
		elif content_kind == "Markdown":
			raw_markdown = str(safe_page.get("main_section_md") or "")
			md_converter = getattr(getattr(frappe, "utils", None), "md_to_html", None)
			rendered_html = str(md_converter(raw_markdown)) if callable(md_converter) else f"<pre>{html.escape(raw_markdown)}</pre>"
		else:
			rendered_html = str(safe_page.get("main_section") or safe_page.get("main_section_html") or "")
		return PagePreviewContent(
			route=route,
			title=title,
			html=rendered_html,
			source_state="draft",
			published=published,
			is_template=bool(safe_page.get("dynamic_template")),
		)


class PagePreviewService:
	"""Issue and open stateless signed time-limited page preview addresses."""

	def __init__(
		self,
		access_gateway: PagePreviewAccessGateway,
		provider: PagePreviewProvider,
		clock: Callable[[], int] | None = None,
	) -> None:
		self._access_gateway = access_gateway
		self._provider = provider
		self._clock = clock or _now

	def _sign(self, encoded_body: str) -> str:
		key = self._access_gateway.signing_key()
		digest = hmac.new(key, encoded_body.encode("ascii"), hashlib.sha256).digest()
		return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

	def create_preview_link(
		self,
		*,
		doctype: object,
		name: object,
		snapshot: object = None,
		expires_in: object = DEFAULT_PREVIEW_SECONDS,
	) -> PagePreviewLink:
		user = self._access_gateway.require_authenticated_member()
		site_name = self._access_gateway.active_site()

		cleaned_doctype = _clean_identifier(doctype)
		cleaned_name = _clean_identifier(name)
		if not cleaned_doctype or not cleaned_name:
			self._access_gateway.reject_input("Enter a valid page document type and record name.")

		cleaned_snapshot: str | None = None
		if snapshot is not None:
			cleaned_snapshot = _clean_identifier(snapshot)
			if not cleaned_snapshot:
				self._access_gateway.reject_input("Enter a valid snapshot identifier.")

		if type(expires_in) is not int or not (MIN_PREVIEW_SECONDS <= expires_in <= MAX_PREVIEW_SECONDS):
			self._access_gateway.reject_input("Preview lifetime must be between 30 and 3600 seconds.")

		page_doc = self._access_gateway.authorize_page_read(
			doctype=cleaned_doctype,
			name=cleaned_name,
			user=user,
		)
		self._provider.validate_target(
			doctype=cleaned_doctype,
			page_doc=page_doc,
			snapshot=cleaned_snapshot,
			user=user,
			access_gateway=self._access_gateway,
		)

		issued_at = int(self._clock())
		expires_at = issued_at + expires_in
		encoded_body = _encode_token_body(
			{
				"doctype": cleaned_doctype,
				"exp": expires_at,
				"iat": issued_at,
				"name": cleaned_name,
				"site": site_name,
				"snapshot": cleaned_snapshot,
			}
		)
		signed_token = f"{encoded_body}.{self._sign(encoded_body)}"
		if not TOKEN_SHAPE.fullmatch(signed_token):
			self._access_gateway.reject_input("The page name is too long for a preview address.")
		return PagePreviewLink(
			path=f"/api/method/{OPEN_PREVIEW_METHOD}?token={quote(signed_token, safe='')}",
			token=signed_token,
			doctype=cleaned_doctype,
			name=cleaned_name,
			snapshot=cleaned_snapshot,
			expires_at=expires_at,
			expires_in=expires_in,
		)

	def _verify_token(self, token: object) -> dict[str, object]:
		if not isinstance(token, str) or not TOKEN_SHAPE.fullmatch(token):
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)
		encoded_body, provided_signature = token.split(".", 1)
		expected_signature = self._sign(encoded_body)
		if not hmac.compare_digest(expected_signature, provided_signature):
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)
		try:
			claims = _decode_token_body(encoded_body)
		except (ValueError, TypeError):
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)
		expires_at = claims.get("exp")
		issued_at = claims.get("iat")
		if type(expires_at) is not int or type(issued_at) is not int or expires_at <= issued_at:
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)
		if int(self._clock()) >= expires_at:
			self._access_gateway.deny(EXPIRED_ADDRESS_MESSAGE)
		active_site = self._access_gateway.active_site()
		token_site = normalize_site_name(claims.get("site"))
		if not active_site or not token_site or not hmac.compare_digest(token_site, active_site):
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)
		return claims

	def open_preview(self, *, token: object) -> PagePreview:
		user = self._access_gateway.require_authenticated_member()
		claims = self._verify_token(token)
		cleaned_doctype = _clean_identifier(claims.get("doctype"))
		cleaned_name = _clean_identifier(claims.get("name"))
		if not cleaned_doctype or not cleaned_name:
			self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)

		raw_snapshot = claims.get("snapshot")
		cleaned_snapshot: str | None = None
		if raw_snapshot is not None:
			cleaned_snapshot = _clean_identifier(raw_snapshot)
			if not cleaned_snapshot:
				self._access_gateway.deny(INVALID_ADDRESS_MESSAGE)

		page_doc = self._access_gateway.authorize_page_read(
			doctype=cleaned_doctype,
			name=cleaned_name,
			user=user,
		)
		snapshot_doc = self._provider.validate_target(
			doctype=cleaned_doctype,
			page_doc=page_doc,
			snapshot=cleaned_snapshot,
			user=user,
			access_gateway=self._access_gateway,
		)
		rendered = self._provider.render_preview(
			doctype=cleaned_doctype,
			page_doc=page_doc,
			snapshot_doc=snapshot_doc,
		)
		apply_preview_no_store_headers()
		markup = rendered.html
		if rendered.is_template or holds_template_code(markup):
			# The body is source code, and only the site's renderer may run it.
			markup = f"<p>{html.escape(frappe._(TEMPLATE_NOTICE, context=TRANSLATION_CONTEXT))}</p>"
		title = "" if holds_template_code(rendered.title) else plain_public_text(rendered.title)
		return PagePreview(
			doctype=cleaned_doctype,
			name=cleaned_name,
			route=plain_public_text(rendered.route),
			title=title or plain_public_text(cleaned_name),
			# The only way out for every provider branch, hooked providers included.
			html=sanitize_public_html(markup),
			snapshot=cleaned_snapshot,
			source_state=rendered.source_state,
			published=rendered.published,
			expires_at=int(claims["exp"]),
		)


def default_page_preview_service() -> PagePreviewService:
	"""Construct `PagePreviewService` wired to Frappe's session, IDPass membership and page adapters."""
	return PagePreviewService(
		access_gateway=FrappePagePreviewAccessGateway(),
		provider=FrappePagePreviewProvider(),
	)


def create_page_preview_link(
	*,
	doctype: str,
	name: str,
	snapshot: str | None = None,
	expires_in: int = DEFAULT_PREVIEW_SECONDS,
) -> dict[str, object]:
	"""Public contract function issuing a signed time-limited preview link for one draft page or snapshot."""
	return (
		default_page_preview_service()
		.create_preview_link(
			doctype=doctype,
			name=name,
			snapshot=snapshot,
			expires_in=expires_in,
		)
		.to_dict()
	)


def open_page_preview(*, token: str) -> dict[str, object]:
	"""Public contract function opening a verified signed draft or snapshot preview."""
	return default_page_preview_service().open_preview(token=token).to_dict()
