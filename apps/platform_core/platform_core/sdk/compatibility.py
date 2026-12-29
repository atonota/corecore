# SPDX-License-Identifier: MIT
"""CC-P406: compare a module's supported SDK range with this SDK before the install writes.

A module declares the SDK versions it supports in its `pyproject.toml`:

	[tool.platform_core]
	sdk = ">=1.0.0,<2.0.0"

The check runs in `before_app_install`, right after the core version check (CC-55). Frappe calls
these hooks before it adds module definitions or syncs doctypes (`frappe/installer.py`,
`install_app`), so a refused module leaves no record on the site.

Transition rule: a module without the `[tool.platform_core]` table counts as asking for
`LEGACY_SDK_RANGE`. It installs while the SDK major version is 1 and is refused from SDK 2.0.0 on.
A declaration that is present but empty, not a string or not a valid range is refused.
"""

import tomllib
from collections.abc import Callable
from pathlib import Path

import frappe
from frappe import _
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from platform_core.sdk import SDK_VERSION

DECLARATION_TABLE = "platform_core"
DECLARATION_KEY = "sdk"
LEGACY_SDK_RANGE = ">=1.0.0,<2.0.0"
# The core and the SDK provider are never checked against the SDK.
SKIPPED_APPS = frozenset({"frappe", "platform_core"})


class _NotDeclared:
	"""Marker for a module whose `pyproject.toml` has no SDK declaration."""

	def __repr__(self) -> str:
		return "NOT_DECLARED"


NOT_DECLARED = _NotDeclared()


class IncompatibleSdkError(frappe.ValidationError):
	"""The module does not support the SDK version of this site."""


def declared_sdk_range(app: str) -> str | _NotDeclared | None:
	"""Return the SDK range in the app's `pyproject.toml`.

	NOT_DECLARED means the file has no declaration. None means the file or the value cannot be read.
	"""
	try:
		path = Path(frappe.get_app_source_path(app, "pyproject.toml"))
		project = tomllib.loads(path.read_text(encoding="utf-8"))
	except (ImportError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
		return None
	tool = project.get("tool")
	table = tool.get(DECLARATION_TABLE) if isinstance(tool, dict) else None
	if table is None or (isinstance(table, dict) and DECLARATION_KEY not in table):
		return NOT_DECLARED
	declared = table.get(DECLARATION_KEY) if isinstance(table, dict) else None
	return declared.strip() if isinstance(declared, str) and declared.strip() else None


class SdkCompatibility:
	"""Compare modules with one SDK version. The version and the range reader come through the constructor."""

	def __init__(self, sdk_version: str, read_range: Callable[[str], str | _NotDeclared | None]) -> None:
		self._sdk_version = sdk_version
		self._read_range = read_range

	def _supports(self, supported_range: str) -> bool:
		try:
			return SpecifierSet(supported_range).contains(Version(self._sdk_version), prereleases=True)
		except (InvalidSpecifier, InvalidVersion):
			return False

	def check(self, app: str) -> dict:
		"""Return the comparison. It writes nothing."""
		declared = self._read_range(app)
		supported_range = LEGACY_SDK_RANGE if declared is NOT_DECLARED else declared
		comparison = {
			"module": app,
			"sdk_version": self._sdk_version,
			"supported_range": supported_range,
			"declared": declared is not NOT_DECLARED,
			"compatible": bool(supported_range) and self._supports(supported_range),
		}
		if comparison["compatible"]:
			return comparison
		if supported_range:
			comparison["message"] = _(
				"Module {0} works only with SDK versions {1}. This site's SDK version is {2}."
			).format(app, supported_range, self._sdk_version)
		else:
			comparison["message"] = _("Module {0} does not declare a valid SDK range.").format(app)
		return comparison

	def ensure(self, app: str) -> None:
		"""Raise IncompatibleSdkError when the module does not support this SDK."""
		comparison = self.check(app)
		if not comparison["compatible"]:
			raise IncompatibleSdkError(comparison["message"])


def sdk_compatibility() -> SdkCompatibility:
	"""Build the production service with this SDK's version and the app's own declaration."""
	return SdkCompatibility(SDK_VERSION, declared_sdk_range)


def refuse_incompatible_sdk(app: str) -> None:
	"""`before_app_install` hook. Frappe calls it before the install writes anything for the app."""
	if app in SKIPPED_APPS:
		return
	sdk_compatibility().ensure(app)
