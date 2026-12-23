"""Build the application manifest from the current site's installed apps."""

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

import frappe
from frappe import _
from frappe.handler import is_valid_http_method
from frappe.installer import update_site_config
from frappe.permissions import is_system_user
from frappe.utils.synchronization import filelock

from platform_core.shell.native_metadata import website_method_allowed


def normalize_entry_id(entry_id: str) -> str:
	"""Return the single comparable form of an id: trimmed, NFKC and lower case.

	The dotted capital I (U+0130) becomes a plain "i" first, so " Etiket " and "etiket" share one form.
	"""
	text = unicodedata.normalize("NFKC", entry_id).strip()
	return text.replace("\u0130", "i").lower()


class Clock(Protocol):
	"""Time source of the manifest service. `now` returns a time zone-aware instant."""

	def now(self) -> datetime: ...


class SystemClock:
	"""Production clock. It reads the server's current UTC time."""

	def now(self) -> datetime:
		return datetime.now(UTC)


class MissingClockError(TypeError):
	"""The service was built without a clock. It never falls back to the system time."""


def _public_entries(app: str, hook: str) -> list[dict[str, str]]:
	"""Return valid declarations. A later id that conflicts with an earlier one is rejected."""
	entries = []
	seen: set[str] = set()
	for declaration in frappe.get_hooks(hook, app_name=app):
		if not isinstance(declaration, dict):
			continue
		entry_id = declaration.get("id")
		title = declaration.get("title")
		if not (isinstance(entry_id, str) and isinstance(title, str) and title):
			continue
		entry_id = normalize_entry_id(entry_id)
		if not entry_id or entry_id in seen:
			continue
		seen.add(entry_id)
		entries.append({"id": entry_id, "title": title})
	return entries


