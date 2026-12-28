"""Build the application manifest from the current site's installed apps."""

import hashlib
import logging
import math
import os
import re
import sys
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from types import MappingProxyType
from typing import Protocol

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_field
from frappe.handler import is_valid_http_method
from frappe.installer import update_site_config
from frappe.permissions import is_system_user
from frappe.utils.synchronization import filelock

from platform_core.shell.error_response import ErrorResponseService, error_response_service
from platform_core import subscription
from platform_core.market_gate import ModuleMarketGate, module_market_gate
from platform_core.shell.native_metadata import website_method_allowed

logger = logging.getLogger(__name__)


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
	return [
		{"id": entry_id, "title": declaration["title"]} for entry_id, declaration in _declarations(app, hook)
	]


def _declarations(app: str, hook: str) -> Iterator[tuple[str, dict]]:
	"""Yield each declaration with an id and a title once, under its normalized id."""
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
		yield entry_id, declaration


# CC-P404: a screen declaration may name its route, file, version, file digest and permission.
# A declaration with only `id` and `title` keeps the old form. The file must be a script in the
# declaring app's own public folder, served by this site under /assets/<app>/.
SCREEN_KEYS = ("route", "file", "version", "sha256", "permission")
MAX_SCREEN_FILE_BYTES = 5_242_880
_SCREEN_ROUTE = re.compile(r"/[a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*")
_SCREEN_FILE_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SCREEN_FILE_SUFFIXES = (".js", ".mjs")
_SCREEN_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ASSET_APP = re.compile(r"/assets/([^/]+)/")


class ScreenDeclarationError(ValueError):
	"""A versioned screen declaration is refused. `reason` is a stable machine-readable code."""

	def __init__(self, reason: str) -> None:
		super().__init__(reason)
		self.reason = reason


class ScreenFiles(Protocol):
	"""Reads a file of an installed app's public folder. Returns its SHA-256 digest in hex."""

	def digest(self, app: str, parts: tuple[str, ...]) -> str: ...


class AppPublicFiles:
	"""Production reader. The file must stay inside `<app>/public` after links are resolved."""

	def digest(self, app: str, parts: tuple[str, ...]) -> str:
		root = os.path.realpath(frappe.get_app_path(app, "public"))
		path = os.path.realpath(os.path.join(root, *parts))
		if os.path.commonpath([root, path]) != root:
			raise ScreenDeclarationError("file_outside_app")
		if not os.path.isfile(path):
			raise ScreenDeclarationError("missing_file")
		if os.path.getsize(path) > MAX_SCREEN_FILE_BYTES:
			raise ScreenDeclarationError("file_too_large")
		with open(path, "rb") as stream:
			return hashlib.sha256(stream.read()).hexdigest()


def _screen_file_parts(app: str, file) -> tuple[str, ...]:
	"""Return the path inside the app's public folder. Any other address is refused."""
	if not isinstance(file, str) or not file:
		raise ScreenDeclarationError("invalid_file")
	if ":" in file or file.startswith("//") or "\\" in file:
		raise ScreenDeclarationError("external_file")
	owner = _ASSET_APP.match(file)
	if owner and owner.group(1) != app:
		raise ScreenDeclarationError("foreign_app_file")
	prefix = f"/assets/{app}/"
	if not file.startswith(prefix):
		raise ScreenDeclarationError("invalid_file")
	parts = tuple(file[len(prefix) :].split("/"))
	if not all(_SCREEN_FILE_PART.fullmatch(part) and ".." not in part for part in parts):
		raise ScreenDeclarationError("invalid_file")
	if not parts[-1].endswith(_SCREEN_FILE_SUFFIXES):
		raise ScreenDeclarationError("invalid_file")
	return parts


class ScreenCatalog:
	"""Build the screen list of one app for the session user (CC-P404)."""

	def __init__(self, files: ScreenFiles) -> None:
		self._files = files

	def read(self, app: str) -> tuple[list[dict], list[dict[str, str]]]:
		"""Return the visible screens and the refused declarations with their reasons."""
		screens: list[dict] = []
		rejected: list[dict[str, str]] = []
		roles: set[str] | None = None
		for entry_id, declaration in _declarations(app, "app_module_screens"):
			if not any(key in declaration for key in SCREEN_KEYS):
				screens.append({"id": entry_id, "title": declaration["title"]})
				continue
			try:
				screen = self._versioned(app, entry_id, declaration)
			except ScreenDeclarationError as error:
				logger.warning("Screen %r of app %r is refused: %s", entry_id, app, error.reason)
				rejected.append({"id": entry_id, "reason": error.reason})
				continue
			if screen["permission"] is not None:
				if roles is None:
					roles = set(frappe.get_roles(frappe.session.user))
				if screen["permission"] not in roles:
					continue
			screens.append(screen)
		return screens, rejected

	def _versioned(self, app: str, entry_id: str, declaration: dict) -> dict:
		route = declaration.get("route")
		if not isinstance(route, str) or not _SCREEN_ROUTE.fullmatch(route):
			raise ScreenDeclarationError("invalid_route")
		file = declaration.get("file")
		parts = _screen_file_parts(app, file)
		version = declaration.get("version")
		if not isinstance(version, str) or not _SCREEN_VERSION.fullmatch(version):
			raise ScreenDeclarationError("invalid_version")
		digest = declaration.get("sha256")
		if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
			raise ScreenDeclarationError("invalid_digest")
		permission = None
		if declaration.get("permission") is not None:
			permission = qualified_permission(app, declaration["permission"])
			if permission is None:
				raise ScreenDeclarationError("invalid_permission")
		if self._files.digest(app, parts) != digest:
			raise ScreenDeclarationError("digest_mismatch")
		return {
			"id": entry_id,
			"title": declaration["title"],
			"route": route,
			"file": file,
			"version": version,
			"sha256": digest,
			"permission": permission,
		}


