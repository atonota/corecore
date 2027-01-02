# SPDX-License-Identifier: MIT
"""SU-03: the Corecore Suite connector reports whether Frappe Suite can serve corecore modules.

Frappe Suite is the upstream app `suite` (github.com/frappe/suite, v0.1.0, AGPL-3.0). The connector
imports no Suite code and copies none. It reads only the installed app list and `suite.__version__`
through public Frappe APIs. The core never needs this app: a feature asks
`platform_core.sdk.capabilities.provider_for(STATUS_ACTION, CONNECTOR_RANGE)`, and on a site without
the connector the choice is closed with the reason `no_provider`.
"""

import operator
import re
from collections.abc import Callable

from platform_core.sdk import Module
from platform_core.sdk.capabilities import parse_range

SUITE_APP = "suite"
SUPPORTED_RANGE = ">=0.1.0,<0.2.0"
STATUS_ACTION = "suite_status"
CONNECTOR_RANGE = ">=0.1.0,<1.0.0"
MANAGER_ROLE = "System Manager"
SUITE_NOT_INSTALLED = "suite_not_installed"
SUITE_VERSION_UNSUPPORTED = "suite_version_unsupported"
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_COMPARE = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}


def supported(version: object) -> bool:
	"""Return True for a release version inside SUPPORTED_RANGE. A development build is outside."""
	matched = _RELEASE.fullmatch(version.strip()) if isinstance(version, str) else None
	if not matched:
		return False
	current = tuple(int(part) for part in matched.groups())
	return all(_COMPARE[sign](current, bound) for sign, bound in parse_range(SUPPORTED_RANGE))


class SuiteConnector:
	"""Check Frappe Suite on one site. Every site fact comes through the constructor."""

	def __init__(self, installed_apps: Callable[[], set[str]], read_version: Callable[[str], str | None]) -> None:
		self._installed_apps = installed_apps
		self._read_version = read_version

	def status(self) -> dict:
		installed = SUITE_APP in self._installed_apps()
		version = self._read_version(SUITE_APP) if installed else None
		reason = None
		if not installed:
			reason = SUITE_NOT_INSTALLED
		elif not supported(version):
			reason = SUITE_VERSION_UNSUPPORTED
		return {
			"app": SUITE_APP,
			"available": reason is None,
			"reason": reason,
			"installed_version": version,
			"supported_range": SUPPORTED_RANGE,
		}


def _site_version(app: str) -> str | None:
	import frappe

	try:
		version = frappe.get_attr(f"{app}.__version__")
	except (ImportError, AttributeError, getattr(frappe, "AppNotInstalledError", ImportError)):
		return None
	return version if isinstance(version, str) else None


def site_connector() -> SuiteConnector:
	"""Build the production connector from the current site."""
	import frappe

	return SuiteConnector(lambda: set(frappe.get_installed_apps() or ()), _site_version)


class SuiteConnectorModule(Module):
	"""SDK module `corecore_suite.suite_connector`. Only a signed-in System Manager reads the status."""

	actions = (STATUS_ACTION,)

	def __init__(self, connector: SuiteConnector | None = None) -> None:
		self._connector = connector

	def permitted(self, action: str) -> bool:
		import frappe

		user = frappe.session.user
		return isinstance(user, str) and bool(user) and user != "Guest" and MANAGER_ROLE in frappe.get_roles(user)

	def suite_status(self) -> dict:
		return (self._connector or site_connector()).status()
