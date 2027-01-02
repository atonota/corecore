# SPDX-License-Identifier: MIT
"""CC-P672 (Utopia HYB-HR05): serve onboarding steps from HRMS and guard IDPass sign-in boundaries.

- CC-P672-A: an Employee Onboarding Template creates onboarding tasks once and serves steps from the
  HRMS Employee Onboarding record while preserving an existing IDPass link.
- CC-P672-B: an Employee record alone never creates a user account and never grants sign-in access.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "hrms_bridge"
for extra_path in (BRIDGE_APP, REPO / "libs" / "oidc_verify", REPO / "identity" / "atonota_login"):
	if str(extra_path) not in sys.path:
		sys.path.insert(0, str(extra_path))

GPL = "GNU General Public License (v3)"
PROFILE_MODULE = "hrms_bridge.hr_profile"
START_ACTION = "start_employee_onboarding"
STEPS_ACTION = "employee_onboarding_steps"
ISSUER = "https://id.ornek.test/realms/platform"


class FakeThrowError(Exception):
	"""Stand-in exception raised by `frappe.throw` when no explicit exception class is given."""


class FakePermissionError(PermissionError):
	"""Stand-in Frappe PermissionError."""


class FakeValidationError(FakeThrowError):
	"""Stand-in Frappe ValidationError."""


class FakeAppNotInstalledError(FakeThrowError):
	"""Stand-in Frappe AppNotInstalledError."""


SITE: dict[str, SimpleNamespace] = {}


class _FrappeProxy(types.ModuleType):
	"""Forward every attribute access to the active trial tenant stand-in."""

	def __getattr__(self, attribute: str):
		return getattr(SITE["current"], attribute)


def _stub_module(module_name: str, *, package: bool = False, **attributes) -> types.ModuleType:
	stub = types.ModuleType(module_name)
	if package:
		stub.__path__ = []
	for key, attr in attributes.items():
		setattr(stub, key, attr)
	return stub


FRAPPE_PROXY = _FrappeProxy("frappe")
FRAPPE_PROXY.__path__ = []
FRAPPE_UTILS_CACHING = _stub_module("frappe.utils.caching", redis_cache=lambda **_kw: lambda fn: fn)
FRAPPE_UTILS_PASSWORD = _stub_module(
	"frappe.utils.password", delete_all_passwords_for=lambda *_a, **_kw: None
)
FRAPPE_STUBS = {
	"frappe": FRAPPE_PROXY,
	"frappe.desk": _stub_module("frappe.desk", package=True),
	"frappe.desk.desktop": _stub_module("frappe.desk.desktop", get_workspaces=lambda: {}),
	"frappe.model": _stub_module("frappe.model", package=True),
	"frappe.model.rename_doc": _stub_module("frappe.model.rename_doc", rename_doc=lambda *_a, **_kw: None),
	"frappe.permissions": _stub_module("frappe.permissions", is_system_user=lambda *_a: True),
	"frappe.rate_limiter": _stub_module("frappe.rate_limiter", rate_limit=lambda **_kw: lambda fn: fn),
	"frappe.sessions": _stub_module(
		"frappe.sessions",
		get_csrf_token=lambda: "csrf-hr05",
		get_expiry_in_seconds=lambda: 3600,
		delete_session=lambda *_a, **_kw: None,
		get_sessions_to_clear=lambda *_a, **_kw: [],
	),
	"frappe.translate": _stub_module("frappe.translate", get_all_languages=lambda: ["en", "tr"]),
	"frappe.utils": _stub_module(
		"frappe.utils",
		package=True,
		get_url=lambda path="": f"https://hr05.ornek.test{path}",
		sbool=lambda flag: str(flag).lower() in {"1", "true"},
		cint=lambda number=0: int(number or 0),
		cstr=lambda text="": "" if text is None else str(text),
		now_datetime=lambda: None,
		get_datetime=lambda timestamp=None: timestamp,
		get_system_timezone=lambda: "UTC",
		time_diff_in_seconds=lambda *_a: 0,
		validate_email_address=lambda email, throw=False: email,
		caching=FRAPPE_UTILS_CACHING,
		password=FRAPPE_UTILS_PASSWORD,
	),
	"frappe.utils.caching": FRAPPE_UTILS_CACHING,
	"frappe.utils.password": FRAPPE_UTILS_PASSWORD,
}


def _no_network(*_args, **_kwargs):
	raise OSError("Network access is disabled in CC-P672 unit tests.")


REQUESTS_STAND_IN = SimpleNamespace(post=_no_network, RequestException=OSError)


class _TrialRecord(SimpleNamespace):
	"""In-memory Frappe Document stand-in supporting HRMS onboarding and ERPNext employee hooks."""

	def __init__(self, site: SimpleNamespace, fields: dict):
		normalized = {
			"docstatus": 0,
			"activities": [],
			"project": None,
			"employee": None,
			"boarding_status": "Pending",
			"notify_users_by_email": 0,
			**fields,
		}
		normalized["activities"] = [
			row if isinstance(row, SimpleNamespace) else SimpleNamespace(task=None, **row)
			for row in normalized["activities"]
		]
		super().__init__(**normalized)
		self._site = site
		self._saved_snapshot: dict | None = None

	def get(self, key: str, default=None):
		return getattr(self, key, default)

	def get_doc_before_save(self):
		return self._saved_snapshot

	def insert(self):
		site = self._site
		if not site.has_permission(self.doctype, "create", doc=self):
			site.throw("Not permitted", site.PermissionError)
		site.run_doc_event(self, "before_insert")
		site.run_doc_event(self, "validate")
		if self.doctype == "Employee Onboarding":
			existing = site.find_record(
				"Employee Onboarding", {"job_offer": self.job_offer, "docstatus": ("!=", 2)}
			)
			if existing is not None and existing.name != getattr(self, "name", None):
				site.throw(f"Employee Onboarding already exists for {self.job_offer}", site.ValidationError)
		if not getattr(self, "name", None):
			site.counters[self.doctype] = site.counters.get(self.doctype, 0) + 1
			prefix = {
				"Employee Onboarding": "HR-EMP-ONB",
				"Project": "PROJ",
				"Task": "TASK",
				"Employee": "HR-EMP",
			}.get(self.doctype, "REC")
			slug = site.local.site.split(".", 1)[0].upper()
			self.name = f"{prefix}-{slug}-{site.counters[self.doctype]:04d}"
		site.records.setdefault(self.doctype, {})[self.name] = self
		self._saved_snapshot = dict(self.__dict__)
		if (
			self.doctype == "Employee"
			and getattr(self, "create_user_automatically", 0)
			and not getattr(self, "user_id", None)
		):
			email = getattr(self, "company_email", None) or getattr(self, "personal_email", None)
			site.records.setdefault("User", {})[email] = SimpleNamespace(
				doctype="User", name=email, email=email, enabled=1, user_type="System User"
			)
			self.user_id = email
		return self

	def save(self):
		site = self._site
		if not site.has_permission(self.doctype, "write", doc=self):
			site.throw("Not permitted", site.PermissionError)
		site.run_doc_event(self, "validate")
		self.activities = [
			row if isinstance(row, SimpleNamespace) else SimpleNamespace(task=None, **row)
			for row in self.activities
		]
		site.records.setdefault(self.doctype, {})[self.name] = self
		self._saved_snapshot = dict(self.__dict__)
		return self

	def submit(self):
		site = self._site
		if not site.has_permission(self.doctype, "submit", doc=self):
			site.throw("Not permitted", site.PermissionError)
		site.run_doc_event(self, "validate")
		self.docstatus = 1
		if self.doctype == "Employee Onboarding":
			site.counters["Project"] = site.counters.get("Project", 0) + 1
			project_name = f"PROJ-{site.counters['Project']:04d}"
			site.records.setdefault("Project", {})[project_name] = SimpleNamespace(
				doctype="Project", name=project_name, company=self.company, status="Open"
			)
			self.project = project_name
			for activity in self.activities:
				if getattr(activity, "task", None):
					continue
				site.counters["Task"] = site.counters.get("Task", 0) + 1
				task_name = f"TASK-{site.counters['Task']:04d}"
				site.records.setdefault("Task", {})[task_name] = SimpleNamespace(
					doctype="Task",
					name=task_name,
					project=project_name,
					subject=f"{activity.activity_name} : {self.employee_name}",
					company=self.company,
					status="Open",
				)
				activity.task = task_name
		self._saved_snapshot = dict(self.__dict__)
		return self


def build_hr05_tenant(
	site_name: str,
	organization: str,
	company: str,
	*,
	user: str = "hr.lead@ornek.test",
	role: str = "HR Manager",
	versions: dict | None = None,
	licenses: dict | None = None,
	config: dict | None = None,
) -> SimpleNamespace:
	"""Build one isolated hr05 trial tenant stand-in with HRMS 16, ERPNext 16 and IDPass settings."""
	apps = ["frappe", "erpnext", "hrms", "platform_core", "hrms_bridge"]
	versions = {"hrms": "16.62.0", "erpnext": "16.6.0"} if versions is None else versions
	licenses = {"hrms": GPL, "erpnext": GPL} if licenses is None else licenses
	doctypes = {
		"Shift Assignment",
		"Employee Onboarding",
		"Employee Onboarding Template",
		"Employee",
		"Task",
		"Project",
		"User",
		"PLT Identity Link",
		"PLT Organization Membership",
	}
	role_rights = {
		"HR Manager": {
			"Shift Assignment": {"read"},
			"Employee Onboarding": {"read", "create", "write", "submit"},
			"Employee Onboarding Template": {"read"},
			"Task": {"read", "write"},
			"Employee": {"read", "create", "write"},
		},
		"HR User": {
			"Shift Assignment": {"read"},
			"Employee Onboarding": {"read", "create", "write"},
			"Employee Onboarding Template": {"read"},
			"Task": {"read"},
			"Employee": {"read", "create", "write"},
		},
		"Sales User": {},
	}
	cache_store: dict[str, object] = {}
	records: dict[str, dict[str, object]] = {}

	def matches(record, filters: dict) -> bool:
		for field_name, expected in filters.items():
			actual = getattr(record, field_name, None)
			if isinstance(expected, tuple) and len(expected) == 2 and expected[0] == "!=":
				if actual == expected[1]:
					return False
			elif actual != expected:
				return False
		return True

	def find_record(doctype: str, filters: dict | str):
		bucket = records.get(doctype, {})
		if isinstance(filters, str):
			return bucket.get(filters)
		return next((candidate for candidate in bucket.values() if matches(candidate, filters)), None)

	def has_permission(doctype: str, ptype: str = "read", doc=None, throw: bool = False, **_kw) -> bool:
		allowed = site.session.user != "Guest" and ptype in role_rights.get(site.active_role, {}).get(
			doctype, set()
		)
		target = find_record(doctype, doc) if isinstance(doc, str) else doc
		if allowed and target is not None:
			record_company = getattr(target, "company", None)
			if record_company and record_company != site.company:
				allowed = False
		if not allowed and throw:
			site.throw("Not permitted", site.PermissionError)
		return allowed

	def get_onboarding_details(parent: str, parenttype: str) -> list[dict]:
		has_permission(parenttype, "read", doc=parent, throw=True)
		template_doc = find_record(parenttype, parent)
		if template_doc is None:
			site.throw(f"{parenttype} {parent} not found", site.ValidationError)
		return [
			{
				"activity_name": row.activity_name,
				"role": getattr(row, "role", None),
				"user": getattr(row, "user", None),
				"required_for_employee_creation": getattr(row, "required_for_employee_creation", 0),
				"begin_on": getattr(row, "begin_on", 0),
				"duration": getattr(row, "duration", 0),
			}
			for row in template_doc.activities
		]

	def get_hooks(hook: str, app_name: str | None = None):
		if app_name in (None, "hrms_bridge"):
			declared = getattr(importlib.import_module("hrms_bridge.hooks"), hook, None)
			if app_name == "hrms_bridge":
				return [] if declared is None else (declared if isinstance(declared, list) else [declared])
			if isinstance(declared, dict):
				return declared
		if hook == "app_license" and app_name in licenses:
			return [licenses[app_name]]
		return {} if hook in {"app_module_action_time_budgets"} else []

	def get_attr(path: str):
		if path == "hrms.controllers.employee_boarding_controller.get_onboarding_details":
			return get_onboarding_details
		app, _dot, attribute = path.partition(".")
		if app not in apps:
			raise FakeAppNotInstalledError(app)
		if attribute == "__version__":
			if app not in versions:
				raise FakeAppNotInstalledError(app)
			return versions[app]
		module_path, _dot, name = path.rpartition(".")
		return getattr(importlib.import_module(module_path), name)

	def get_doc(first, second: str | None = None):
		if isinstance(first, dict):
			return _TrialRecord(site, first)
		found = find_record(first, second or "")
		if found is None:
			site.throw(f"{first} {second} not found", site.ValidationError)
		return found

	def get_list(
		doctype: str,
		filters: dict | None = None,
		fields: list[str] | None = None,
		limit_page_length: int = 20,
	):
		has_permission(doctype, "read", throw=True)
		rows = []
		for candidate in records.get(doctype, {}).values():
			if getattr(candidate, "company", site.company) != site.company or (
				filters and not matches(candidate, filters)
			):
				continue
			rows.append(
				{field_name: getattr(candidate, field_name, None) for field_name in (fields or ["name"])}
			)
			if len(rows) >= limit_page_length:
				break
		return rows

	def db_exists(doctype: str, filters=None):
		if doctype == "DocType":
			return filters in doctypes
		found = find_record(doctype, filters or {})
		return found.name if found is not None else None

	def db_get_value(doctype: str, filters, fieldname="name", as_dict: bool = False):
		found = find_record(doctype, filters)
		if found is None:
			return None
		if isinstance(fieldname, (list, tuple)):
			values = {key: getattr(found, key, None) for key in fieldname}
			return SimpleNamespace(**values) if as_dict else tuple(values[key] for key in fieldname)
		return (
			SimpleNamespace(**{fieldname: getattr(found, fieldname, None)})
			if as_dict
			else getattr(found, fieldname, None)
		)

	def run_doc_event(doc, event_name: str) -> None:
		declared = getattr(importlib.import_module("hrms_bridge.hooks"), "doc_events", {})
		targets = declared.get(doc.doctype, {}).get(event_name, ())
		for path in [targets] if isinstance(targets, str) else targets:
			get_attr(path)(doc, event_name)

	def throw(message: str, exc=None):
		raise (exc or FakeThrowError)(message)

	conf = {
		"sdk_enabled_apps": ["hrms_bridge"],
		"keycloak_organization_id": organization,
		"identity_keycloak_only": 1,
		"keycloak_public_url": "https://id.ornek.test",
		"keycloak_realm": "platform",
		"kimlik_deletion_hmac_key": "0" * 64,
		**(config or {}),
	}
	form_dict: dict[str, object] = {}
	site = SimpleNamespace(
		company=company,
		active_role=role,
		records=records,
		counters={},
		conf=conf,
		form_dict=form_dict,
		local=SimpleNamespace(site=site_name, conf=conf, form_dict=form_dict, request=None),
		cache=SimpleNamespace(
			get_value=lambda key, **_kw: cache_store.get(key),
			set_value=lambda key, val, **_kw: cache_store.__setitem__(key, val),
			delete_value=lambda key, **_kw: cache_store.pop(key, None),
		),
		session=SimpleNamespace(user=user, sid="sid-hr05"),
		get_installed_apps=lambda **_kw: list(apps),
		get_hooks=get_hooks,
		get_attr=get_attr,
		get_doc=get_doc,
		new_doc=lambda doctype: _TrialRecord(site, {"doctype": doctype}),
		get_list=get_list,
		db=SimpleNamespace(exists=db_exists, get_value=db_get_value),
		has_permission=has_permission,
		run_doc_event=run_doc_event,
		find_record=find_record,
		throw=throw,
		whitelist=lambda **_kw: lambda fn: fn,
		PermissionError=FakePermissionError,
		ValidationError=FakeValidationError,
		AuthenticationError=FakeThrowError,
		DoesNotExistError=FakeThrowError,
		UniqueValidationError=FakeThrowError,
		DuplicateEntryError=FakeThrowError,
		AppNotInstalledError=FakeAppNotInstalledError,
	)
	vars(site)["_"] = lambda message, **_kw: str(message)
	return site


def seed_template(site: SimpleNamespace, name: str, company: str) -> None:
	"""Seed one Employee Onboarding Template with two activities on a trial site."""
	site.records.setdefault("Employee Onboarding Template", {})[name] = SimpleNamespace(
		doctype="Employee Onboarding Template",
		name=name,
		title=name,
		company=company,
		activities=[
			SimpleNamespace(
				activity_name="Prepare workstation",
				role="HR User",
				user=None,
				begin_on=0,
				duration=1,
				required_for_employee_creation=1,
			),
			SimpleNamespace(
				activity_name="Complete safety briefing",
				role="HR Manager",
				user="hr.lead@ornek.test",
				begin_on=1,
				duration=2,
				required_for_employee_creation=0,
			),
		],
	)


def seed_idpass_member(site: SimpleNamespace, email: str, subject: str, organization: str) -> None:
	"""Seed an IDPass-verified Website User, PLT Identity Link and active membership."""
	site.records.setdefault("User", {})[email] = SimpleNamespace(
		doctype="User", name=email, email=email, enabled=1, user_type="Website User"
	)
	link_name = f"IDL-{subject}"
	site.records.setdefault("PLT Identity Link", {})[link_name] = SimpleNamespace(
		doctype="PLT Identity Link", name=link_name, issuer=ISSUER, subject=subject, user=email
	)
	membership_name = f"MEM-{organization}-{subject}"
	site.records.setdefault("PLT Organization Membership", {})[membership_name] = SimpleNamespace(
		doctype="PLT Organization Membership",
		name=membership_name,
		organization=organization,
		user=email,
		status="active",
	)


def make_employee_fields(first_name: str, full_name: str, company: str, **extra) -> dict:
	"""Build an Employee document dictionary for hr05 trial tests."""
	return {
		"doctype": "Employee",
		"first_name": first_name,
		"employee_name": full_name,
		"company": company,
		"status": "Active",
		**extra,
	}


def start_onboarding(
	site: SimpleNamespace, offer: str, template: str, company: str, full_name: str, **extra
) -> dict:
	"""Call `start_employee_onboarding` with default hr05 joining dates."""
	return call_hr_action(
		site,
		START_ACTION,
		job_offer=offer,
		employee_onboarding_template=template,
		company=company,
		employee_name=full_name,
		date_of_joining=extra.pop("date_of_joining", "2027-02-01"),
		boarding_begins_on=extra.pop("boarding_begins_on", "2027-01-25"),
		**extra,
	)


@contextmanager
def on_trial_site(site: SimpleNamespace):
	"""Bind `frappe` and active platform_core modules to one isolated trial site."""
	SITE["current"] = site
	modules = dict(FRAPPE_STUBS)
	if "platform_core.shell.api" not in sys.modules:
		modules["platform_core.shell.api"] = _stub_module(
			"platform_core.shell.api", forget_user_bootstrap=lambda _u: None
		)
	if importlib.util.find_spec("requests") is None:
		modules["requests"] = REQUESTS_STAND_IN
	with ExitStack() as stack:
		stack.enter_context(patch.dict("sys.modules", modules))
		for module_name in (
			"platform_core.subscription",
			"platform_core.identity.sign_in",
			"platform_core.identity.site_membership",
			"platform_core.identity.anonymization",
			"platform_core.identity.site_settings",
		):
			loaded_module = sys.modules.get(module_name)
			if loaded_module is not None and hasattr(loaded_module, "frappe"):
				stack.enter_context(patch.object(loaded_module, "frappe", FRAPPE_PROXY))
		yield


def call_hr_action(site: SimpleNamespace, action: str, **payload):
	"""Run one module action as `platform_core.api.app_modules.call_action` does."""
	from platform_core.sdk import Registry

	site.form_dict.clear()
	site.form_dict.update(payload)
	with on_trial_site(site):
		closed = site.conf.get("closed_app_modules") or []
		if "hrms_bridge" in closed:
			raise site.PermissionError("Module is closed")
		try:
			return Registry.current().check_permission(PROFILE_MODULE, action)()
		except PermissionError as error:
			if site.session.user == "Guest":
				raise
			raise site.PermissionError(str(error)) from error


class FakeOnboardingPort:
	"""In-memory fake provider for pure domain port testing without Frappe or HRMS."""

	def __init__(self, *, readable: bool = True, writable: bool = True) -> None:
		self.readable = readable
		self.writable = writable
		self.records: dict[str, object] = {}
		self.created_tasks: list[str] = []

	def can_read(self) -> bool:
		return self.readable

	def can_start(self) -> bool:
		return self.writable

	def find_onboarding(self, *, onboarding=None, job_offer=None, employee=None, company=None):
		for record in self.records.values():
			if (
				(onboarding and record.name != onboarding)
				or (job_offer and record.job_offer != job_offer)
				or (employee and record.employee != employee)
			):
				continue
			if company and record.company != company:
				raise PermissionError("Cross-company onboarding access refused.")
			return record
		return None

	def template_steps(self, template: str, company: str):
		from hrms_bridge.onboarding import OnboardingStep

		if template != "TMPL-ENG" or company != "Kuzey Tekstil AS":
			raise PermissionError("Template is unavailable for this company.")
		return (
			OnboardingStep(
				activity_name="Prepare workstation", role="HR User", required_for_employee_creation=True
			),
			OnboardingStep(
				activity_name="Complete safety briefing", role="HR Manager", begin_on=1, duration=2
			),
		)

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
		from hrms_bridge.onboarding import OnboardingRecord

		assigned = []
		for index, step in enumerate(steps, start=1):
			task_id = f"FAKE-TASK-{len(self.created_tasks) + index}"
			assigned.append(replace(step, task=task_id, task_status="Open"))
		self.created_tasks.extend(step.task for step in assigned if step.task)
		record = OnboardingRecord(
			name="ONB-FAKE-0001",
			company=company,
			job_offer=job_offer,
			employee_name=employee_name,
			date_of_joining=date_of_joining,
			boarding_begins_on=boarding_begins_on,
			boarding_status="Pending",
			employee_onboarding_template=template,
			project="FAKE-PROJ-0001",
			employee=employee,
			identity_linked=True,
			steps=tuple(assigned),
		)
		self.records[record.name] = record
		return record

	def submit_existing_draft(self, record, steps):
		return self.create_from_template(
			job_offer=record.job_offer,
			template=record.employee_onboarding_template or "",
			company=record.company,
			employee_name=record.employee_name,
			date_of_joining=record.date_of_joining,
			boarding_begins_on=record.boarding_begins_on,
			steps=steps,
			employee=record.employee,
		)


class TestOnboardingDomainWithFakePort(unittest.TestCase):
	"""Pure domain port tests with a fake provider and zero external system dependencies."""

	def test_domain_has_no_external_imports_and_creates_template_tasks_once(self):
		from hrms_bridge.onboarding import OnboardingService

		domain_file = BRIDGE_APP / "hrms_bridge" / "onboarding.py"
		syntax_tree = ast.parse(domain_file.read_text(encoding="utf-8"))
		imported = {
			(alias.name if isinstance(node, ast.Import) else (node.module or "")).split(".")[0]
			for node in ast.walk(syntax_tree)
			if isinstance(node, (ast.Import, ast.ImportFrom))
			for alias in (node.names if isinstance(node, ast.Import) else [None])
		}
		self.assertFalse(imported & {"frappe", "erpnext", "hrms", "platform_core"})

		fake_port = FakeOnboardingPort()
		service = OnboardingService(fake_port)
		first = service.start(
			job_offer="HR-OFF-0001",
			employee_onboarding_template="TMPL-ENG",
			company="Kuzey Tekstil AS",
			employee_name="Ayse Demir",
			date_of_joining="2027-01-15",
			boarding_begins_on="2027-01-10",
		)
		second = service.start(
			job_offer="HR-OFF-0001",
			employee_onboarding_template="TMPL-ENG",
			company="Kuzey Tekstil AS",
			employee_name="Ayse Demir",
			date_of_joining="2027-01-15",
			boarding_begins_on="2027-01-10",
		)
		self.assertTrue(first["created"])
		self.assertFalse(second["created"])
		self.assertEqual(len(fake_port.created_tasks), 2)
		self.assertEqual([step["task"] for step in first["steps"]], ["FAKE-TASK-1", "FAKE-TASK-2"])
		self.assertEqual(
			service.steps(onboarding="ONB-FAKE-0001", company="Kuzey Tekstil AS")["steps"], first["steps"]
		)

		with self.assertRaises(PermissionError):
			OnboardingService(FakeOnboardingPort(readable=False)).steps(onboarding="ONB-FAKE-0001")
		with self.assertRaises(PermissionError):
			OnboardingService(FakeOnboardingPort(writable=False)).start(
				job_offer="HR-OFF-0002",
				employee_onboarding_template="TMPL-ENG",
				company="Kuzey Tekstil AS",
				employee_name="Deniz Kaya",
				date_of_joining="2027-01-15",
				boarding_begins_on="2027-01-10",
			)


class TestHr05OnboardingStepsAndIdpassPreserved(unittest.TestCase):
	"""CC-P672-A: hr05 two-tenant trial profile, single task creation and IDPass preservation."""

	def test_cc_p672_a_template_creates_tasks_once_serves_steps_and_preserves_idpass_link(self):
		from platform_core.sdk.capabilities import provider_for

		for production_file in (
			REPO / "deploy" / "images" / "tenant.Dockerfile",
			REPO / "dev" / "compose.tenant.yaml",
		):
			self.assertNotIn("hrms_bridge", production_file.read_text(encoding="utf-8"))

		tenant_a = build_hr05_tenant("hr05-a.ornek.test", "org-hr05-a", "Kuzey Tekstil AS")
		seed_template(tenant_a, "TMPL-HR05-A", "Kuzey Tekstil AS")
		seed_idpass_member(tenant_a, "ayse@hr05-a.ornek.test", "sub-hr05-ayse", "org-hr05-a")
		with on_trial_site(tenant_a):
			employee_doc = tenant_a.get_doc(
				make_employee_fields(
					"Ayse",
					"Ayse Demir",
					"Kuzey Tekstil AS",
					job_offer="OFF-HR05-A1",
					user_id="ayse@hr05-a.ornek.test",
				)
			).insert()
			start_provider = provider_for(START_ACTION, ">=1.0.0,<2.0.0")
			steps_provider = provider_for(STEPS_ACTION, ">=1.0.0,<2.0.0")

		self.assertEqual(start_provider.module, PROFILE_MODULE)
		self.assertEqual(steps_provider.module, PROFILE_MODULE)

		capabilities_reply = call_hr_action(tenant_a, "hr_capabilities")
		self.assertTrue(capabilities_reply["compatible"])
		self.assertIn(
			{"id": "employee_onboarding", "doctype": "Employee Onboarding", "app": "hrms"},
			capabilities_reply["capabilities"],
		)

		first = start_onboarding(
			tenant_a,
			"OFF-HR05-A1",
			"TMPL-HR05-A",
			"Kuzey Tekstil AS",
			"Ayse Demir",
			employee=employee_doc.name,
		)
		second = start_onboarding(
			tenant_a,
			"OFF-HR05-A1",
			"TMPL-HR05-A",
			"Kuzey Tekstil AS",
			"Ayse Demir",
			employee=employee_doc.name,
		)
		self.assertTrue(first["created"])
		self.assertFalse(second["created"])
		self.assertEqual(first["onboarding"], second["onboarding"])
		self.assertEqual(len(tenant_a.records["Employee Onboarding"]), 1)
		self.assertEqual(len(tenant_a.records["Task"]), 2)
		self.assertTrue(first["identity_linked"])

		tenant_a.records["Task"]["TASK-0001"].status = "Completed"
		served = call_hr_action(tenant_a, STEPS_ACTION, job_offer="OFF-HR05-A1", company="Kuzey Tekstil AS")
		self.assertEqual(served["onboarding"], first["onboarding"])
		self.assertEqual(
			[step["activity_name"] for step in served["steps"]],
			["Prepare workstation", "Complete safety briefing"],
		)
		self.assertEqual([step["task_status"] for step in served["steps"]], ["Completed", "Open"])
		self.assertTrue(served["identity_linked"])

		# Existing draft Employee Onboarding without activities is populated and submitted once.
		with on_trial_site(tenant_a):
			tenant_a.get_doc(
				{
					"doctype": "Employee Onboarding",
					"job_offer": "OFF-HR05-DRAFT",
					"employee_onboarding_template": "TMPL-HR05-A",
					"company": "Kuzey Tekstil AS",
					"employee_name": "Draft Hire",
					"date_of_joining": "2027-01-25",
					"boarding_begins_on": "2027-01-20",
				}
			).insert()
		draft_submitted = start_onboarding(
			tenant_a, "OFF-HR05-DRAFT", "TMPL-HR05-A", "Kuzey Tekstil AS", "Draft Hire"
		)
		self.assertTrue(draft_submitted["created"])
		self.assertEqual(len(tenant_a.records["Task"]), 4)

		with on_trial_site(tenant_a):
			from platform_core.identity import sign_in, site_membership

			self.assertEqual(
				sign_in.resolve_user(
					ISSUER,
					{"sub": "sub-hr05-ayse", "email": "ayse@hr05-a.ornek.test", "email_verified": True},
				),
				"ayse@hr05-a.ornek.test",
			)
			self.assertTrue(site_membership.may_open_session("ayse@hr05-a.ornek.test"))
		self.assertEqual(len(tenant_a.records["PLT Identity Link"]), 1)

	def test_cc_p672_a_two_tenants_unpermitted_roles_and_incompatible_profile_isolated(self):
		tenant_a = build_hr05_tenant("hr05-a.ornek.test", "org-hr05-a", "Kuzey Tekstil AS")
		tenant_b = build_hr05_tenant("hr05-b.ornek.test", "org-hr05-b", "Guney Lojistik AS")
		seed_template(tenant_a, "TMPL-HR05-A", "Kuzey Tekstil AS")
		seed_template(tenant_b, "TMPL-HR05-B", "Guney Lojistik AS")

		created_a = start_onboarding(
			tenant_a, "OFF-HR05-A2", "TMPL-HR05-A", "Kuzey Tekstil AS", "Mert Yilmaz"
		)
		created_b = start_onboarding(
			tenant_b, "OFF-HR05-B1", "TMPL-HR05-B", "Guney Lojistik AS", "Zeynep Arslan"
		)
		self.assertEqual(created_a["company"], "Kuzey Tekstil AS")
		self.assertEqual(created_b["company"], "Guney Lojistik AS")
		with self.assertRaises(LookupError):
			call_hr_action(
				tenant_b, STEPS_ACTION, onboarding=created_a["onboarding"], company="Guney Lojistik AS"
			)
		with self.assertRaises(FakePermissionError):
			call_hr_action(
				tenant_a, STEPS_ACTION, onboarding=created_a["onboarding"], company="Guney Lojistik AS"
			)
		with self.assertRaises(FakePermissionError):
			start_onboarding(tenant_a, "OFF-HR05-CROSS", "TMPL-HR05-A", "Guney Lojistik AS", "Cross Company")

		tenant_a.active_role = "HR User"
		self.assertEqual(
			call_hr_action(tenant_a, STEPS_ACTION, onboarding=created_a["onboarding"])["onboarding"],
			created_a["onboarding"],
		)
		with self.assertRaises(FakePermissionError):
			start_onboarding(tenant_a, "OFF-HR05-A3", "TMPL-HR05-A", "Kuzey Tekstil AS", "Ece Demir")

		tenant_a.active_role = "Sales User"
		for action in (STEPS_ACTION, START_ACTION):
			with self.assertRaises(FakePermissionError):
				call_hr_action(tenant_a, action, onboarding=created_a["onboarding"])
		tenant_a.session.user = "Guest"
		for action in (STEPS_ACTION, START_ACTION):
			with self.assertRaises(PermissionError):
				call_hr_action(tenant_a, action, onboarding=created_a["onboarding"])

		for bad_site in (
			build_hr05_tenant(
				"hr05-old.ornek.test",
				"org-hr05-old",
				"Kuzey Tekstil AS",
				versions={"hrms": "15.40.0", "erpnext": "16.6.0"},
			),
			build_hr05_tenant(
				"hr05-closed.ornek.test",
				"org-hr05-closed",
				"Kuzey Tekstil AS",
				config={"closed_app_modules": ["hrms"]},
			),
		):
			with self.assertRaises(FakePermissionError):
				call_hr_action(bad_site, STEPS_ACTION, job_offer="OFF-HR05-A2")


class TestEmployeeRecordGrantsNoSignInAccess(unittest.TestCase):
	"""CC-P672-B: an Employee record alone never grants sign-in access or auto-creates a User."""

	def test_cc_p672_b_employee_record_alone_creates_no_account_and_grants_no_sign_in(self):
		tenant_a = build_hr05_tenant("hr05-a.ornek.test", "org-hr05-a", "Kuzey Tekstil AS")
		seed_template(tenant_a, "TMPL-HR05-A", "Kuzey Tekstil AS")

		with on_trial_site(tenant_a):
			employee_doc = tenant_a.get_doc(
				make_employee_fields(
					"Can",
					"Can Kaya",
					"Kuzey Tekstil AS",
					company_email="can@hr05-a.ornek.test",
					personal_email="can@hr05-a.ornek.test",
					job_offer="OFF-HR05-CAN",
				)
			).insert()

		onboarding_reply = start_onboarding(
			tenant_a,
			"OFF-HR05-CAN",
			"TMPL-HR05-A",
			"Kuzey Tekstil AS",
			"Can Kaya",
			employee=employee_doc.name,
		)
		self.assertFalse(onboarding_reply["identity_linked"])
		self.assertNotIn("can@hr05-a.ornek.test", tenant_a.records.get("User", {}))
		self.assertEqual(tenant_a.records.get("PLT Identity Link", {}), {})

		with on_trial_site(tenant_a):
			from platform_core.identity import sign_in, site_membership

			with self.assertRaises(sign_in.TenantAccountMissingError):
				sign_in.resolve_user(
					ISSUER, {"sub": "sub-hr05-can", "email": "can@hr05-a.ornek.test", "email_verified": True}
				)
			self.assertFalse(site_membership.may_open_session("can@hr05-a.ornek.test"))

			with self.assertRaises(FakePermissionError):
				tenant_a.get_doc(
					make_employee_fields(
						"Bora",
						"Bora Acar",
						"Kuzey Tekstil AS",
						company_email="bora@hr05-a.ornek.test",
						create_user_automatically=1,
					)
				).insert()
			self.assertNotIn("bora@hr05-a.ornek.test", tenant_a.records.get("User", {}))

			tenant_a.records.setdefault("User", {})["local.only@hr05-a.ornek.test"] = SimpleNamespace(
				doctype="User",
				name="local.only@hr05-a.ornek.test",
				email="local.only@hr05-a.ornek.test",
				enabled=1,
			)
			with self.assertRaises(FakePermissionError):
				tenant_a.get_doc(
					make_employee_fields(
						"Local", "Local Account", "Kuzey Tekstil AS", user_id="local.only@hr05-a.ornek.test"
					)
				).insert()
			self.assertFalse(site_membership.may_open_session("local.only@hr05-a.ornek.test"))

			seed_idpass_member(tenant_a, "foreign@hr05-b.ornek.test", "sub-foreign-b", "org-hr05-b")
			with self.assertRaises(FakePermissionError):
				tenant_a.get_doc(
					make_employee_fields(
						"Foreign", "Foreign Member", "Kuzey Tekstil AS", user_id="foreign@hr05-b.ornek.test"
					)
				).insert()


class TestHrProfileCheck(unittest.TestCase):
	def test_all_profile_actions_use_the_offline_context(self):
		from hrms_bridge.profile import HrProfileModule
		from platform_core.sdk.module_check import CheckContext

		for action in HrProfileModule.actions:
			with self.subTest(action=action):
				args = HrProfileModule.check_arguments.get(action, {})
				with self.assertRaises(PermissionError):
					HrProfileModule.for_check(CheckContext(False)).call(action, **args)
				action_response = HrProfileModule.for_check(CheckContext(True)).call(action, **args)
				self.assertIsInstance(action_response, dict)


if __name__ == "__main__":
	unittest.main()