class AppManifestService:
	"""Read the module manifest of the current site. The clock comes through the constructor."""

	def __init__(
		self,
		clock: Clock,
		market_gate: ModuleMarketGate | None = None,
		screen_files: ScreenFiles | None = None,
	) -> None:
		if clock is None or not callable(getattr(clock, "now", None)):
			raise MissingClockError("AppManifestService needs a clock with a now() method.")
		self._clock = clock
		self._market_gate = market_gate
		self._screens = ScreenCatalog(screen_files or AppPublicFiles())

	def _generated_at(self) -> str:
		instant = self._clock.now()
		if not isinstance(instant, datetime) or instant.utcoffset() is None:
			raise ValueError("The clock must return a time zone-aware datetime.")
		return instant.astimezone(UTC).isoformat()

	def read(self, tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
		"""Return static screen and help metadata plus role-filtered AI tool references."""
		generated_at = self._generated_at()
		installed = set(frappe.get_installed_apps(_ensure_on_bench=True))
		closed = closed_modules() & installed

		return {
			"version": 1,
			"generated_at": generated_at,
			"apps": [
				self._app_entry(app, tools_by_app)
				for app in sorted(installed - closed)
				if _workspace_visible(app)
			],
			# CC-P271: the opening data tells why each closed module is missing.
			"closed_apps": [{"name": app, "reason": self._closed_reason(app)} for app in sorted(closed)],
		}

	def _app_entry(self, app: str, tools_by_app: dict[str, list[dict[str, str]]]) -> dict:
		screens, rejected = self._screens.read(app)
		entry = {
			"name": app,
			"screens": screens,
			"help_topics": _public_entries(app, "app_module_help_topics"),
			"tools": tools_by_app.get(app, []),
		}
		if rejected:
			entry["rejected_screens"] = rejected
		return entry

	def _closed_reason(self, app: str) -> str:
		gate = self._market_gate or module_market_gate()
		return gate.refusal(app) or CLOSED_BY_SITE


# CC-53: a site owner closes a module and opens it again. The module keeps its data.
# The closed list lives in site_config.json, so each site decides on its own modules.
CLOSED_KEY = "closed_app_modules"
# The framework and the core cannot be closed. A site without them cannot run.
ALWAYS_OPEN = frozenset({"frappe", "platform_core"})
# CC-P271: the reason of a module a site owner closed while its market rule allows the tenant.
CLOSED_BY_SITE = "closed_by_site"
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


def _managed_subscription_apps() -> frozenset[str]:
	reader = getattr(subscription, "managed_subscription_apps", None)
	return frozenset() if not callable(reader) else reader()


def _workspace_visible(app: str) -> bool:
	checker = getattr(subscription, "module_workspace_visible", None)
	return True if not callable(checker) else bool(checker(app))


def _endpoints_open(app: str, action: str | None = None) -> bool:
	checker = getattr(subscription, "module_endpoints_open", None)
	return True if not callable(checker) else bool(checker(app, action))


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


# CC-180: a module may keep older forms of an action. It declares one handler per version in
# `app_module_action_versions`, for example `{"list_tags": {"1": "etiket.api.list_tags_v1"}}`.
# The request names the version. The name must match a declared key exactly. There is no fallback.
VERSIONS_HOOK = "app_module_action_versions"
_VERSION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")


def _versioned_handler(app: str, action: str, version: str) -> str | None:
	"""Return the dotted path the module declares for this version of the action, or None."""
	if not _VERSION_NAME.fullmatch(version):
		return None
	declared = frappe.get_hooks(VERSIONS_HOOK, app_name=app)
	versions = declared.get(action) if isinstance(declared, dict) else None
	path = versions.get(version) if isinstance(versions, dict) else None
	if isinstance(path, list):
		path = path[-1] if path else None
	if not isinstance(path, str) or not path.startswith(f"{app}."):
		return None
	return path


# CC-61: a module permission lives in the module's name space. The module declares a short name in
# `app_module_action_permissions`, for example `{"list_tags": "okuma"}`. The core joins it with the
# module name, so the user needs the role "etiket.okuma". A permission of another module is refused.
PERMISSION_HOOK = "app_module_action_permissions"
_PERMISSION_NAME = re.compile(r"[a-z][a-z0-9_]*")
_UNDECLARED = object()


def qualified_permission(app: str, name) -> str | None:
	"""Join the module name and a permission name. Return None for a foreign or invalid name."""
	if not isinstance(app, str) or not isinstance(name, str):
		return None
	module, dot, local = name.rpartition(".")
	if dot and module != app:
		return None
	if not _PERMISSION_NAME.fullmatch(local):
		return None
	return f"{app}.{local}"


def _declared_permission(app: str, action: str):
	"""Return the permission name the module declares for the action, or _UNDECLARED."""
	declared = frappe.get_hooks(PERMISSION_HOOK, app_name=app)
	if not isinstance(declared, dict) or action not in declared:
		return _UNDECLARED
	name = declared[action]
	if isinstance(name, list):
		name = name[-1] if name else None
	return name


def _check_module_permission(app: str, action: str) -> None:
	"""Compare the module's full permission name with the session user's roles on the server."""
	declared = _declared_permission(app, action)
	if declared is _UNDECLARED:
		return
	permission = qualified_permission(app, declared)
	if permission is None or permission not in frappe.get_roles(frappe.session.user):
		_deny()


class InstalledModule:
	"""Authorize a site-local action or a change to the current site's configuration."""

	def __init__(self, app: str) -> None:
		self.app = app

	def check_permission(self, operation: str, action: str | None = None, version: str | None = None):
		app = self.app
		if operation == "configure":
			frappe.only_for("System Manager")
		if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
			_deny()
		if operation == "configure":
			return
		if operation != "call" or app in closed_modules() or not _endpoints_open(app, action):
			_deny()
		if not isinstance(action, str):
			path = None
		elif version is None:
			path = _handler(app, action)
		else:
			path = _versioned_handler(app, action, version) if isinstance(version, str) else None
		if path is None:
			_deny()
		_check_module_permission(app, action)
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
	# CC-180: the handler version the client asks for. None runs the unversioned handler.
	version: str | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.module, str) or not isinstance(self.action, str):
			_deny()
		if self.version is not None and not isinstance(self.version, str):
			_deny()
		if not isinstance(self.params, Mapping) or not all(isinstance(key, str) for key in self.params):
			_deny()
		object.__setattr__(self, "params", MappingProxyType(dict(self.params)))


