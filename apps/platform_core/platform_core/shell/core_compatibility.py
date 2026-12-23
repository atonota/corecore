# SPDX-License-Identifier: MIT
"""CC-55: compare a module's supported core range with the site's core before the install writes.

A module declares the core versions it supports in its `pyproject.toml`:

	[tool.bench.frappe-dependencies]
	frappe = ">=16.0.0,<17.0.0"

Frappe calls every `before_app_install` hook before it adds module definitions or syncs doctypes
(`frappe/installer.py`, `install_app`). The check refuses an incompatible module there, so the
site gets no record of it. A module without a readable range is refused too.
"""

import tomllib
from collections.abc import Callable
from pathlib import Path

import frappe
from frappe import _
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

CORE_APP = "frappe"


class IncompatibleModuleError(frappe.ValidationError):
	"""The module does not support the core version of this site."""


def _table(data, key: str) -> dict:
	value = data.get(key) if isinstance(data, dict) else None
	return value if isinstance(value, dict) else {}


def declared_core_range(app: str) -> str | None:
	"""Return the core range in the app's `pyproject.toml`, or None when it cannot be read."""
	try:
		path = Path(frappe.get_app_source_path(app, "pyproject.toml"))
		data = tomllib.loads(path.read_text(encoding="utf-8"))
	except (ImportError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
		return None
	declared = _table(_table(_table(data, "tool"), "bench"), "frappe-dependencies").get(CORE_APP)
	return declared.strip() if isinstance(declared, str) and declared.strip() else None


class CoreCompatibility:
	"""Compare modules with one core version. The version and the range reader come through the constructor."""

	def __init__(self, core_version: str, read_range: Callable[[str], str | None]) -> None:
		self._core_version = core_version
		self._read_range = read_range

	def _supports(self, supported_range: str) -> bool:
		try:
			return SpecifierSet(supported_range).contains(Version(self._core_version), prereleases=True)
		except (InvalidSpecifier, InvalidVersion):
			return False

	def check(self, app: str) -> dict:
		"""Return the comparison. It writes nothing."""
		supported_range = self._read_range(app)
		result = {
			"module": app,
			"core_version": self._core_version,
			"supported_range": supported_range,
			"compatible": bool(supported_range) and self._supports(supported_range),
		}
		if result["compatible"]:
			return result
		if supported_range:
			result["message"] = _(
				"Module {0} works only with core versions {1}. This site's core version is {2}."
			).format(app, supported_range, self._core_version)
		else:
			result["message"] = _("Module {0} does not declare which core versions it supports.").format(app)
		return result

	def ensure(self, app: str) -> None:
		"""Raise IncompatibleModuleError when the module does not support this core."""
		result = self.check(app)
		if not result["compatible"]:
			raise IncompatibleModuleError(result["message"])


def core_compatibility() -> CoreCompatibility:
	"""Build the production service with the running core version and the app's own declaration."""
	return CoreCompatibility(frappe.__version__, declared_core_range)


def refuse_incompatible_install(app: str) -> None:
	"""`before_app_install` hook. Frappe calls it before the install writes anything for the app."""
	if app == CORE_APP:
		return
	core_compatibility().ensure(app)
