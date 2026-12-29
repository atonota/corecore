# SPDX-License-Identifier: MIT
"""CC-P660: the Frappe HR profile of a company site and the HR capabilities it lists.

Frappe HR and HRMS are one Frappe app with the technical name `hrms`. It needs ERPNext. The
profile is optional: only this bridge app names `hrms` and `erpnext` in `required_apps`, so a site
without HRMS runs the core, CRM and membership without them.

The profile checks three facts before it lists a capability:

- the installed version of `hrms` and `erpnext` is inside `SUPPORTED_RANGES` (version-16),
- the app declares a GPL-3.0 licence in its own `app_license` hook,
- the upstream DocType exists on the site and the session user may read it.

The bridge reads only public Frappe APIs. It copies no HRMS code and reads no HRMS table.
"""

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass

from platform_core.sdk import Module
from platform_core.sdk.capabilities import parse_range

PROFILE = "hrms"
SUPPORTED_RANGES = {"hrms": ">=16.0.0,<17.0.0", "erpnext": ">=16.0.0,<17.0.0"}
# The licence both upstream apps declare in their `app_license` hook.
ACCEPTED_LICENSES = frozenset({"gnu general public license (v3)", "gpl-3.0", "gpl-3.0-only", "gpl-3.0-or-later"})
EXPECTED_LICENSE = "GPL-3.0"
# A release version such as 16.4.2. A pre-release or development build is outside every range.
_RELEASE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_COMPARE = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}


@dataclass(frozen=True, slots=True)
class Capability:
	id: str
	doctype: str
	app: str


# Shift Assignment: hrms/hr/doctype/shift_assignment/shift_assignment.json, module "HR".
CAPABILITIES = (Capability("shift_assignment", "Shift Assignment", "hrms"),)


class IncompatibleProfileError(ValueError):
	"""An app of the HR profile has an unsupported version or licence."""


class HrmsProfile:
	"""Check the HR profile of one site. Every site fact comes through the constructor."""

	def __init__(
		self,
		read_version: Callable[[str], str | None],
		read_license: Callable[[str], str | None],
		doctype_exists: Callable[[str], bool],
		can_read: Callable[[str], bool],
	) -> None:
		self._read_version = read_version
		self._read_license = read_license
		self._doctype_exists = doctype_exists
		self._can_read = can_read

	def check_app(self, app: str) -> dict:
		"""Return the installed version, supported range and licence of one profile app."""
		version = self._read_version(app)
		license_name = self._read_license(app)
		supported_range = SUPPORTED_RANGES[app]
		in_range = _in_range(version, supported_range)
		license_accepted = isinstance(license_name, str) and license_name.strip().lower() in ACCEPTED_LICENSES
		return {
			"app": app,
			"installed_version": version,
			"supported_range": supported_range,
			"in_range": in_range,
			"license": license_name,
			"expected_license": EXPECTED_LICENSE,
			"license_accepted": license_accepted,
			"compatible": in_range and license_accepted,
		}

	def check(self) -> dict:
		apps = [self.check_app(app) for app in sorted(SUPPORTED_RANGES)]
		return {"profile": PROFILE, "apps": apps, "compatible": all(entry["compatible"] for entry in apps)}

	def ensure_compatible(self) -> dict:
		"""Return the check or raise IncompatibleProfileError naming the first failing app."""
		report = self.check()
		for entry in report["apps"]:
			if not entry["compatible"]:
				raise IncompatibleProfileError(
					f"{entry['app']} {entry['installed_version'] or 'unknown'}: needs {entry['supported_range']}"
					f" and licence {EXPECTED_LICENSE}, found {entry['license'] or 'none'}."
				)
		return report

	def capabilities(self) -> dict:
		"""List the installed HR capabilities the session user may read. An incompatible profile lists none."""
		report = self.check()
		listed = []
		if report["compatible"]:
			listed = [
				{"id": capability.id, "doctype": capability.doctype, "app": capability.app}
				for capability in CAPABILITIES
				if self._doctype_exists(capability.doctype) and self._can_read(capability.doctype) is True
			]
		return {**report, "capabilities": listed}


def _in_range(version: str | None, supported_range: str) -> bool:
	if not isinstance(version, str) or not version.strip():
		return False
	matched = _RELEASE.fullmatch(version.strip())
	if not matched:
		return False
	current = tuple(int(part) for part in matched.groups())
	return all(_COMPARE[sign](current, bound) for sign, bound in parse_range(supported_range))


def _site_version(app: str) -> str | None:
	import frappe

	try:
		version = frappe.get_attr(f"{app}.__version__")
	except (ImportError, AttributeError):
		return None
	return version if isinstance(version, str) else None


def _site_license(app: str) -> str | None:
	import frappe

	declared = frappe.get_hooks("app_license", app_name=app) or []
	return declared[-1] if declared and isinstance(declared[-1], str) else None


def site_profile() -> HrmsProfile:
	"""Build the production profile from the current site."""
	import frappe

	return HrmsProfile(
		_site_version,
		_site_license,
		lambda doctype: bool(frappe.db.exists("DocType", doctype)),
		lambda doctype: bool(frappe.has_permission(doctype, "read")),
	)


def refuse_incompatible_profile() -> None:
	"""`before_install` hook. Frappe runs it before it writes the bridge's records."""
	import frappe

	try:
		site_profile().ensure_compatible()
	except IncompatibleProfileError as error:
		frappe.throw(
			frappe._("The HR profile cannot be installed on this site: {0}").format(error), frappe.ValidationError
		)


class HrProfileModule(Module):
	"""SDK module `hrms_bridge.hr_profile`. A signed-in user reads the profile and its capabilities."""

	actions = ("capabilities",)

	def __init__(self, profile: HrmsProfile | None = None, session_user: Callable[[], str] | None = None) -> None:
		self._profile = profile
		self._session_user = session_user

	def _user(self) -> str:
		if self._session_user is not None:
			return self._session_user()
		import frappe

		return frappe.session.user

	def permitted(self, action: str) -> bool:
		user = self._user()
		return isinstance(user, str) and bool(user) and user != "Guest"

	def capabilities(self) -> dict:
		return (self._profile or site_profile()).capabilities()
