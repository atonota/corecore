# SPDX-License-Identifier: MIT
"""CC-P414: one command checks a module before its developer opens a pull request.

	python -m platform_core.sdk.module_check <app>

The command reads the app's `sdk_modules` hook, `pyproject.toml` and `translations/tr.csv`. It
checks the manifest, the version, permissions, company separation, closing and translations.
Actions run against a test context with two companies. The network is closed during the run.
Real provider adapters are never called, so the report shows them as `not_run`.

A module class takes the test context in a `for_check(context)` class method. Optional
`check_arguments` maps an action to the keyword arguments of its check call.
CC-P415: the report states six enterprise requirements (`REQUIREMENTS`) with evidence or the missing part.
"""

from __future__ import annotations

import csv
import importlib
import socket
import sys
import tomllib
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from platform_core.sdk import SDK_VERSION, Extension, Module, Registry, _open_sdk_apps

CHECKS = ("manifest", "version", "permission", "company", "closing", "translation")
COMPANY = "Check Company A"
OTHER_COMPANY = "Check Company B"
CHECK_DAY = date(2026, 12, 27)
REQUIREMENTS = ("company isolation", "server permission and audit", "API and webhook", "translation",
	"export and retention", "data kept after closing")


class CheckContext:
	"""Services the suite hands to a module: user, company, permission answers and records."""

	def __init__(self, allowed: bool) -> None:
		self.user = "check.user@example.test"
		self.company = COMPANY
		self.allowed = allowed
		self.asked: list[str] = []
		self.audited: list[str] = []
		self.deleted: list[str] = []

	def has_permission(self, action: str) -> bool:
		self.asked.append(action)
		return self.allowed

	def audit(self, action: str) -> None:
		self.audited.append(action)

	def delete(self, name: str) -> None:
		self.deleted.append(name)

	def records(self) -> list[dict]:
		return [{"name": "REC-A", "company": COMPANY, "created": date(2026, 12, 1)},
			{"name": "REC-A-OLD", "company": COMPANY, "created": date(2020, 1, 1)},
			{"name": "REC-B", "company": OTHER_COMPANY, "created": date(2020, 1, 1)}]


class NetworkClosedError(OSError):
	"""A module tried to reach the network during the check."""


@contextmanager
def _network_closed():
	def refuse(*args, **kwargs):
		raise NetworkClosedError("network is closed during the module check")

	with patch.object(socket.socket, "connect", refuse), patch.object(socket, "create_connection", refuse), \
		patch.object(socket, "getaddrinfo", refuse):
		yield


