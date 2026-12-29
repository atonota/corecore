"""Use Frappe's native workspace/sidebar resolution for Website Users."""

from urllib.parse import urlsplit

import frappe
from frappe.desk.desktop import get_workspaces
from frappe.desk.doctype.sidebar.sidebar import SidebarContext, get_navigable_modules, resolve_sidebar
from frappe.desk.utils import is_item_allowed
from frappe.locale import get_date_format, get_first_day_of_the_week, get_locale_value, get_time_format
from frappe.translate import get_all_languages
from frappe.utils import cint, get_system_timezone

from platform_core import subscription
from platform_core.locale_chain import is_open_language
from platform_core.shell.app_modules import closed_modules
from platform_core.shell.branding import site_branding
from platform_core.shell.cache import (
	BOOTSTRAP_KEY_PREFIX,
	bootstrap_generation,
	initialize_bootstrap_generation,
	permission_version,
)
from platform_core.shell.serialization import digest
from platform_core.shell.session_locale import get_locale
from platform_core.shell.term_overrides import site_terms
from platform_core.time_values import default_tzdb

BOOTSTRAP_CACHE_SECONDS = 60
# These roles manage the permissions of the site (`access/tenant_admin.py`).
PERMISSION_ADMINS = frozenset({"Administrator", "System Manager", "Tenant Admin"})

SIDEBAR_FIELDS = (
	"name",
	"module",
	"label",
	"app",
	"header_icon",
	"module_onboarding",
	"customized",
	"computed",
	"workspaces",
)
ITEM_FIELDS = (
	"key",
	"label",
	"link_to",
	"link_type",
	"type",
	"icon",
	"child",
	"collapsible",
	"indent",
	"keep_closed",
	"url",
	"show_arrow",
	"filters",
	"route_options",
	"tab",
	"open_in_new_tab",
	"is_default_module",
	"hidden",
	"derived",
)


def safe_url(value: str | None) -> bool:
	if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
		return False
	if "\\" in value or value != value.strip():
		return False
	try:
		url = urlsplit(value)
	except ValueError:
		return False
	if not url.scheme:
		return value.startswith("/") and not value.startswith("//")
	if url.scheme != "https" and not (url.scheme == "http" and cint(frappe.conf.developer_mode)):
		return False
	if not url.hostname or url.username is not None or url.password is not None:
		return False
	try:
		url.port
	except ValueError:
		return False
	hosts = frappe.conf.get("shell_navigation_hosts")
	return isinstance(hosts, list) and any(
		isinstance(host, str) and host.lower() == url.hostname for host in hosts
	)


def project_sidebar(source: dict) -> dict:
	data = {key: source[key] for key in SIDEBAR_FIELDS if key in source}
	items = []
	for row in source.get("items", []):
		if row.get("link_type") in {"URL", "Help"} and not safe_url(row.get("url")):
			continue
		item = {key: row[key] for key in ITEM_FIELDS if key in row}
		if item.get("url") and not safe_url(item["url"]):
			del item["url"]
		if isinstance(report := row.get("report"), dict):
			item["report"] = {key: report[key] for key in ("report_type", "ref_doctype") if key in report}
		items.append(item)
	return {**data, "items": items}


def get_bootstrap(user: str) -> dict:
	if not user or user == "Guest" or user != frappe.session.user:
		frappe.throw(
			frappe._("Log in to access this resource.", context="shell.session"), frappe.PermissionError
		)
	generation = bootstrap_generation(user) or initialize_bootstrap_generation(user)
	version = permission_version()
	language = frappe.local.lang or frappe.get_cached_value("User", user, "language") or "en"
	roles = sorted(frappe.get_roles(user))
	# Language, market and currency are part of the key: two markets never share one response.
	locale = get_locale(user)
	# Another worker owns the generation. This request must not publish under it.
	if generation is None:
		return _build_bootstrap(user, version, language, roles, locale)
	key = f"{_bootstrap_cache_key(version, language, roles, locale)}:{generation}"
	cached = frappe.cache.get_value(key, user=user, expires=True)
	if cached is not None:
		return cached

	payload = _build_bootstrap(user, version, language, roles, locale)
	# A concurrent permission commit can retire this generation while the build runs.
	# Store only under the generation read before the build, never under the new one.
	frappe.cache.set_value(key, payload, user=user, expires_in_sec=BOOTSTRAP_CACHE_SECONDS)
	# Logout advances the generation before deleting keys. Remove our write if it missed that sweep.
	if bootstrap_generation(user) != generation:
		frappe.cache.delete_value(key, user=user)
	return payload


