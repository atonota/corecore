# SPDX-License-Identifier: MIT
"""CC-P414: one command checks a module before its developer opens a pull request.

	python -m platform_core.sdk.module_check <app>

The command reads the app's `sdk_modules` hook, `pyproject.toml` and `translations/tr.csv`. It
checks the manifest, the version, permissions, company separation, closing and translations.
Actions run against a test context with two companies. The network is closed during the run.
Real provider adapters are never called, so the report shows them as `not_run`.

A module class takes the test context in a `for_check(context)` class method. Optional
`check_arguments` maps an action to the keyword arguments of its check call.
"""

from __future__ import annotations

import csv
import importlib
import socket
import sys
import tomllib
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from platform_core.sdk import SDK_VERSION, Extension, Module, Registry, _open_sdk_apps

CHECKS = ("manifest", "version", "permission", "company", "closing", "translation")
COMPANY = "Check Company A"
OTHER_COMPANY = "Check Company B"


class CheckContext:
	"""Services the suite hands to a module: user, company, permission answers and records."""

	def __init__(self, allowed: bool) -> None:
		self.user = "check.user@example.test"
		self.company = COMPANY
		self.allowed = allowed
		self.asked: list[str] = []

	def has_permission(self, action: str) -> bool:
		self.asked.append(action)
		return self.allowed

	def records(self) -> list[dict]:
		return [{"name": "REC-A", "company": COMPANY}, {"name": "REC-B", "company": OTHER_COMPANY}]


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
			try:
				returned = module_class.for_check(CheckContext(allowed=True)).call(action, **kwargs)
			except Exception as error:
				self._failed(action, error)
				continue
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
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
