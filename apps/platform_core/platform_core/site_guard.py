# SPDX-License-Identifier: MIT
"""Company site isolation for sessions and document list or read requests (CC-03)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from platform_core.session_storage import stored_sid

SESSION_SITE_FIELD = "site"
SITE_HEADER = "X-Frappe-Site-Name"
EDGE_HEADERS = ("X-Forwarded-For", "Forwarded")
LOOPBACK_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1", "[::1]"})
DOCUMENT_ROUTE_PREFIXES = ("/api/v2/document/", "/api/v2/document", "/api/resource/", "/api/v1/resource/")
METHOD_ROUTE = re.compile(r"^/api/(?:v[12]/)?method/([^/?#]+)")
READ_AND_LIST_METHODS = frozenset(
	{
		"frappe.client.get",
		"frappe.client.get_count",
		"frappe.client.get_list",
		"frappe.client.get_single_value",
		"frappe.client.get_value",
		"frappe.desk.form.load.getdoc",
		"frappe.desk.reportview.export_query",
		"frappe.desk.reportview.get",
		"frappe.desk.reportview.get_count",
		"frappe.desk.reportview.get_list",
		"platform_core.api.access.open_record_link",
		"platform_core.api.collection.export_list",
		"platform_core.api.collection.group_summary",
		"platform_core.api.meta.get_doctype",
		"platform_core.api.meta.get_schema",
	}
)
TRANSLATION_CONTEXT = "platform_core.site_guard"
DENIAL_MESSAGE = "This request is not valid for this site."


def normalize_site_name(raw_site: object) -> str:
	"""Return a lowercase hostname or site identifier without port."""
	if not isinstance(raw_site, str):
		return ""
	text = raw_site.strip().lower()
	if not text:
		return ""
	if text.startswith("["):
		end = text.find("]")
		return text[: end + 1] if end != -1 else text
	if text.count(":") == 1:
		return text.split(":", 1)[0].strip()
	return text


def is_document_or_list_request(path: str, command: str = "") -> bool:
	"""True when the HTTP route targets document list or direct record reading."""
	clean_path = (path or "").strip()
	if any(
		clean_path == prefix.rstrip("/") or clean_path.startswith(prefix.rstrip("/") + "/")
		for prefix in DOCUMENT_ROUTE_PREFIXES
	):
		return True
	resolved_method = (command or "").strip()
	if not resolved_method:
		match = METHOD_ROUTE.match(clean_path)
		resolved_method = match.group(1) if match else ""
	return resolved_method in READ_AND_LIST_METHODS


@dataclass(frozen=True, slots=True)
class RequestSiteContext:
	"""Snapshot of the site attributes observed on one incoming request."""

	active_site: str
	initialised: bool
	method: str
	path: str
	command: str
	host_site: str
	header_site: str
	query_site: str
	edge_forwarded: bool
	has_authorization_header: bool
	raw_session_id: str
	session_id: str
	session_user: str
	session_site: str


class SessionSiteStore(Protocol):
	"""Persistence port that binds a session identifier to one company site."""

	def bind_site(self, session_id: str, site: str) -> None:
		"""Record the owning site of an authenticated session."""

	def bound_site(self, session_id: str) -> str:
		"""Return the recorded site for `session_id`, or an empty string if unset."""


class SiteRuntime(Protocol):
	"""Runtime port providing current site, session and request state."""

	def active_site(self) -> str:
		"""Return the site bound to the current execution context."""

	def current_session(self) -> tuple[str, str]:
		"""Return `(session_id, session_user)` for the current execution context."""

	def request_context(self) -> RequestSiteContext | None:
		"""Return a snapshot of the active HTTP request, or `None` outside HTTP."""

	def clear_untrusted_session(self) -> None:
		"""Drop any authenticated user attached to a cross-site session."""

	def deny(self) -> None:
		"""Abort the request with the framework permission error."""


class InMemorySessionSiteStore:
	"""In-memory `SessionSiteStore` for isolated service tests."""

	def __init__(self) -> None:
		self._sites: dict[str, str] = {}

	def bind_site(self, session_id: str, site: str) -> None:
		normalized_site = normalize_site_name(site)
		if session_id and session_id != "Guest" and normalized_site:
			self._sites[session_id] = normalized_site

	def bound_site(self, session_id: str) -> str:
		if not session_id or session_id == "Guest":
			return ""
		return self._sites.get(session_id, "")


class FrappeSessionSiteStore:
	"""Stores and reads the session's owning site in Frappe session data and Redis cache."""

	def bind_site(self, session_id: str, site: str) -> None:
		import frappe

		normalized_site = normalize_site_name(site)
		if not session_id or session_id == "Guest" or not normalized_site:
			return
		session = getattr(frappe.local, "session", None)
		session_payload = getattr(session, "data", None) if session is not None else None
		if isinstance(session_payload, dict):
			session_payload[SESSION_SITE_FIELD] = normalized_site
		session_obj = getattr(frappe.local, "session_obj", None)
		obj_data = getattr(getattr(session_obj, "data", None), "data", None)
		if isinstance(obj_data, dict):
			obj_data[SESSION_SITE_FIELD] = normalized_site
		cache = getattr(frappe, "cache", None)
		if cache is None:
			return
		try:
			session_id = stored_sid(session_id)
			cached = cache.hget("session", session_id)
			if isinstance(cached, dict) and isinstance(cached.get("data", cached), dict):
				cached.get("data", cached)[SESSION_SITE_FIELD] = normalized_site
				cache.hset("session", session_id, cached)
		except Exception:
			return

	def bound_site(self, session_id: str) -> str:
		import frappe

		if not session_id or session_id == "Guest":
			return ""
		session = getattr(frappe.local, "session", None)
		session_payload = getattr(session, "data", None) if session is not None else None
		if isinstance(session_payload, dict):
			direct = normalize_site_name(session_payload.get(SESSION_SITE_FIELD))
			if direct:
				return direct
		cache = getattr(frappe, "cache", None)
		if cache is None:
			return ""
		try:
			session_id = stored_sid(session_id)
			cached = cache.hget("session", session_id)
		except Exception:
			return ""
		if isinstance(cached, dict) and isinstance(cached.get("data", cached), dict):
			return normalize_site_name(cached.get("data", cached).get(SESSION_SITE_FIELD))
		return ""