# CC-66: every module call has its own time budget. A module declares a budget per action in
# milliseconds in `app_module_action_time_budgets`, for example `{"list_tags": 50}`.
# A missing or invalid value gets the default. The budget of one call is never shared with another call.
TIME_BUDGET_HOOK = "app_module_action_time_budgets"
DEFAULT_TIME_BUDGET_MS = 2000
MAX_TIME_BUDGET_MS = 10000


class MonotonicClock:
	"""Production clock for time budgets. It never goes back when the system time changes."""

	def seconds(self) -> float:
		return time.monotonic()


class ModuleTimeBudgetExceeded(frappe.ValidationError):
	"""A module action ran longer than its budget. Its answer is not used."""

	http_status_code = 504


def time_budget_seconds(app: str, action: str, get_hooks=None) -> float:
	"""Return the time budget of one module action in seconds."""
	declared = (get_hooks or frappe.get_hooks)(TIME_BUDGET_HOOK, app_name=app)
	milliseconds = declared.get(action) if isinstance(declared, dict) else None
	if isinstance(milliseconds, list):
		milliseconds = milliseconds[-1] if milliseconds else None
	if type(milliseconds) is not int or not 0 < milliseconds <= MAX_TIME_BUDGET_MS:
		milliseconds = DEFAULT_TIME_BUDGET_MS
	return milliseconds / 1000


class LocalModuleDispatcher:
	"""Run the registered handler of a module directly. No HTTP request leaves the server.

	Each run starts its own time budget with the clock from the constructor.
	"""

	def __init__(self, clock: MonotonicClock, error_service: ErrorResponseService | None = None) -> None:
		if clock is None or not callable(getattr(clock, "seconds", None)):
			raise MissingClockError("LocalModuleDispatcher needs a clock with a seconds() method.")
		self._clock = clock
		self._error_service = error_service if error_service is not None else error_response_service()

	def check_permission(self, command: ModuleCommand):
		"""Return the module's registered handler, or refuse an unknown, closed or foreign action."""
		return InstalledModule(command.module).check_permission("call", command.action, command.version)

	def run(self, module_action, command: ModuleCommand):
		"""Call the checked handler directly with the command's values, within the action's budget."""
		subscription.consume_module_action(command.module, command.action)
		# get_newargs drops values the handler does not accept, and also ignore_permissions and flags.
		arguments = frappe.get_newargs(module_action, dict(command.params))
		# CC-178: a crash inside the handler becomes the safe unified 500 error. The time budget
		# stays outside, so a late answer still gives its own 504 error.
		guarded = partial(
			self._error_service.run, f"{command.module}.{command.action}", partial(module_action, **arguments)
		)
		return self.within_budget(command.module, command.action, guarded)

	def within_budget(self, app: str, action: str, function):
		"""Run one call with its own budget. Refuse the answer when the call ran over the budget."""
		budget = time_budget_seconds(app, action)
		started = self._clock.seconds()
		answer = function()
		if self._clock.seconds() - started > budget:
			# The late answer is dropped. The raised error makes Frappe roll back the request's writes.
			raise ModuleTimeBudgetExceeded(_("The module did not answer within its time budget."))
		return answer

	def dispatch(self, command: ModuleCommand):
		"""Check and run one command in this process. Server code of a module may call this too."""
		return self.run(self.check_permission(command), command)

	def enqueue(self, command: ModuleCommand) -> dict:
		"""Queue one checked command as a background job. The job record keeps the module id."""
		self.check_permission(command)
		frappe.enqueue(
			MODULE_JOB,
			job_name=f"{command.module}.{command.action}",
			enqueue_after_commit=True,
			module=command.module,
			action=command.action,
			params=dict(command.params),
		)
		return {"module": command.module, "action": command.action, "status": "queued"}


