# SPDX-License-Identifier: MIT
"""Raven follows the company membership of the site (CC-P439, docs/decisions/0049-raven-trial.md).

Raven v3.3.0 is a separate app of the trial site. Its code is not copied here and the core does not
require it. This thin adapter binds Raven to the rules the core already enforces:

1. Same session. Raven runs on the site of the company, so the panel cookie session opens `/raven`.
   Members are Website Users (G-16), and `native_metadata` lets a Website User call only listed
   methods. `method_allowed`, a `website_user_method_checks` hook, adds Raven's own methods and a few
   generic record methods on Raven document types, for a member with an active membership and the
   "Raven User" role.
2. Membership end. `session_policy` already closes the cookie sessions. A token identity (the Raven
   native app signs in with OAuth) has no session record, so `guard_request` runs in `auth_hooks` and
   refuses every Raven entry of a user without an active membership of the site's company. The record
   hooks in `access.hooks` also close Raven records to that user, from any entry.
3. Other company. Each company has its own site and database. A user of another company has no
   membership here, so every Raven entry answers the same 404, whether the channel exists or not.

`apply_settings` runs after Raven's install and after every migration: the "Raven User" role gets
no Desk access, so idpass may give it to Website Users, and Raven's own model calls stay off.
"""

from __future__ import annotations

import frappe
from frappe import _

from platform_core.identity import api as identity_api

EXEMPT_USERS = frozenset({"", "Guest", "Administrator"})

RAVEN_APP = "raven"
RAVEN_ROLE = "Raven User"
RAVEN_SETTINGS = "Raven Settings"
# Every Raven v3.3.0 document type starts with this text.
DOCTYPE_PREFIX = "Raven "
PAGE_ROOT = "raven"
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
RECORD_PREFIXES = ("/api/resource/", "/api/v1/resource/", "/api/v2/document/")
# Generic Frappe methods the Raven web client calls. They pass only with a Raven `doctype` argument.
RECORD_METHODS = frozenset(
	{
		"frappe.client.get_value",
		"frappe.client.get_count",
		"frappe.client.get_single_value",
		"frappe.client.set_value",
		"frappe.desk.reportview.get_count",
		"frappe.handler.upload_file",
	}
)
UPLOAD_METHOD = "frappe.handler.upload_file"
# Raven's own model calls would send field data around the model gateway. They stay off.
MODEL_SETTINGS = ("enable_ai_integration", "enable_openai_services", "enable_local_llm", "enable_google_apis")
CONTEXT = "platform_core.access"


def is_raven_doctype(doctype: object) -> bool:
	return isinstance(doctype, str) and doctype.startswith(DOCTYPE_PREFIX)


def membership_closed(user: str | None) -> bool:
	"""True when `user` has no active membership of the site's company. Read again on every call."""
	if not user or user in EXEMPT_USERS:
		return False
	return not identity_api.is_site_member(user)


def model_calls_on() -> bool:
	"""True when any of Raven's own model settings is on. The conductor's channel stays closed then."""
	return any(frappe.db.get_single_value(RAVEN_SETTINGS, field) for field in MODEL_SETTINGS)


def record_closed(doctype: object, user: str | None) -> bool:
	"""The record hooks close every Raven record to a user without an active membership."""
	return is_raven_doctype(doctype) and membership_closed(user)


def is_raven_request(path: str, form: dict) -> bool:
	"""True for the Raven page, a Raven method, a Raven record or a generic call on a Raven type."""
	page = (path or "").strip("/")
	if page == PAGE_ROOT or page.startswith(PAGE_ROOT + "/"):
		return True
	for prefix in RECORD_PREFIXES:
		if path.startswith(prefix) and is_raven_doctype(path[len(prefix) :].partition("/")[0]):
			return True
	methods = [path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)]
	methods.append(form.get("cmd"))
	for method in methods:
		if isinstance(method, str) and (
			method.startswith(RAVEN_APP + ".") or frappe.override_whitelisted_method(method).startswith(RAVEN_APP + ".")
		):
			return True
	return is_raven_doctype(form.get("doctype"))


def guard_request() -> None:
	"""`auth_hooks` entry: a user without an active membership reaches no Raven entry.

	The answer is the same 404 for every Raven address, so it shows no channel or message.
	"""
	request = getattr(frappe.local, "request", None)
	if request is None or not is_raven_request(getattr(request, "path", "") or "", frappe.form_dict):
		return
	if not membership_closed(frappe.session.user):
		return
	frappe.throw(_("The page or record was not found.", context=CONTEXT), frappe.DoesNotExistError)


def _dotted_name(target) -> str:
	module = getattr(target, "__module__", None)
	name = getattr(target, "__qualname__", None) or getattr(target, "__name__", None)
	return f"{module}.{name}" if isinstance(module, str) and isinstance(name, str) else ""


def method_allowed(target) -> bool:
	"""Website User allowlist addition for Raven. Raven still checks its own permissions."""
	name = _dotted_name(target)
	if not name.startswith(RAVEN_APP + "."):
		if name not in RECORD_METHODS or not is_raven_doctype(frappe.form_dict.get("doctype")):
			return False
		# `upload_file` runs the method that its form names. That would open every other method.
		if name == UPLOAD_METHOD and frappe.form_dict.get("method"):
			return False
	user = frappe.session.user
	if not user or user in EXEMPT_USERS or membership_closed(user):
		return False
	return RAVEN_ROLE in frappe.get_roles(user)


def apply_settings(app_name: str | None = None) -> None:
	"""After Raven's install and every migration: no Desk access for members, no Raven model calls."""
	if app_name not in (None, RAVEN_APP) or RAVEN_APP not in frappe.get_installed_apps():
		return
	if frappe.db.exists("Role", RAVEN_ROLE):
		role = frappe.get_doc("Role", RAVEN_ROLE)
		if role.desk_access:
			# A save, not a column write: Frappe then sets the user type of the role's users again.
			# Install and migration run as Administrator, so the normal permission check passes.
			role.desk_access = 0
			role.save()
	changes = {field: 0 for field in MODEL_SETTINGS if frappe.db.get_single_value(RAVEN_SETTINGS, field)}
	if changes:
		frappe.db.set_single_value(RAVEN_SETTINGS, changes)
