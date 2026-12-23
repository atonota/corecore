"""Build the application manifest from the current site's installed apps."""

import frappe
from frappe import _
from frappe.installer import update_site_config
from frappe.permissions import is_system_user
from frappe.utils.synchronization import filelock

from platform_core.shell.native_metadata import website_method_allowed


def _public_entries(app: str, hook: str) -> list[dict[str, str]]:
	entries = []
	for declaration in frappe.get_hooks(hook, app_name=app):
		if not isinstance(declaration, dict):
			continue
		entry_id = declaration.get("id")
		title = declaration.get("title")
		if isinstance(entry_id, str) and entry_id and isinstance(title, str) and title:
			entries.append({"id": entry_id, "title": title})
	return entries


def read_manifest(tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
	"""Return static screen and help metadata plus role-filtered AI tool references."""
	installed = set(frappe.get_installed_apps(_ensure_on_bench=True))

	return {
		"version": 1,
		"apps": [
			{
				"name": app,
				"screens": _public_entries(app, "app_module_screens"),
				"help_topics": _public_entries(app, "app_module_help_topics"),
				"tools": tools_by_app.get(app, []),
			}
			for app in sorted(installed)
		],
	}


# CC-53: a site owner closes a module and opens it again. The module keeps its data.
# The closed list lives in site_config.json, so each site decides on its own modules.
CLOSED_KEY = "closed_app_modules"
# The framework and the core cannot be closed. A site without them cannot run.
ALWAYS_OPEN = frozenset({"frappe", "platform_core"})
METHOD_PREFIXES = ("/api/method/", "/api/v2/method/")


def _installed() -> set[str]:
	return set(frappe.get_installed_apps(_ensure_on_bench=True))


def _app_names(configured) -> set[str]:
	if not isinstance(configured, list):
		return set()
	return {app for app in configured if isinstance(app, str)}


def closed_modules() -> set[str]:
	"""Return the modules the current site has closed."""
	return _app_names(frappe.conf.get(CLOSED_KEY))


def _deny() -> None:
	frappe.throw(_("This module is not available."), frappe.PermissionError)


def _handler(app: str, action: str) -> str | None:
	"""Return the dotted path the module declares for the action, or None."""
	declared = frappe.get_hooks("app_module_actions", app_name=app)
	path = declared.get(action) if isinstance(declared, dict) else None
	if isinstance(path, list):
		path = path[-1] if path else None
	# A module may only point at its own code. Another app's function is refused.
	if not isinstance(path, str) or not path.startswith(f"{app}."):
		return None
	return path


def call_action(app: str, action: str, params: dict) -> object:
	"""Run a module action. A closed, unknown or core app is refused before its code runs."""
	if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed() or app in closed_modules():
		_deny()
	path = _handler(app, action) if isinstance(action, str) else None
	if path is None:
		_deny()
	function = frappe.get_attr(path)
	# The same rules as a direct call: the function is whitelisted, and a portal user
	# reaches only the methods on the website user list.
	frappe.is_whitelisted(function)
	if not is_system_user() and not website_method_allowed(function):
		_deny()
	# frappe.call drops unknown arguments and the ignore_permissions and flags arguments.
	# The handler writes the module's own doctypes and checks their permissions itself.
	return frappe.call(function, **params)


def set_state(app: str, enabled: bool) -> dict:
	"""Close or open a module on the current site. No record of the module is changed or deleted."""
	if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
		_deny()
	# Read the list again under a lock, so two changes at the same time both stay.
	with filelock(CLOSED_KEY):
		closed = _app_names(frappe.get_site_config(cached=False).get(CLOSED_KEY))
		if enabled:
			closed.discard(app)
		else:
			closed.add(app)
		# An empty list stays in the site file, so it also overrides a list in common_site_config.json.
		update_site_config(CLOSED_KEY, sorted(closed), validate=False)
	return {"module": app, "enabled": bool(enabled)}


def _request_app() -> str | None:
	"""Return the app of the method that the current request calls, or None."""
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", "") or ""
	command = frappe.form_dict.get("cmd")
	if isinstance(command, str) and command:
		method = command
	else:
		method = next((path[len(prefix) :] for prefix in METHOD_PREFIXES if path.startswith(prefix)), "")
	app, separator, _rest = method.partition(".")
	return app if separator else None


def guard_closed_module_request() -> None:
	"""Refuse a direct call into a closed module before Frappe runs it."""
	closed = closed_modules()
	if closed and _request_app() in closed:
		_deny()


def refuse_closed_module_insert(doc, method=None) -> None:
	"""Refuse a new record of a closed module, from any entry. Existing records stay."""
	closed = closed_modules()
	if not closed or frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	try:
		app = frappe.get_doctype_app(doc.doctype)
	except (KeyError, frappe.DoesNotExistError):
		return
	if app in closed:
		_deny()
