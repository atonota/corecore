"""Build the application manifest from the current site's installed apps."""

import frappe
from frappe import _
from frappe.installer import update_site_config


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


def _installed() -> set[str]:
	return set(frappe.get_installed_apps(_ensure_on_bench=True))


def closed_modules() -> set[str]:
	"""Return the modules the current site has closed."""
	configured = frappe.conf.get(CLOSED_KEY)
	if not isinstance(configured, list):
		return set()
	return {app for app in configured if isinstance(app, str)}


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
	# The handler writes the module's own doctypes and checks their permissions itself.
	return frappe.get_attr(path)(**params)


def set_state(app: str, enabled: bool) -> dict:
	"""Close or open a module on the current site. No record of the module is changed or deleted."""
	if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
		_deny()
	closed = closed_modules()
	if enabled:
		closed.discard(app)
	else:
		closed.add(app)
	# update_site_config removes a key only for the literal "None".
	update_site_config(CLOSED_KEY, sorted(closed) if closed else "None", validate=False)
	return {"module": app, "enabled": bool(enabled)}
