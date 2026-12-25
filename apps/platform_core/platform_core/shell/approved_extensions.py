# SPDX-License-Identifier: MIT
"""CC-67: install and upgrade only the extension versions on the organisation's approved list.

Each organisation has its own site. The organisation keeps its list in that site's config:

	"approved_extensions": {"label_notes": ["1.0.0", "1.1.0"]}

The check runs at two call sites:

- `before_app_install`: Frappe calls it before it adds module definitions or syncs doctypes
  (`frappe/installer.py`, `install_app`). An unlisted name or version gets no record on the site.
- `before_migrate`: Frappe calls it in `SiteMigration.pre_schema_updates`, before patches, the
  doctype sync and `Installed Applications.update_versions()` (`frappe/migrate.py`). A new code
  version that is not on the list stops the migration there, so the site keeps its recorded
  version and the module stays open.

A site without the key has no list yet and keeps installs open. A key with any other shape than
a name-to-versions object refuses every extension. The core apps are never checked.
"""

import importlib
import re
from collections.abc import Callable

import frappe
from frappe import _

APPROVED_KEY = "approved_extensions"
CORE_APPS = frozenset({"frappe", "platform_core"})
_APP_NAME = re.compile(r"[a-z][a-z0-9_]*")


class UnapprovedExtensionError(frappe.ValidationError):
	"""The extension name or version is not on the organisation's approved list."""


def read_approved_list() -> dict[str, frozenset[str]] | None:
	"""Return the site's approved names and versions. None means the site has no list."""
	configured = frappe.get_site_config(cached=False).get(APPROVED_KEY)
	if configured is None:
		return None
	if not isinstance(configured, dict):
		return {}
	approved = {}
	for app, versions in configured.items():
		if isinstance(app, str) and isinstance(versions, list):
			approved[app] = frozenset(version for version in versions if isinstance(version, str))
	return approved


def code_version(app: str) -> str | None:
	"""Return the `__version__` of the app's code on the bench, as Frappe's get_versions() reads it."""
	if not _APP_NAME.fullmatch(app):
		return None
	try:
		declared = getattr(importlib.import_module(app), "__version__", None)
	except ImportError:
		return None
	return declared if isinstance(declared, str) and declared else None


def recorded_version(app: str) -> str | None:
	"""Return the version that the site's "Installed Applications" record holds for the app."""
	return frappe.db.get_value(
		"Installed Application", {"parent": "Installed Applications", "app_name": app}, "app_version"
	)


class ApprovedExtensions:
	"""Compare extensions with one approved list. The readers come through the constructor."""

	def __init__(
		self,
		read_list: Callable[[], dict[str, frozenset[str]] | None],
		read_version: Callable[[str], str | None],
	) -> None:
		self._read_list = read_list
		self._read_version = read_version

	def check_permission(self, app: str) -> None:
		"""Only the System Manager may compare, and only an app on this bench."""
		frappe.only_for("System Manager")
		if not isinstance(app, str) or app not in frappe.get_all_apps():
			raise frappe.PermissionError

	def check(self, app: str) -> dict:
		"""Return the comparison of the app's code version with the list. It writes nothing."""
		approved_list = self._read_list()
		version = self._read_version(app)
		comparison = {
			"module": app,
			"version": version,
			"approved_versions": None,
			"approved": True,
		}
		if approved_list is None or app in CORE_APPS:
			return comparison
		versions = approved_list.get(app, frozenset())
		comparison["approved_versions"] = sorted(versions)
		comparison["approved"] = version is not None and version in versions
		if comparison["approved"]:
			return comparison
		if version is None:
			comparison["message"] = _("Module {0} does not declare its version.").format(app)
		elif not versions:
			comparison["message"] = _("Module {0} is not on the organisation's approved list.").format(app)
		else:
			comparison["message"] = _(
				"Version {1} of module {0} is not approved. Approved versions: {2}."
			).format(app, version, ", ".join(sorted(versions)))
		return comparison

	def ensure(self, app: str) -> None:
		"""Raise UnapprovedExtensionError when the app's code version is not approved."""
		comparison = self.check(app)
		if not comparison["approved"]:
			raise UnapprovedExtensionError(comparison["message"])


def approved_extensions() -> ApprovedExtensions:
	"""Build the production service with the site config and the app's own code version."""
	return ApprovedExtensions(read_approved_list, code_version)


def refuse_unapproved_install(app: str) -> None:
	"""`before_app_install` hook. Frappe calls it before the install writes anything for the app."""
	if app in CORE_APPS:
		return
	approved_extensions().ensure(app)


def keep_approved_versions() -> None:
	"""`before_migrate` hook. A changed code version must be approved before the site records it."""
	service = approved_extensions()
	for app in frappe.get_installed_apps():
		if app in CORE_APPS:
			continue
		if code_version(app) == recorded_version(app):
			continue
		service.ensure(app)