class ModuleCheck:
	"""Run every check for one app and collect one problem list per check."""

	def __init__(self, app: str) -> None:
		self.app = app
		self.problems: dict[str, list[str]] = {name: [] for name in CHECKS}
		self.entries: list[Extension] = []
		self.classes: dict[str, type] = {}
		self.audited: dict[str, set[str]] = {}
		self.translated = 0

	def run(self) -> dict[str, list[str]]:
		package = importlib.import_module(self.app)
		self._manifest()
		self._version(Path(package.__file__).resolve().parents[1] / "pyproject.toml")
		with _network_closed():
			for entry in self.entries:
				if entry.name in self.classes:
					self._actions(entry, self.classes[entry.name])
		self._closing()
		self._translation(Path(package.__file__).resolve().parent / "translations" / "tr.csv")
		return self.problems

	def requirements(self) -> list[tuple[str, str]]:
		"""Return (status, evidence or missing part) for each of the six enterprise requirements."""
		checked = [(entry, self.classes[entry.name]) for entry in self.entries if entry.name in self.classes]
		if not checked:
			return [("missing", "Fix the manifest so that the module can run.")] * len(REQUIREMENTS)
		found: list[list[str]] = [[] for name in REQUIREMENTS]
		missing: list[list[str]] = [[] for name in REQUIREMENTS]
		for entry, module_class in checked:
			found[0].append(f"{entry.name}: {', '.join(entry.actions)} return only {COMPANY} records")
			self._audit(entry, module_class, found[1], missing[1])
			self._api(entry, module_class, found[2], missing[2])
			exported = self._export(entry, module_class, found[4], missing[4])
			if exported is None:
				missing[5].append(f"Add export_data() to {module_class.__name__} to show that closing keeps data.")
			elif self._export(entry, module_class, [], []) == exported:
				found[5].append(f"{entry.name}: closing refuses every action; "
					f"export_data returns the same {len(exported)} records afterwards")
			else:
				missing[5].append(f"Keep the records of {module_class.__name__} when the module closes.")
		for index, name in enumerate(("company", "permission", None, "translation", None, "closing")):
			if name and self.problems[name]:
				missing[index].extend(self.problems[name])
		found[3] = [f"{self.translated} Turkish rows in {self.app}/translations/tr.csv"]
		return [("missing", " ".join(missing[index])) if missing[index] else ("pass", "; ".join(found[index]))
			for index in range(len(REQUIREMENTS))]

	def _audit(self, entry: Extension, module_class: type, found: list[str], missing: list[str]) -> None:
		audited = tuple(getattr(module_class, "audited_actions", ()) or ())
		if not audited or set(audited) - set(entry.actions):
			missing.append(f"List the important actions of {module_class.__name__} in audited_actions.")
		elif silent := [action for action in audited if action not in self.audited.get(entry.name, set())]:
			missing.append(f"Call context.audit(action) in {', '.join(silent)}.")
		else:
			found.append(f"{entry.name}: {', '.join(entry.actions)} refuse without permission; "
				f"{', '.join(audited)} writes an audit event")

	def _api(self, entry: Extension, module_class: type, found: list[str], missing: list[str]) -> None:
		methods = getattr(module_class, "api_methods", {}) or {}
		events = tuple(getattr(module_class, "webhook_events", ()) or ())
		paths = [methods.get(action, "") for action in entry.actions]
		if unreachable := [action for action, path in zip(entry.actions, paths) if not _callable(path)]:
			missing.append(f"Map {', '.join(unreachable)} to an API function in api_methods.")
		if not events or not all(isinstance(event, str) and "." in event for event in events):
			missing.append(f"Name the webhook events of {module_class.__name__} in webhook_events.")
		if not unreachable and events:
			found.append(f"{entry.name}: API {', '.join(paths)}; webhook {', '.join(events)}")

	def _export(self, entry: Extension, module_class: type, found: list[str], missing: list[str]) -> list | None:
		name = module_class.__name__
		if not callable(getattr(module_class, "export_data", None)):
			missing.append(f"Add export_data() to {name}.")
			return None
		context = CheckContext(allowed=True)
		with _network_closed():
			try:
				rows = list(module_class.for_check(context).export_data())
			except Exception as error:
				missing.append(f"export_data() of {name} fails with {type(error).__name__}.")
				return None
		if any(not isinstance(row, dict) or row.get("company") != COMPANY for row in rows):
			missing.append(f"Export only the {COMPANY} records from {name}.")
			return None
		days = getattr(module_class, "retention_days", None)
		if type(days) is not int or days <= 0 or not callable(getattr(module_class, "delete_expired", None)):
			missing.append(f"Set retention_days and add delete_expired(cutoff) to {name}.")
			return rows
		with _network_closed():
			try:
				module_class.for_check(context).delete_expired(CHECK_DAY - timedelta(days=days))
			except Exception as error:
				missing.append(f"delete_expired() of {name} fails with {type(error).__name__}.")
				return rows
		if context.deleted != ["REC-A-OLD"]:
			missing.append(f"Make delete_expired() of {name} delete only expired {COMPANY} records.")
		else:
			found.append(f"{entry.name}: export_data returns {len(rows)} {COMPANY} records; "
				f"delete_expired removes REC-A-OLD after {days} days")
		return rows

	def _manifest(self) -> None:
		problems = self.problems["manifest"]
		hooks = importlib.import_module(f"{self.app}.hooks")
		declared = getattr(hooks, "sdk_modules", None)
		if not isinstance(declared, list) or not declared:
			problems.append("Add the module to the sdk_modules list in hooks.py.")
			return
		registry = Registry({self.app}, {self.app})
		for module_hook in declared:
			if not isinstance(module_hook, dict) or not isinstance(module_hook.get("actions"), (list, tuple)):
				problems.append("Give each sdk_modules entry a name, a version and an actions list.")
				continue
			entry = Extension(self.app, module_hook.get("name", ""), tuple(module_hook["actions"]),
				module_hook.get("version", ""), module_hook.get("module_class", ""))
			try:
				registry.register(entry)
			except (ValueError, PermissionError):
				problems.append(f"Fix the sdk_modules entry '{entry.name}': use a lower-case name, "
					"unique actions and a version like 1.0.0.")
				continue
			self.entries.append(entry)
			module_class = self._load(entry.module_class)
			if module_class is None:
				problems.append(f"Set module_class of '{entry.name}' to a Module subclass in this app.")
			elif missing := set(entry.actions) - module_class.interface():
				problems.append(f"Add the methods {', '.join(sorted(missing))} to the actions of {module_class.__name__}.")
			elif not callable(getattr(module_class, "for_check", None)):
				problems.append(f"Add a for_check(context) class method to {module_class.__name__}.")
			else:
				self.classes[entry.name] = module_class

	@staticmethod
	def _load(path: str) -> type | None:
		module_path, _separator, name = path.rpartition(".")
		try:
			module_class = getattr(importlib.import_module(module_path), name)
		except (ImportError, AttributeError, ValueError):
			return None
		return module_class if isinstance(module_class, type) and issubclass(module_class, Module) else None

	def _version(self, pyproject: Path) -> None:
		try:
			table = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("platform_core", {})
			supported = SpecifierSet(table.get("sdk", "")) if isinstance(table.get("sdk"), str) else None
		except (OSError, tomllib.TOMLDecodeError, InvalidSpecifier, AttributeError):
			supported = None
		if supported is None or not str(supported):
			self.problems["version"].append("Declare the SDK range in [tool.platform_core] sdk of pyproject.toml.")
		elif not supported.contains(Version(SDK_VERSION), prereleases=True):
			self.problems["version"].append(f"Widen the SDK range '{supported}' so that it includes SDK {SDK_VERSION}.")

	def _actions(self, entry: Extension, module_class: type) -> None:
		arguments = getattr(module_class, "check_arguments", {}) or {}
		for action in entry.actions:
			kwargs = dict(arguments.get(action, {}))
			denied = CheckContext(allowed=False)
			try:
				module_class.for_check(denied).call(action, **kwargs)
			except PermissionError:
				pass
			except Exception as error:
				self._failed(action, error)
				continue
			else:
				self.problems["permission"].append(
					f"Action '{action}' runs without permission. Return context.has_permission(action) from permitted().")
				continue
			allowed = CheckContext(allowed=True)
			try:
				returned = module_class.for_check(allowed).call(action, **kwargs)
			except Exception as error:
				self._failed(action, error)
				continue
			self.audited.setdefault(entry.name, set()).update(allowed.audited)
			rows = returned if isinstance(returned, (list, tuple)) else [returned]
			if any(isinstance(row, dict) and row.get("company", COMPANY) != COMPANY for row in rows):
				self.problems["company"].append(
					f"Action '{action}' returns a record of another company. Filter records by context.company.")

	def _failed(self, action: str, error: Exception) -> None:
		if isinstance(error, NetworkClosedError):
			message = f"Action '{action}' reaches the network. Use a provider from platform_core.sdk.fake_providers."
		else:
			message = f"Action '{action}' fails with {type(error).__name__}. Make it run with the test context."
		self.problems["permission"].append(message)

	def _closing(self) -> None:
		closed = {"sdk_enabled_apps": [self.app], "closed_app_modules": [self.app]}
		registry = Registry({self.app}, _open_sdk_apps(closed, {self.app}), self._load)
		for entry in self.entries:
			try:
				registry.register(entry)
				registry.check_permission(f"{entry.app}.{entry.name}", entry.actions[0])
			except PermissionError:
				continue
			self.problems["closing"].append(f"Module '{entry.name}' stays open after closing. Register it only in sdk_modules.")

	def _translation(self, path: Path) -> None:
		try:
			with path.open(encoding="utf-8", newline="") as handle:
				rows = [row for row in csv.reader(handle) if row]
		except OSError:
			rows = []
		if not rows:
			self.problems["translation"].append(f"Add Turkish translations to {self.app}/translations/tr.csv.")
		elif blank := [row[0] for row in rows if len(row) < 2 or not row[1].strip()]:
			self.problems["translation"].append(f"Translate '{blank[0]}' in {self.app}/translations/tr.csv.")
		self.translated = len(rows)