# CC-60: a module may be closed while its job waits in the queue. The worker reads the state again.
MODULE_JOB = "platform_core.shell.app_modules.run_module_job"


def _closed_now() -> set[str]:
	"""Read the closed list from the site file again, not from the config read at job start."""
	return _app_names(frappe.get_site_config(cached=False).get(CLOSED_KEY))


def run_module_job(module: str, action: str, params: dict | None = None):
	"""Run a queued module command. A job of a closed module is skipped and touches no record."""
	if not isinstance(module, str) or module in _closed_now() or not _endpoints_open(module, action):
		return {"module": module, "action": action, "status": "skipped"}
	return LocalModuleDispatcher(MonotonicClock()).dispatch(ModuleCommand(module, action, params or {}))


def refuse_closed_module_job(method: str | None = None, kwargs: dict | None = None, **_ignored) -> None:
	"""`before_job` hook: stop a job of a closed module before Frappe starts it.

	A module may queue its own function with frappe.enqueue. The function's dotted path starts
	with the module name. The worker calls every `before_job` hook before the job function.
	"""
	app = str(method or "").partition(".")[0]
	if app and app not in ALWAYS_OPEN and (app in _closed_now() or not _endpoints_open(app)):
		_deny()


def set_state(app: str, enabled: bool, market_gate: ModuleMarketGate | None = None) -> dict:
	"""Close or open a module on the current site. No record of the module is changed or deleted.

	CC-P271: a module opens only when its market rule allows the tenant's billing country and market.
	"""
	if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
		_deny()
	if enabled:
		(market_gate or module_market_gate()).require_allowed(app)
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
	managed = _managed_subscription_apps()
	if not closed and not managed:
		return
	request = getattr(frappe.local, "request", None)
	path = getattr(request, "path", "") or ""
	route = next((path[len(prefix):] for prefix in METHOD_PREFIXES if path.startswith(prefix)), "")
	for method in (route, frappe.form_dict.get("cmd")):
		if not isinstance(method, str) or not method:
			continue
		for target in (method, frappe.override_whitelisted_method(method)):
			app = target.partition(".")[0]
			if app in closed or (app in managed and not _endpoints_open(app)):
				_deny()