class AppManifestService:
	"""Read the module manifest of the current site. The clock comes through the constructor."""

	def __init__(self, clock: Clock) -> None:
		if clock is None or not callable(getattr(clock, "now", None)):
			raise MissingClockError("AppManifestService needs a clock with a now() method.")
		self._clock = clock

	def _generated_at(self) -> str:
		instant = self._clock.now()
		if not isinstance(instant, datetime) or instant.utcoffset() is None:
			raise ValueError("The clock must return a time zone-aware datetime.")
		return instant.astimezone(UTC).isoformat()

	def read(self, tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
		"""Return static screen and help metadata plus role-filtered AI tool references."""
		generated_at = self._generated_at()
		installed = set(frappe.get_installed_apps(_ensure_on_bench=True))

		return {
			"version": 1,
			"generated_at": generated_at,
			"apps": [
				{
					"name": app,
					"screens": _public_entries(app, "app_module_screens"),
					"help_topics": _public_entries(app, "app_module_help_topics"),
					"tools": tools_by_app.get(app, []),
				}
				for app in sorted(installed - closed_modules())
			],
		}


# CC-53: a site owner closes a module and opens it again. The module keeps its data.
# The closed list lives in site_config.json, so each site decides on its own modules.
CLOSED_KEY = "closed_app_modules"
# The framework and the core cannot be closed. A site without them cannot run.
ALWAYS_OPEN = frozenset({"frappe", "platform_core"})
METHOD_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")


def _installed() -> set[str]:
	return set(frappe.get_installed_apps(_ensure_on_bench=True))


def _app_names(configured) -> set[str]:
	if not isinstance(configured, list):
		return set()
	return {app for app in configured if isinstance(app, str)} - ALWAYS_OPEN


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


class InstalledModule:
	"""Authorize a site-local action or a change to the current site's configuration."""

	def __init__(self, app: str) -> None:
		self.app = app

	def check_permission(self, operation: str, action: str | None = None):
		app = self.app
		if operation == "configure":
			frappe.only_for("System Manager")
		if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
			_deny()
		if operation == "configure":
			return
		if operation != "call" or app in closed_modules():
			_deny()
		path = _handler(app, action) if isinstance(action, str) else None
		if path is None:
			_deny()
		function = frappe.get_attr(path)
		if getattr(function, "__module__", "").partition(".")[0] != app:
			_deny()
		# The same rules as a direct call: the function is whitelisted, and a portal user
		# reaches only the methods on the website user list.
		frappe.is_whitelisted(function)
		is_valid_http_method(function)
		if not is_system_user() and not website_method_allowed(function):
			_deny()
		return function


# CC-58: a module action runs in this process. The request becomes one typed command first.
@dataclass(frozen=True, slots=True)
class ModuleCommand:
	"""One request for an action of an installed module. The values cannot change after it is built."""

	module: str
	action: str
	params: Mapping[str, object] = field(default_factory=dict)

	def __post_init__(self) -> None:
		if not isinstance(self.module, str) or not isinstance(self.action, str):
			_deny()
		if not isinstance(self.params, Mapping) or not all(isinstance(key, str) for key in self.params):
			_deny()
		object.__setattr__(self, "params", MappingProxyType(dict(self.params)))


class LocalModuleDispatcher:
	"""Run the registered handler of a module directly. No HTTP request leaves the server."""

	def dispatch(self, command: ModuleCommand):
		function = InstalledModule(command.module).check_permission("call", command.action)
		# get_newargs drops values the handler does not accept, and also ignore_permissions and flags.
		return function(**frappe.get_newargs(function, dict(command.params)))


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


def guard_closed_module_request() -> None:
	"""Check both the path and the submitted command, including Frappe overrides."""
	closed = closed_modules()
	if not closed:
		return
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", "") or ""
	route = next((path[len(prefix):] for prefix in METHOD_PREFIXES if path.startswith(prefix)), "")
	for method in (route, frappe.form_dict.get("cmd")):
		if not isinstance(method, str) or not method:
			continue
		for target in (method, frappe.override_whitelisted_method(method)):
			if target.partition(".")[0] in closed:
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


# CC-56: a module declares its setup steps in `app_module_setup_steps`, for example
# `app_module_setup_steps = {"default-tags": "notes.setup.create_default_tags"}`.
# The key is the step's fixed id. The core writes one success record per step in the site database.
SETUP_HOOK = "app_module_setup_steps"
# The success records are DefaultValue rows under this parent. The core adds no business doctype.
SETUP_LEDGER_PARENT = "__app_module_setup"


def _setup_key(app: str, step_id: str) -> str:
	return f"{app}:{step_id}"


class SetupLedger:
	"""Success records of module setup steps in the current site's database."""

	def is_done(self, app: str, step_id: str) -> bool:
		# A step that has never run has no ledger row to lock. Serialize its first
		# run on an existing site row, even if workers do not share a filesystem.
		if not frappe.db.get_value("DocType", "DefaultValue", "name", for_update=True):
			_deny()
		# A locking read sees the latest committed row, even inside an older transaction.
		filters = {"parent": SETUP_LEDGER_PARENT, "defkey": _setup_key(app, step_id)}
		return bool(frappe.db.get_value("DefaultValue", filters, "name", for_update=True))

	def mark_done(self, app: str, step_id: str) -> None:
		# The endpoint already allowed only the System Manager. The row is a core setup record.
		frappe.get_doc(
			{
				"doctype": "DefaultValue",
				"parent": SETUP_LEDGER_PARENT,
				"parenttype": "__default",
				"parentfield": "system_defaults",
				"defkey": _setup_key(app, step_id),
				"defvalue": "done",
			}
		).db_insert()

	def commit(self) -> None:
		frappe.db.commit()

	def rollback(self) -> None:
		frappe.db.rollback()


def _setup_steps(app: str) -> list[tuple[str, str]]:
	"""Return the declared steps in order. A step that points outside the module is refused."""
	declared = frappe.get_hooks(SETUP_HOOK, app_name=app)
	if not isinstance(declared, dict):
		return []
	steps = []
	seen: set[str] = set()
	for raw_id, path in declared.items():
		if isinstance(path, list):
			path = path[-1] if path else None
		if not isinstance(raw_id, str) or not isinstance(path, str) or not path.startswith(f"{app}."):
			_deny()
		step_id = normalize_entry_id(raw_id)
		if not step_id or step_id in seen:
			continue
		seen.add(step_id)
		steps.append((step_id, path))
	return steps


class ModuleSetup:
	"""Run the setup steps of one module once. The ledger comes through the constructor."""

	def __init__(self, ledger: SetupLedger) -> None:
		if ledger is None:
			raise TypeError("ModuleSetup needs a setup ledger.")
		self._ledger = ledger

	def run(self, app: str) -> dict:
		if (
			not isinstance(app, str)
			or app in ALWAYS_OPEN
			or app not in _installed()
			or app in closed_modules()
		):
			_deny()
		steps = []
		for step_id, path in _setup_steps(app):
			function = frappe.get_attr(path)
			if getattr(function, "__module__", "").partition(".")[0] != app:
				_deny()
			steps.append((step_id, function))
		results = []
		# Two calls at the same time wait for each other. The second one sees the success record.
		with filelock(CLOSED_KEY):
			if app in _app_names(frappe.get_site_config(cached=False).get(CLOSED_KEY)):
				_deny()
			for step_id, function in steps:
				if self._ledger.is_done(app, step_id):
					results.append({"id": step_id, "status": "skipped"})
					continue
				try:
					function()
					self._ledger.mark_done(app, step_id)
					self._ledger.commit()
				except BaseException:
					# An interrupted step leaves no success record and none of its own writes.
					self._ledger.rollback()
					raise
				results.append({"id": step_id, "status": "ran"})
		return {"module": app, "steps": results}