def site_environment() -> str:
	"""Tell the panel whether this site is live or a trial (site config `site_environment`).

	A site without the setting is live. The names of the live environment are read in any letter case, so a
	live site never calls its real data a trial. Every other name, such as "alpha" or "beta", is a trial site.
	"""
	name = str(frappe.conf.get("site_environment") or "").strip().lower()
	return "live" if name in {"", "live", "prod", "production"} else "test"


def _bootstrap_cache_key(version: str, language: str, roles: list[str], locale: dict) -> str:
	scope = digest(
		[
			language,
			roles,
			locale,
			cint(frappe.conf.developer_mode),
			frappe.conf.get("shell_navigation_hosts"),
			# A new TZDB release on the server must not be hidden behind a cached response (CC-P260).
			default_tzdb().version(),
			site_environment(),
		]
	)
	return f"{BOOTSTRAP_KEY_PREFIX}{version}:{scope}"


def _app_workspace_visible(app: str | None, closed: set[str], workspace: str | None = None) -> bool:
	if not isinstance(app, str) or not app:
		return True
	if app in closed:
		return False
	checker = getattr(subscription, "module_workspace_visible", None)
	return True if not callable(checker) else bool(checker(app, workspace))


def _build_bootstrap(user: str, version: str, language: str, roles: list[str], locale: dict) -> dict:
	closed = closed_modules()
	context = SidebarContext.for_modules(get_navigable_modules(), user)
	pages = [
		page
		for page in get_workspaces()["pages"]
		if not page.get("is_hidden")
		and _app_workspace_visible(page.get("app"), closed, page.get("name"))
		and (not page.get("for_user") or page.get("for_user") == user)
		and workspace_target_allowed(page, context.perm_ctx)
	]
	# The native Workspace Manager override includes hidden pages. A headless
	# navigation payload must not expose those pages or reference them elsewhere.
	allowed_names = {page["name"] for page in pages}
	context.perm_ctx.allowed_workspaces = allowed_names
	context.workspaces = {
		module: [name for name in names if name in allowed_names]
		for module, names in context.workspaces.items()
	}
	context.private_rows = {
		module: [row for row in rows if row.get("link_to") in allowed_names]
		for module, rows in context.private_rows.items()
	}
	apps = frappe.get_installed_apps()
	sidebars = []
	for shell in context.bases:
		resolved = resolve_sidebar(shell, user, context)
		if not resolved or (
			resolved.app and (resolved.app not in apps or not _app_workspace_visible(resolved.app, closed))
		):
			continue
		data = project_sidebar(resolved.as_boot_entry())
		if any(item.get("type") == "Link" for item in data["items"]):
			sidebars.append({"name": shell, "data": data})

	user_doc = frappe.get_cached_doc("User", user)
	payload = {
		"user": {
			"name": user,
			"full_name": user_doc.full_name,
			"language": language,
			"roles": roles,
		},
		"installed_apps": apps,
		"environment": site_environment(),
		"formatting": {
			"time_zone": get_system_timezone(),
			"currency": frappe.get_system_settings("currency") or None,
			# CC-P334: the Language record of a market locale holds its number format, as for dates.
			"number_format": get_locale_value("number_format", language)
			or frappe.get_system_settings("number_format")
			or "#,###.##",
			"rounding_method": frappe.get_system_settings("rounding_method") or "Banker's Rounding (legacy)",
			# Frappe 16 reads these from the Language record first, then System Settings (frappe/locale.py).
			"date_format": get_date_format(language),
			"time_format": get_time_format(language),
			"first_day_of_the_week": get_first_day_of_the_week(language),
			# CC-P260: the client compares this release with its own before it shows future times.
			"tzdb_version": default_tzdb().version(),
		},
		"locale": locale,
		"languages": enabled_languages(),
		# The brand of this site only. The record's save retires cached responses.
		"branding": site_branding(),
		# CC-P304: the tenant's own terms of this language and their version. A saved term retires
		# cached responses, so the next bootstrap carries it without a build.
		"terms": site_terms(language),
		"workspaces": [
			{
				"name": page["name"],
				"title": page.get("label") or frappe._(page.get("title") or page["name"]),
				"module": page.get("module"),
				"app": page.get("app"),
				"parent_page": page.get("parent_page") if page.get("parent_page") in allowed_names else None,
				"icon": page.get("icon"),
			}
			for page in pages
			if not page.get("app") or page.get("app") in apps
		],
		"sidebars": sidebars,
		"doctype_names": doctype_names(sidebars, context.perm_ctx.can_read, roles),
		"role_names": role_names(roles),
		"perm_version": version,
	}
	payload["meta_hash"] = digest(payload)
	return payload