def refuse_closed_module_insert(doc, method=None) -> None:
	"""Refuse a new record of a closed module, from any entry. Existing records stay."""
	closed = closed_modules()
	managed = _managed_subscription_apps()
	if (not closed and not managed) or frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	try:
		app = frappe.get_doctype_app(doc.doctype)
	except (KeyError, frappe.DoesNotExistError):
		return
	if app in closed or (app in managed and not _endpoints_open(app)):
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

	def __init__(self, parent: str = SETUP_LEDGER_PARENT) -> None:
		self._parent = parent

	def is_done(self, app: str, step_id: str) -> bool:
		# A step that has never run has no ledger row to lock. Serialize its first
		# run on an existing site row, even if workers do not share a filesystem.
		if not frappe.db.get_value("DocType", "DefaultValue", "name", for_update=True):
			_deny()
		# A locking read sees the latest committed row, even inside an older transaction.
		filters = {"parent": self._parent, "defkey": _setup_key(app, step_id)}
		return bool(frappe.db.get_value("DefaultValue", filters, "name", for_update=True))

	def mark_done(self, app: str, step_id: str) -> None:
		# The endpoint already allowed only the System Manager. The row is a core setup record.
		frappe.get_doc(
			{
				"doctype": "DefaultValue",
				"parent": self._parent,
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
		results = _run_once(app, _setup_steps, self._ledger)
		return {"module": app, "steps": [{"id": step_id, "status": status} for step_id, status in results]}


@contextmanager
def _core_owns_transaction() -> Iterator[None]:
	"""Turn module commits and rollbacks into no-ops while module code runs.

	CC-65: module code often calls frappe.db.commit() after each row. Such a commit would keep the
	first rows of a failed run. Frappe's Database.commit and Database.rollback do nothing while
	_disable_transaction_control is above zero (frappe/database/database.py, commit and rollback).
	Frappe uses the same counter for document hooks (frappe/model/document.py).
	The core then stores the rows and the success record together or drops both.
	A DDL statement still commits on its own in MariaDB. An entry must not change the schema.
	"""
	database = frappe.db
	database._disable_transaction_control = getattr(database, "_disable_transaction_control", 0) + 1
	try:
		yield
	finally:
		database._disable_transaction_control -= 1


def _run_once(app: str, entries: Callable[[str], list[tuple[str, str]]], ledger: SetupLedger) -> list[tuple[str, str]]:
	"""Run each entry of an open module once. An entry with a success record is skipped."""
	if (
		not isinstance(app, str)
		or app in ALWAYS_OPEN
		or app not in _installed()
		or app in closed_modules()
		or not _endpoints_open(app)
	):
		_deny()
	functions = []
	for entry_id, path in entries(app):
		function = frappe.get_attr(path)
		if getattr(function, "__module__", "").partition(".")[0] != app:
			_deny()
		functions.append((entry_id, function))
	results = []
	# Two calls at the same time wait for each other. The second one sees the success record.
	with filelock(CLOSED_KEY):
		if app in _app_names(frappe.get_site_config(cached=False).get(CLOSED_KEY)):
			_deny()
		for entry_id, function in functions:
			if ledger.is_done(app, entry_id):
				results.append((entry_id, "skipped"))
				continue
			try:
				with _core_owns_transaction():
					function()
				ledger.mark_done(app, entry_id)
				ledger.commit()
			except BaseException:
				# An interrupted entry leaves no success record and none of its own writes.
				ledger.rollback()
				raise
			results.append((entry_id, "ran"))
	return results


# CC-64: a module declares its version upgrades in `app_module_upgrades`, for example
# `app_module_upgrades = {"2": "notes.upgrades.move_title"}`. The key is the version the upgrade leads to.
# The core writes one record per module and version, for example "notes:2". A recorded upgrade is skipped.
UPGRADE_HOOK = "app_module_upgrades"
UPGRADE_LEDGER_PARENT = "__app_module_upgrade"
UPGRADE_VERSION = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}")


def _upgrades(app: str) -> list[tuple[str, str]]:
	"""Return the declared upgrades in version order. A bad version or a foreign function is refused."""
	declared = frappe.get_hooks(UPGRADE_HOOK, app_name=app)
	if not isinstance(declared, dict):
		return []
	upgrades: dict[tuple[int, ...], tuple[str, str]] = {}
	for raw_version, path in declared.items():
		if isinstance(path, list):
			path = path[-1] if path else None
		version = raw_version.strip() if isinstance(raw_version, str) else None
		if (
			version is None
			or not UPGRADE_VERSION.fullmatch(version)
			or not isinstance(path, str)
			or not path.startswith(f"{app}.")
		):
			_deny()
		order = tuple(int(part) for part in version.split("."))
		# "2" and "2.0" are one version. A second entry for it is refused.
		order = order + (0,) * (4 - len(order))
		if order in upgrades:
			_deny()
		upgrades[order] = (version, path)
	return [upgrades[order] for order in sorted(upgrades)]


class UpgradeLedger(SetupLedger):
	"""Records of module upgrades, one per module and version, apart from the setup records."""

	def __init__(self) -> None:
		super().__init__(UPGRADE_LEDGER_PARENT)


class ModuleUpgrade:
	"""Run the version upgrades of one module once each. The ledger comes through the constructor."""

	def __init__(self, ledger: SetupLedger) -> None:
		if ledger is None:
			raise TypeError("ModuleUpgrade needs an upgrade ledger.")
		self._ledger = ledger

	def run(self, app: str) -> dict:
		results = _run_once(app, _upgrades, self._ledger)
		return {
			"module": app,
			"upgrades": [{"version": version, "status": status} for version, status in results],
		}


# CC-63: a site owner sees the effect of a module before removing it. The preview only reads.
class SiteModuleRecords:
	"""Read the doctypes of a module and count their records in the current site's database."""

	def doctypes(self, app: str) -> list[str]:
		"""Return the record doctypes of the module's module definitions, sorted by name."""
		# list-limit: the module definitions of one installed application, fixed by its code.
		modules = frappe.get_all("Module Def", filters={"app_name": app}, pluck="name")
		if not modules:
			return []
		# A child table row belongs to its parent record. Single and virtual doctypes keep no rows.
		# list-limit: the document types of one installed application, fixed by its code.
		return frappe.get_all(
			"DocType",
			filters={"module": ["in", modules], "istable": 0, "issingle": 0, "is_virtual": 0},
			pluck="name",
			order_by="name asc",
		)

	def count(self, doctype: str) -> int:
		return frappe.db.count(doctype)


def preview_market_closures(market_gate: ModuleMarketGate) -> dict:
	"""CC-P271: list the open modules whose market rule now refuses the tenant. Writes nothing."""
	open_apps = _installed() - ALWAYS_OPEN - closed_modules()
	return market_gate.closure_preview(open_apps)


class ModuleRemovalPreview:
	"""Count what a module keeps on the current site. The record source comes through the constructor."""

	def __init__(self, records: SiteModuleRecords) -> None:
		if records is None:
			raise TypeError("ModuleRemovalPreview needs a record source.")
		self._records = records

	def preview(self, app: str) -> dict:
		if not isinstance(app, str) or app in ALWAYS_OPEN or app not in _installed():
			_deny()
		doctypes = [
			{"doctype": doctype, "records": int(self._records.count(doctype))}
			for doctype in self._records.doctypes(app)
		]
		return {
			"module": app,
			"enabled": app not in closed_modules() and _endpoints_open(app),
			"read_only": True,
			"doctype_count": len(doctypes),
			"record_count": sum(entry["records"] for entry in doctypes),
			"doctypes": doctypes,
		}


# CC-57: each module keeps its own settings. A module declares its setting names and defaults in
# the `app_module_settings` dict of its own hooks.py. A stored value lives in site_config.json under
# a key that carries the site and the module name, for example "alfa.example:notes:color".
SETTINGS_KEY = "app_module_settings"
SETTING_NAME = re.compile("[a-z][a-z0-9_]{0,63}")
MAX_TEXT_LENGTH = 140


def _plain_value(setting_value) -> bool:
	if isinstance(setting_value, str):
		return len(setting_value) <= MAX_TEXT_LENGTH
	if isinstance(setting_value, float):
		return math.isfinite(setting_value)
	return setting_value is None or isinstance(setting_value, bool | int)


def _declared_settings(app: str) -> dict:
	"""Return the defaults that the module itself declares. Another app's declaration is never read."""
	declared = frappe.get_hooks(SETTINGS_KEY, app_name=app)
	if not isinstance(declared, dict):
		return {}
	defaults = {}
	for name, values in declared.items():
		# Frappe turns each dict value into a list. The last declaration wins, as for other hooks.
		default = values[-1] if isinstance(values, list) and values else None
		if isinstance(name, str) and SETTING_NAME.fullmatch(name) and _plain_value(default):
			defaults[name] = default
	return defaults


def setting_key(site: str, app: str, name: str) -> str:
	"""Return the stored key of one setting of one module on one site."""
	return f"{site}:{app}:{name}"


def _read_setting(site: str, app: str, name: str):
	"""Return the stored value or the module's own default. An undeclared name returns None."""
	defaults = _declared_settings(app)
	if not isinstance(name, str) or name not in defaults:
		return None
	stored = frappe.conf.get(SETTINGS_KEY)
	key = setting_key(site, app, name)
	if isinstance(stored, dict) and key in stored and _plain_value(stored[key]):
		return stored[key]
	return defaults[name]


def _calling_app(depth: int) -> str:
	"""Return the package name of the code `depth` frames above the function that asks."""
	caller = sys._getframe(depth + 1).f_globals.get("__name__", "")
	return caller.partition(".")[0] if isinstance(caller, str) else ""


def _readable(app: str) -> bool:
	return (
		bool(app)
		and app not in ALWAYS_OPEN
		and app in _installed()
		and app not in closed_modules()
		and _endpoints_open(app)
	)


class ModuleSettingsReader(tuple):
	"""Read the settings of one module on one site. It cannot write and it cannot be changed.

	The module and the site are the two items of a tuple, so no code can rebind them.
	"""

	__slots__ = ()

	def __new__(cls, app: str, site: str):
		return super().__new__(cls, (app, site))

	def __init_subclass__(cls, **kwargs) -> None:
		raise TypeError("ModuleSettingsReader cannot be subclassed.")

	@property
	def app(self) -> str:
		return tuple.__getitem__(self, 0)

	@property
	def site(self) -> str:
		return tuple.__getitem__(self, 1)

	def get(self, name: str):
		"""Return the stored value or the module's own default. An undeclared name returns None.

		Only the module's own code on the current site may read. A reader handed to another module is refused.
		"""
		app, site = self.app, self.site
		if _calling_app(1) != app or site != frappe.local.site or not _readable(app):
			_deny()
		return _read_setting(site, app, name)


class ModuleSettings:
	"""Change the settings of one module on one site. Each write checks the caller and the module again."""

	def __init__(self, app: str, site: str) -> None:
		self.app = app
		self.site = site

	def _check_write(self) -> None:
		"""Allow only the System Manager, on the current site, for an installed module."""
		InstalledModule(self.app).check_permission("configure")
		if not isinstance(self.site, str) or self.site != frappe.local.site:
			_deny()

	def set(self, name: str, setting_value) -> dict:
		"""Store one declared setting of this module. Settings of other modules stay as they are."""
		# Refuse an unauthorized caller before it can wait on the lock.
		self._check_write()
		# set_state and ModuleSetup use the same lock. All of them rewrite site_config.json,
		# so one lock keeps a module state change and a setting change from losing each other.
		with filelock(CLOSED_KEY):
			app, site = self.app, self.site
			self._check_write()
			# The module may have been closed while this call waited for the lock.
			config = frappe.get_site_config(cached=False)
			if app in _app_names(config.get(CLOSED_KEY)) or not _endpoints_open(app):
				_deny()
			if not isinstance(name, str) or name not in _declared_settings(app):
				frappe.throw(_("This module has no such setting."), frappe.ValidationError)
			if not _plain_value(setting_value):
				frappe.throw(
					_("The setting value must be short text, a number or true or false."), frappe.ValidationError
				)
			stored = config.get(SETTINGS_KEY)
			settings = dict(stored) if isinstance(stored, dict) else {}
			settings[setting_key(site, app, name)] = setting_value
			update_site_config(SETTINGS_KEY, settings, validate=False)
		return {"module": app, "key": name, "value": setting_value}


def module_settings() -> ModuleSettingsReader:
	"""Return a read-only view of the settings of the module whose code calls this function.

	The caller cannot name another module. The core reads the package name of the calling code.
	The returned object has no write method, and its module cannot be changed.
	"""
	app = _calling_app(1)
	if not _readable(app):
		_deny()
	return ModuleSettingsReader(app, frappe.local.site)


# CC-59: a module event waits in memory until the transaction commits.
EVENT_LISTENERS_HOOK = "module_event_listeners"
EVENT_NAME = re.compile("[a-z][a-z0-9_]{0,63}")


@dataclass(frozen=True, slots=True)
class ModuleEvent:
	"""One thing that happened in a module. The values cannot change after it is built."""

	module: str
	name: str
	payload: Mapping[str, object] = field(default_factory=dict)

	def __post_init__(self) -> None:
		if not isinstance(self.module, str) or not isinstance(self.name, str):
			_deny()
		if not EVENT_NAME.fullmatch(self.name):
			frappe.throw(_("The event name is not valid."), frappe.ValidationError)
		if not isinstance(self.payload, Mapping) or not all(isinstance(key, str) for key in self.payload):
			frappe.throw(_("Event payload must be an object."), frappe.ValidationError)
		object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))

	@property
	def key(self) -> str:
		"""The name listeners use, for example "etiket.tag_added"."""
		return f"{self.module}.{self.name}"