class FrappeSiteRuntime:
	"""Reads HTTP request and session state from `frappe.local`."""

	def active_site(self) -> str:
		import frappe

		return normalize_site_name(getattr(frappe.local, "site", None))

	def current_session(self) -> tuple[str, str]:
		import frappe

		session = getattr(frappe.local, "session", None)
		if session is None:
			return "", "Guest"
		sid = str(session.get("sid") or "")
		user = str(session.get("user") or "Guest")
		return sid, user

	def request_context(self) -> RequestSiteContext | None:
		import frappe

		request = getattr(frappe.local, "request", None)
		if request is None:
			return None
		headers = getattr(request, "headers", None) or {}
		args = getattr(request, "args", None) or {}
		cookies = getattr(request, "cookies", None) or {}
		form_dict = getattr(frappe, "form_dict", None) or {}
		raw_host = getattr(request, "host", None) or headers.get("Host", "")
		host_site = normalize_site_name(raw_host)
		# The routing hook resolved the host against the site directory, never a client parameter.
		pinned = normalize_site_name(getattr(frappe.local, "request_site", None))
		if host_site not in LOOPBACK_HOSTS and pinned and pinned == self.active_site():
			host_site = pinned
		command = str(form_dict.get("cmd") or args.get("cmd") or "")
		query_site_value = args.get("site")
		if query_site_value is None and is_document_or_list_request(
			getattr(request, "path", "") or "", command
		):
			query_site_value = form_dict.get("site")
		sid, user = self.current_session()
		session = getattr(frappe.local, "session", None)
		session_data = getattr(session, "data", None) if session is not None else None
		inline_site = (
			normalize_site_name(session_data.get(SESSION_SITE_FIELD))
			if isinstance(session_data, dict)
			else ""
		)
		raw_sid = str(cookies.get("sid") or form_dict.get("sid") or args.get("sid") or "")
		return RequestSiteContext(
			active_site=self.active_site(),
			initialised=bool(getattr(frappe.local, "initialised", False)),
			method=str(getattr(request, "method", "GET") or "GET").upper(),
			path=str(getattr(request, "path", "") or ""),
			command=command,
			host_site=host_site,
			header_site=normalize_site_name(headers.get(SITE_HEADER)),
			query_site=normalize_site_name(query_site_value),
			edge_forwarded=any(name in headers for name in EDGE_HEADERS),
			has_authorization_header=bool(headers.get("Authorization")),
			raw_session_id=raw_sid,
			session_id=sid,
			session_user=user,
			session_site=inline_site,
		)

	def clear_untrusted_session(self) -> None:
		import frappe

		frappe.local.session = frappe._dict({"user": "Guest", "sid": "Guest", "data": frappe._dict()})
		if hasattr(frappe, "set_user"):
			try:
				frappe.set_user("Guest")
			except Exception:
				frappe.local.session.user = "Guest"

	def deny(self) -> None:
		import frappe

		frappe.throw(frappe._(DENIAL_MESSAGE, context=TRANSLATION_CONTEXT), frappe.PermissionError)