def doctype_names(sidebars: list[dict], readable, roles: list[str]) -> dict[str, str]:
	"""Display names of the record types that the menu does not already name.

	The panel shows these in lists, link fields and admin tables. A user gets the names of the types they
	can read. A permission administrator gives rights on types they cannot read, so they get every name.
	A name equal to its source is sent too: the panel then knows that a typed text is a type of its own.
	Child tables have no page, so they are left out.
	"""
	in_menu = {
		link.get("link_to")
		for sidebar in sidebars
		for link in sidebar["data"]["items"]
		if link.get("link_type") == "DocType"
	}
	# list-limit: the record types of the installed applications, fixed by their code.
	names = set(frappe.get_all("DocType", filters={"istable": 0}, pluck="name")) - in_menu
	if not PERMISSION_ADMINS.intersection(roles):
		names &= set(readable or ())
	return {name: frappe._(name) for name in sorted(names)}


def role_names(roles: list[str]) -> dict[str, str]:
	"""Display names of the roles for a user who manages permissions. Other users get only their own roles.

	Every role is sent, also one whose name equals its source. The panel then sees when two roles share
	a name and shows the technical name next to it, so nobody gives a right to the wrong role.
	"""
	if not PERMISSION_ADMINS.intersection(roles):
		return {name: frappe._(name) for name in roles}
	# list-limit: every role of the site, so no role is shown without its name.
	return {name: frappe._(name) for name in frappe.get_all("Role", pluck="name", order_by="name asc")}


def enabled_languages() -> list[dict]:
	"""Enabled Language records of the open languages as code and display name, in a stable order."""
	rows = get_all_languages(with_language_name=True) or []
	return sorted(
		(
			{"code": row["language_code"], "name": row["language_name"]}
			for row in rows
			if is_open_language(row["language_code"])
		),
		key=lambda row: row["code"],
	)


def workspace_target_allowed(page: dict, context) -> bool:
	if page.get("type") == "URL":
		return safe_url(page.get("external_link"))
	if page.get("type") == "Link":
		link_type = page.get("link_type") or ""
		if link_type in {"URL", "Help"}:
			return safe_url(page.get("external_link"))
		return bool(page.get("link_to")) and is_item_allowed(page["link_to"], link_type, context)
	return True


def compact_bootstrap(payload: dict) -> dict:
	"""Keep every field the panel needs to open, without a broken navigation tree."""
	summary = {
		"user": {**payload["user"], "roles": []},
		"environment": payload["environment"],
		"formatting": payload["formatting"],
		"locale": payload["locale"],
		"languages": payload["languages"],
		"branding": payload["branding"],
		"terms": payload["terms"],
		"installed_apps": [],
		"workspaces": [],
		"sidebars": [],
		"perm_version": payload["perm_version"],
		"truncated": True,
	}
	return {**summary, "meta_hash": digest(summary)}
