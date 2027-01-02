# SPDX-License-Identifier: MIT
"""CC-P660: the Frappe HR profile of a company site and the HR capabilities it lists.

Frappe HR and HRMS are one Frappe app with the technical name `hrms`. It needs ERPNext. The
profile is optional: only this bridge app names `hrms` and `erpnext` in `required_apps`, so a site
without HRMS runs the core, CRM and membership without them.

The profile checks four facts before it lists a capability:

- the installed version of `hrms` and `erpnext` is inside `SUPPORTED_RANGES` (version-16),
- the app declares a GPL-3.0 licence in its own `app_license` hook,
- the capability's app is open on the site (neither in `closed_app_modules` nor closed by subscription),
- the upstream DocType exists on the site and the session user may read it.

The bridge reads only public Frappe APIs. It copies no HRMS code and reads no HRMS table.
"""

from __future__ import annotations

import inspect
import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from hrms_bridge.department_transfer import DepartmentTransfers, InvalidDateError, site_transfers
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


# HRMS capabilities are available only for installed and readable document types.
CAPABILITIES = (
	Capability("shift_assignment", "Shift Assignment", "hrms"),
	Capability("leave_allocation", "Leave Allocation", "hrms"),
	Capability("leave_application", "Leave Application", "hrms"),
	Capability("employee_onboarding", "Employee Onboarding", "hrms"),
)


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
		app_open: Callable[[str], bool] = lambda _app: True,
	) -> None:
		self._read_version = read_version
		self._read_license = read_license
		self._doctype_exists = doctype_exists
		self._can_read = can_read
		self._app_open = app_open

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

	def doctype_access(self, doctype: str, app: str) -> str:
		"""Return "open" when the session user may read the upstream DocType, otherwise the reason."""
		if not self.check()["compatible"]:
			return "incompatible"
		if self._app_open(app) is not True or not self._doctype_exists(doctype):
			return "unavailable"
		return "open" if self._can_read(doctype) is True else "permission"

	def hr_capabilities(self) -> dict:
		"""List the installed HR capabilities of open apps that the session user may read."""
		report = self.check()
		listed = []
		if report["compatible"]:
			listed = [
				{"id": capability.id, "doctype": capability.doctype, "app": capability.app}
				for capability in CAPABILITIES
				if self.doctype_access(capability.doctype, capability.app) == "open"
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


def _app_not_installed_error(frappe_module) -> type[BaseException]:
	candidate = getattr(frappe_module, "AppNotInstalledError", None)
	if isinstance(candidate, type) and issubclass(candidate, BaseException):
		return candidate
	return ImportError


def _site_version(app: str) -> str | None:
	import frappe

	try:
		version = frappe.get_attr(f"{app}.__version__")
	except (_app_not_installed_error(frappe), ImportError, AttributeError):
		return None
	return version if isinstance(version, str) else None


def _site_license(app: str) -> str | None:
	import frappe

	try:
		declared = frappe.get_hooks("app_license", app_name=app) or []
	except (_app_not_installed_error(frappe), ImportError, AttributeError):
		return None
	return declared[-1] if declared and isinstance(declared[-1], str) else None


def _site_conf(frappe_module) -> Mapping[str, object]:
	site_conf = getattr(frappe_module, "conf", None)
	if not hasattr(site_conf, "get"):
		site_conf = getattr(getattr(frappe_module, "local", None), "conf", None)
	return site_conf if hasattr(site_conf, "get") else {}


def _installed_site_apps(frappe_module) -> set[str]:
	reader = getattr(frappe_module, "get_installed_apps", None)
	if not callable(reader):
		return set()
	try:
		parameters = inspect.signature(reader).parameters.values()
	except (TypeError, ValueError):
		parameters = ()
	accepts_bench_flag = any(
		param.kind is inspect.Parameter.VAR_KEYWORD or param.name == "_ensure_on_bench"
		for param in parameters
	)
	installed = reader(_ensure_on_bench=True) if accepts_bench_flag else reader()
	return {entry for entry in (installed or ()) if isinstance(entry, str)}


def _site_app_open(app: str) -> bool:
	import frappe

	if app not in _installed_site_apps(frappe):
		return False
	site_conf = _site_conf(frappe)
	closed = site_conf.get("closed_app_modules")
	if closed is not None and (not isinstance(closed, list) or app in closed):
		return False
	managed = site_conf.get("platform_subscriptions")
	if managed is not None:
		if not isinstance(managed, Mapping):
			return False
		if app in managed:
			from platform_core import subscription

			return bool(subscription.module_endpoints_open(app))
	return True


def site_profile() -> HrmsProfile:
	"""Build the production profile from the current site."""
	import frappe

	return HrmsProfile(
		_site_version,
		_site_license,
		lambda doctype: bool(frappe.db.exists("DocType", doctype)),
		lambda doctype: bool(frappe.has_permission(doctype, "read")),
		_site_app_open,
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


def _request_fields() -> Mapping[str, object]:
	try:
		import frappe
	except ImportError:
		return {}

	local_state = getattr(frappe, "local", None)
	local_form = getattr(local_state, "form_dict", None) if local_state is not None else None
	if isinstance(local_form, Mapping):
		return local_form
	top_form = getattr(frappe, "form_dict", None)
	return top_form if isinstance(top_form, Mapping) else {}


class HrProfileModule(Module):
	"""SDK module `hrms_bridge.hr_profile` serving HR capabilities, payroll, onboarding and department history.

	`assign_shift` (CC-P669) also needs the listed `shift_assignment` capability and the "create" right.
	"""

	actions = (
		"hr_capabilities",
		"payroll_summary",
		"employee_onboarding_steps",
		"start_employee_onboarding",
		"employee_department",
		"assign_shift",
	)
	check_arguments = {
		"assign_shift": {"employee": "REC-A", "shift_type": "Day", "start_date": "2027-01-02"},
		"employee_department": {"employee": "REC-A"},
		"employee_onboarding_steps": {"onboarding": "REC-A"},
		"start_employee_onboarding": {
			"job_offer": "OFF-CHECK-1",
			"employee_onboarding_template": "TMPL-CHECK-1",
			"company": "Check Company A",
			"employee_name": "Sample Employee",
			"date_of_joining": "2027-01-15",
			"boarding_begins_on": "2027-01-10",
		},
	}

	def __init__(
		self,
		profile: HrmsProfile | None = None,
		session_user: Callable[[], str] | None = None,
		onboarding=None,
		transfers: DepartmentTransfers | None = None,
		payroll=None,
		shift_desk=None,
		permission_override: Callable[[str], bool] | None = None,
	) -> None:
		self._profile = profile
		self._session_user = session_user
		self._onboarding = onboarding
		self._transfers = transfers
		self._payroll = payroll
		self._shift_desk = shift_desk
		self._permission_override = permission_override

	@classmethod
	def for_check(cls, context) -> HrProfileModule:
		"""Build an offline check instance for `python -m platform_core.sdk.module_check hrms_bridge`."""
		from datetime import date, timedelta

		from hrms_bridge.onboarding import OnboardingRecord, OnboardingService, OnboardingStep
		from hrms_bridge.payroll import PayrollSummary
		from hrms_bridge.shift import ShiftDesk

		def own_employees(user):
			if user != context.user:
				return []
			return [row["name"] for row in context.records() if row["company"] == context.company][:1]

		step = OnboardingStep(activity_name="Prepare workstation", task="TASK-CHECK-1")

		class _CheckPort:
			def can_read(self) -> bool:
				return bool(context.has_permission("employee_onboarding_steps"))

			def can_start(self) -> bool:
				return bool(context.has_permission("start_employee_onboarding"))

			def find_onboarding(self, *, onboarding=None, job_offer=None, employee=None, company=None):
				for row in context.records():
					if row["company"] == context.company and onboarding == row["name"]:
						return OnboardingRecord(
							name=row["name"],
							company=context.company,
							job_offer="OFF-CHECK-1",
							employee_name="Sample Employee",
							date_of_joining="2027-01-15",
							boarding_begins_on="2027-01-10",
							boarding_status="Pending",
							steps=(step,),
						)
				return None

			def template_steps(self, template: str, company: str):
				return (step,)

			def create_from_template(
				self,
				*,
				job_offer,
				template,
				company,
				employee_name,
				date_of_joining,
				boarding_begins_on,
				steps,
				holiday_list=None,
				employee=None,
			):
				return OnboardingRecord(
					name="REC-A",
					company=context.company,
					job_offer=job_offer,
					employee_name=employee_name,
					date_of_joining=date_of_joining,
					boarding_begins_on=boarding_begins_on,
					boarding_status="Pending",
					employee_onboarding_template=template,
					project="PROJ-CHECK-1",
					steps=steps,
				)

			def submit_existing_draft(self, record, steps):
				return record

		check_profile = HrmsProfile(
			lambda _app: "16.62.0",
			lambda _app: EXPECTED_LICENSE,
			lambda _doctype: True,
			lambda _doctype: bool(context.has_permission("hr_capabilities")),
		)
		return cls(
			profile=check_profile,
			session_user=lambda: context.user,
			onboarding=OnboardingService(_CheckPort()),
			payroll=PayrollSummary(check_profile, lambda: context.user, own_employees, lambda employee: []),
			transfers=DepartmentTransfers(
				lambda employee: employee in own_employees(context.user),
				lambda employee: [],
				lambda employee: "Operations",
				lambda: date(2027, 1, 2),
			),
			shift_desk=ShiftDesk(
				lambda employee: next((row["company"] for row in context.records() if row["name"] == employee), None),
				lambda: [context.company],
				lambda shift: (timedelta(hours=8), timedelta(hours=16)),
				lambda values: None,
				lambda values: "SHIFT-CHECK-1",
			),
			permission_override=context.has_permission,
		)

	def _user(self) -> str:
		if self._session_user is not None:
			return self._session_user()
		import frappe

		return frappe.session.user

	def _onboarding_service(self):
		if self._onboarding is not None:
			return self._onboarding
		from hrms_bridge.onboarding_frappe import site_onboarding

		return site_onboarding()

	def permitted(self, action: str) -> bool:
		"""Verify session user and action-level HR permissions before running a module method."""
		user = self._user()
		if not (isinstance(user, str) and bool(user) and user != "Guest"):
			return False
		if self._permission_override is not None:
			return bool(self._permission_override(action))
		if action in ("hr_capabilities", "payroll_summary", "employee_department"):
			return True
		if action == "employee_onboarding_steps":
			return self._onboarding_service().can_read()
		if action == "start_employee_onboarding":
			return self._onboarding_service().can_start()
		if action == "assign_shift":
			import frappe

			listed = {entry["id"] for entry in self.hr_capabilities()["capabilities"]}
			return "shift_assignment" in listed and bool(frappe.has_permission("Shift Assignment", "create"))
		return False

	def hr_capabilities(self) -> dict:
		"""Return installed HR profile compatibility and readable HR capabilities."""
		return (self._profile or site_profile()).hr_capabilities()

	def payroll_summary(self) -> dict:
		from hrms_bridge.payroll import site_summary

		return (self._payroll or site_summary(self._profile or site_profile(), self._user)).summary()

	def employee_onboarding_steps(
		self,
		onboarding: str | None = None,
		job_offer: str | None = None,
		employee: str | None = None,
		company: str | None = None,
	) -> dict:
		"""Serve onboarding steps and task statuses from an HRMS Employee Onboarding record."""
		fields = _request_fields()
		return self._onboarding_service().steps(
			onboarding=onboarding if onboarding is not None else fields.get("onboarding"),
			job_offer=job_offer if job_offer is not None else fields.get("job_offer"),
			employee=employee if employee is not None else fields.get("employee"),
			company=company if company is not None else fields.get("company"),
		)

	def start_employee_onboarding(
		self,
		job_offer: str | None = None,
		employee_onboarding_template: str | None = None,
		company: str | None = None,
		employee_name: str | None = None,
		date_of_joining: str | None = None,
		boarding_begins_on: str | None = None,
		holiday_list: str | None = None,
		employee: str | None = None,
	) -> dict:
		"""Create onboarding tasks from an HRMS template at most once and serve its steps."""
		fields = _request_fields()
		return self._onboarding_service().start(
			job_offer=job_offer if job_offer is not None else fields.get("job_offer"),
			employee_onboarding_template=(
				employee_onboarding_template
				if employee_onboarding_template is not None
				else fields.get("employee_onboarding_template")
			),
			company=company if company is not None else fields.get("company"),
			employee_name=employee_name if employee_name is not None else fields.get("employee_name"),
			date_of_joining=date_of_joining if date_of_joining is not None else fields.get("date_of_joining"),
			boarding_begins_on=(
				boarding_begins_on if boarding_begins_on is not None else fields.get("boarding_begins_on")
			),
			holiday_list=holiday_list if holiday_list is not None else fields.get("holiday_list"),
			employee=employee if employee is not None else fields.get("employee"),
		)

	def employee_department(self, employee: str, on_date: str | None = None) -> dict:
		"""CC-P675: the employee's department on `on_date` (today by default) and its history."""
		try:
			return (self._transfers or site_transfers()).employee_department(employee, on_date)
		except InvalidDateError:
			import frappe

			frappe.throw(frappe._("The date must be an ISO date such as 2027-01-02."), frappe.ValidationError)

	def assign_shift(self, employee: str, shift_type: str, start_date: str, end_date: str | None = None) -> dict:
		from hrms_bridge.shift import site_desk

		return (self._shift_desk or site_desk()).assign(employee, shift_type, start_date, end_date)