def _listener_paths(app: str, key: str) -> list[str]:
	"""Return the listeners app `app` declares for the event. Each path must be the app's own code."""
	declared = frappe.get_hooks(EVENT_LISTENERS_HOOK, app_name=app)
	paths = declared.get(key) if isinstance(declared, dict) else None
	if isinstance(paths, str):
		paths = [paths]
	if not isinstance(paths, list):
		return []
	return [path for path in paths if isinstance(path, str) and path.startswith(f"{app}.")]


class ModuleEventBus:
	"""Hold module events for the open transaction. Hand them to listeners only after a commit.

	Each event is queued on the transaction's after_commit list. A rollback empties that list,
	so the event of a rolled back record never reaches a listener.
	A rollback to a savepoint keeps the list. The outer transaction decides.
	"""

	def __init__(self, transaction) -> None:
		self.transaction = transaction

	def publish(self, event: ModuleEvent) -> ModuleEvent:
		"""Keep the event in memory until the transaction commits."""
		if not isinstance(event, ModuleEvent) or self.transaction is None:
			_deny()
		self.transaction.after_commit.add(partial(self.deliver, event))
		return event

	def listeners(self, event: ModuleEvent) -> list:
		"""Return the listeners of the event in installed, open modules, in install order."""
		closed = closed_modules()
		found = []
		for app in frappe.get_installed_apps(_ensure_on_bench=True):
			if app in closed or not _endpoints_open(app):
				continue
			for path in _listener_paths(app, event.key):
				function = frappe.get_attr(path)
				if getattr(function, "__module__", "").partition(".")[0] == app:
					found.append(function)
		return found

	def deliver(self, event: ModuleEvent) -> None:
		"""Give the committed event to each listener once. A failing listener does not stop the others."""
		try:
			subscription.record_module_event(event)
		except Exception:
			frappe.log_error(title=_("Module event quota failed: {0}", context="platform_core.shell").format(event.key))
		for listener in self.listeners(event):
			try:
				listener(event)
			except Exception:
				# The record is already committed. The error is logged and the next listener runs.
				frappe.log_error(
					title=_("Module event listener failed: {0}", context="platform_core.shell").format(event.key)
				)