def _callable(path: object) -> bool:
	module_path, _separator, name = path.rpartition(".") if isinstance(path, str) else ("", "", "")
	try:
		return callable(getattr(importlib.import_module(module_path), name))
	except (ImportError, AttributeError, ValueError):
		return False


def main(argv: list[str] | None = None) -> int:
	args = sys.argv[1:] if argv is None else argv
	if len(args) != 1:
		print("Usage: python -m platform_core.sdk.module_check <app>", file=sys.stderr)
		return 2
	check = ModuleCheck(args[0])
	problems = check.run()
	print(f"Module check: {check.app}")
	scope = ", ".join(f"{entry.name} {entry.version} ({', '.join(entry.actions)})" for entry in check.entries)
	print(f"scope: {scope or 'none'}")
	print(f"sdk: {SDK_VERSION}")
	for name in CHECKS:
		print(f"{name}: {'fail' if problems[name] else 'pass'}")
		for message in problems[name]:
			print(f"  - {message}")
	failed = any(problems.values())
	print(f"fake adapters: {'fail' if failed else 'pass'}")
	print("real adapters: not_run")
	requirements = check.requirements()
	for number, (name, (status, detail)) in enumerate(zip(REQUIREMENTS, requirements), start=1):
		print(f"requirement {number} {name}: {status} - {detail}")
	return 1 if failed or any(status != "pass" for status, _detail in requirements) else 0


if __name__ == "__main__":
	sys.exit(main())