class SiteGuard:
	"""Verifies that every session and document read or list request stays within its company site."""

	def __init__(self, runtime: SiteRuntime, session_store: SessionSiteStore) -> None:
		self._runtime = runtime
		self._session_store = session_store

	def bind_session(self) -> None:
		"""Attach the current active site to the newly created authenticated session."""
		active_site = self._runtime.active_site()
		session_id, session_user = self._runtime.current_session()
		if not active_site or not session_user or session_user == "Guest":
			return
		if not session_id or session_id == "Guest":
			return
		self._session_store.bind_site(session_id, active_site)

	def verify_request(self, *, after_auth: bool = False) -> None:
		"""Validate host, site headers, query selectors and session site ownership."""
		context = self._runtime.request_context()
		if context is None or context.method == "OPTIONS":
			return
		document_access = is_document_or_list_request(context.path, context.command)
		active_site = context.active_site
		if not active_site:
			if context.initialised or document_access:
				self._runtime.deny()
			return

		if context.host_site not in LOOPBACK_HOSTS:
			if context.host_site != active_site:
				self._runtime.deny()
			if context.header_site and context.header_site != context.host_site:
				self._runtime.deny()

		if context.header_site:
			if context.header_site != active_site:
				self._runtime.deny()
			if context.edge_forwarded and context.host_site in LOOPBACK_HOSTS:
				self._runtime.deny()

		if document_access and context.query_site and context.query_site != active_site:
			self._runtime.deny()

		if context.session_user and context.session_user != "Guest":
			bound_site = context.session_site or self._session_store.bound_site(context.session_id)
			if bound_site and bound_site != active_site:
				self._runtime.clear_untrusted_session()
				self._runtime.deny()
			return

		if document_access and context.raw_session_id and context.raw_session_id != "Guest":
			if after_auth or not context.has_authorization_header:
				self._runtime.deny()


def default_site_guard() -> SiteGuard:
	"""Construct a `SiteGuard` wired to Frappe's request runtime and session store."""
	return SiteGuard(runtime=FrappeSiteRuntime(), session_store=FrappeSessionSiteStore())


def bind_current_session() -> None:
	"""Hook helper for binding a newly created session to the current site."""
	default_site_guard().bind_session()


def verify_current_request(*, after_auth: bool = False) -> None:
	"""Hook helper for verifying site consistency on the active HTTP request."""
	default_site_guard().verify_request(after_auth=after_auth)