def publish_module_event(name: str, payload: Mapping[str, object] | None = None) -> ModuleEvent:
	"""Publish an event of the module whose code calls this function.

	The caller cannot name another module. The core reads the package name of the calling code.
	Listeners receive the event only after the current transaction commits.
	"""
	app = _calling_app(1)
	if not _readable(app):
		_deny()
	return ModuleEventBus(frappe.db).publish(ModuleEvent(app, name, payload or {}))


# CC-62: a module registers the fields it adds to a record type. It declares them in the
# `app_module_fields` dict of its own hooks.py, for example
# `app_module_fields = {"Note": [{"fieldname": "summary", "fieldtype": "Data", "label": "Summary"}]}`.
# The core puts the module name in front of each field name, so the field becomes "etiket_summary".
# The field joins the record type definition as a "Custom Field". A built-in field never changes.
FIELDS_HOOK = "app_module_fields"
_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")
# Plain field types. A type that holds a secret, runs code or markup, opens a child table,
# points to another record or holds a file is not on the list.
FIELD_TYPES = frozenset(
	{
		"Data",
		"Small Text",
		"Text",
		"Long Text",
		"Int",
		"Float",
		"Currency",
		"Percent",
		"Check",
		"Date",
		"Datetime",
		"Time",
		"Select",
	}
)
# The keys a module may set on its field. Keys that copy values, run code or raise the
# permission level (for example `fetch_from`, `depends_on` or `permlevel`) are refused.
FIELD_KEYS = frozenset(
	{
		"fieldname",
		"fieldtype",
		"label",
		"description",
		"options",
		"insert_after",
		"reqd",
		"default",
		"read_only",
		"in_list_view",
		"in_standard_filter",
	}
)


def module_field_name(app: str, fieldname) -> str | None:
	"""Put the module name in front of a field name. Return None for an invalid name."""
	if not isinstance(app, str) or not isinstance(fieldname, str):
		return None
	prefix = f"{app}_"
	local = fieldname[len(prefix) :] if fieldname.startswith(prefix) else fieldname
	if not _FIELD_NAME.fullmatch(local):
		return None
	return prefix + local


def _invalid_field(doctype, fieldname) -> None:
	frappe.throw(
		_("The module cannot add the field {0} to {1}.").format(fieldname, doctype), frappe.ValidationError
	)


def _field_target(doctype) -> bool:
	"""A business type of an application: it exists, is not single or a child table and holds no password.

	Types of `frappe` and `platform_core` are refused, so a module never changes the core.
	"""
	if not isinstance(doctype, str) or not doctype or not frappe.db.exists("DocType", doctype):
		return False
	meta = frappe.get_meta(doctype)
	if meta.istable or meta.issingle or any(field.fieldtype == "Password" for field in meta.fields):
		return False
	return frappe.get_doctype_app(doctype) not in ALWAYS_OPEN


def _field_definition(app: str, doctype: str, declared) -> dict:
	"""Check one declared field and return it with its full name."""
	if not isinstance(declared, dict) or not set(declared) <= FIELD_KEYS:
		_invalid_field(doctype, declared)
	fieldname = module_field_name(app, declared.get("fieldname"))
	label = declared.get("label")
	if fieldname is None or not isinstance(label, str) or not label.strip():
		_invalid_field(doctype, declared.get("fieldname"))
	if declared.get("fieldtype") not in FIELD_TYPES:
		_invalid_field(doctype, fieldname)
	return {**declared, "fieldname": fieldname}


class ModuleFields:
	"""Merge the declared fields of one module into the record type definitions of this site."""

	def __init__(self, app: str) -> None:
		self.app = app

	def declared(self) -> dict[str, list[dict]]:
		"""Return the checked fields per record type. One invalid field stops the whole module."""
		app = self.app
		declared = frappe.get_hooks(FIELDS_HOOK, app_name=app)
		if not isinstance(declared, dict):
			return {}
		plan: dict[str, list[dict]] = {}
		for doctype, fields in declared.items():
			if not _field_target(doctype):
				_invalid_field(doctype, "")
			if not isinstance(fields, list):
				_invalid_field(doctype, fields)
			meta = frappe.get_meta(doctype)
			seen: set[str] = set()
			for entry in fields:
				definition = _field_definition(app, doctype, entry)
				fieldname = definition["fieldname"]
				# A built-in field keeps its definition. The bare name of a built-in field is refused too,
				# so a module cannot appear to change it.
				existing = meta.get_field(fieldname)
				own = (
					existing is not None
					and existing.get("is_custom_field")
					and existing.get("is_system_generated")
				)
				bare = fieldname[len(app) + 1 :]
				if (
					fieldname in seen
					or (existing is not None and not own)
					or meta.get_field(bare) is not None
				):
					_invalid_field(doctype, fieldname)
				seen.add(fieldname)
				plan.setdefault(doctype, []).append(definition)
		return plan

	def register(self) -> dict:
		"""Check every field first. Then write each missing field. A field already merged stays."""
		app = self.app
		if (
			not isinstance(app, str)
			or app in ALWAYS_OPEN
			or app not in _installed()
			or app in closed_modules()
			or not _endpoints_open(app)
		):
			_deny()
		plan = self.declared()
		added = []
		for doctype, fields in plan.items():
			for definition in fields:
				# The field belongs to an application, so a tenant cannot delete or change it.
				create_custom_field(doctype, definition, is_system_generated=True)
				added.append({"doctype": doctype, "field": definition["fieldname"]})
		if added:
			frappe.clear_cache()
		return {"module": app, "fields": added}
