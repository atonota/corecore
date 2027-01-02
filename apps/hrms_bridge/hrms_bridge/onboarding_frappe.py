# SPDX-License-Identifier: MIT
"""CC-P672 (HYB-HR05): Frappe/HRMS onboarding adapter and Employee IDPass sign-in boundary guard.

Uses only public Frappe Document APIs and HRMS's whitelisted `get_onboarding_details` function
(`hrms/controllers/employee_boarding_controller.py:165`). Copies no HRMS logic, reads no private
SQL table and never creates a Frappe `User` or IDPass link from an `Employee` record.
"""

from __future__ import annotations

from collections.abc import Mapping

from hrms_bridge.onboarding import OnboardingRecord, OnboardingService, OnboardingStep
from hrms_bridge.profile import _site_app_open, _site_conf, site_profile

ONBOARDING_DOCTYPE = "Employee Onboarding"
TEMPLATE_DOCTYPE = "Employee Onboarding Template"
EMPLOYEE_DOCTYPE = "Employee"
TASK_DOCTYPE = "Task"
IDENTITY_LINK_DOCTYPE = "PLT Identity Link"
MEMBERSHIP_DOCTYPE = "PLT Organization Membership"
UPSTREAM_TEMPLATE_DETAILS = "hrms.controllers.employee_boarding_controller.get_onboarding_details"


def _configured_issuer(site_conf: Mapping[str, object]) -> str:
	explicit_issuer = site_conf.get("identity_oidc_issuer")
	if isinstance(explicit_issuer, str) and explicit_issuer.strip():
		return explicit_issuer.strip().rstrip("/")
	public_url = site_conf.get("keycloak_public_url")
	if isinstance(public_url, str) and public_url.strip():
		realm_value = site_conf.get("keycloak_realm")
		realm = realm_value.strip() if isinstance(realm_value, str) and realm_value.strip() else "platform"
		return f"{public_url.strip().rstrip('/')}/realms/{realm}"
	return ""


def _has_idpass_link(frappe_module, user_account: str, *, require_active_membership: bool) -> bool:
	if not user_account or user_account in {"Guest", "Administrator"}:
		return False
	if not frappe_module.db.exists("DocType", IDENTITY_LINK_DOCTYPE):
		return False
	site_conf = _site_conf(frappe_module)
	link_filters: dict[str, object] = {"user": user_account}
	issuer = _configured_issuer(site_conf)
	if issuer:
		link_filters["issuer"] = issuer
	if not frappe_module.db.exists(IDENTITY_LINK_DOCTYPE, link_filters):
		return False
	if require_active_membership:
		organization = site_conf.get("keycloak_organization_id")
		if (
			isinstance(organization, str)
			and organization.strip()
			and frappe_module.db.exists("DocType", MEMBERSHIP_DOCTYPE)
			and not frappe_module.db.exists(
				MEMBERSHIP_DOCTYPE,
				{"user": user_account, "organization": organization.strip(), "status": "active"},
			)
		):
			return False
	return True


def guard_employee_sign_in(doc, method: str | None = None) -> None:
	"""Refuse auto-creating a User from Employee and require an existing IDPass link for `user_id`."""
	import frappe

	if bool(int(getattr(doc, "create_user_automatically", 0) or 0)):
		frappe.throw(
			frappe._(
				"An employee record cannot create a sign-in account. Provision sign-in access through IDPass."
			),
			frappe.PermissionError,
		)
	linked_user = getattr(doc, "user_id", None)
	if not isinstance(linked_user, str) or not linked_user.strip():
		return
	linked_user = linked_user.strip()
	previous = doc.get_doc_before_save() if callable(getattr(doc, "get_doc_before_save", None)) else None
	previous_user = (
		(previous.get("user_id") if hasattr(previous, "get") else getattr(previous, "user_id", None))
		if previous is not None
		else None
	)
	user_changed = previous is None or previous_user != linked_user
	if frappe.db.exists("DocType", IDENTITY_LINK_DOCTYPE) and not _has_idpass_link(
		frappe, linked_user, require_active_membership=user_changed
	):
		frappe.throw(
			frappe._("An employee record can link only to an existing IDPass user of this organisation."),
			frappe.PermissionError,
		)


def _step_to_activity_row(step: OnboardingStep) -> dict[str, object]:
	row: dict[str, object] = {
		"activity_name": step.activity_name,
		"begin_on": step.begin_on,
		"duration": step.duration,
		"required_for_employee_creation": int(step.required_for_employee_creation),
	}
	if step.role:
		row["role"] = step.role
	if step.user:
		row["user"] = step.user
	return row


class FrappeOnboardingAdapter:
	"""Adapter binding `OnboardingPort` to HRMS `Employee Onboarding` through public Frappe APIs."""

	def _profile_ready(self) -> bool:
		import frappe

		return (
			_site_app_open("hrms") is True
			and bool(frappe.db.exists("DocType", ONBOARDING_DOCTYPE))
			and site_profile().check()["compatible"] is True
		)

	def can_read(self) -> bool:
		"""Return True when the profile is compatible and the session user may read onboarding records."""
		import frappe

		return self._profile_ready() and bool(frappe.has_permission(ONBOARDING_DOCTYPE, "read"))

	def can_start(self) -> bool:
		"""Return True when the session user may read templates and create/submit onboarding records."""
		import frappe

		if not self._profile_ready() or not frappe.db.exists("DocType", TEMPLATE_DOCTYPE):
			return False
		if not frappe.has_permission(TEMPLATE_DOCTYPE, "read"):
			return False
		return all(
			bool(frappe.has_permission(ONBOARDING_DOCTYPE, right))
			for right in ("read", "create", "write", "submit")
		)

	def _employee_identity_linked(self, employee_id: str | None, job_offer: str, company: str) -> bool:
		import frappe

		if not frappe.db.exists("DocType", EMPLOYEE_DOCTYPE):
			return False
		resolved_employee = employee_id or frappe.db.get_value(
			EMPLOYEE_DOCTYPE, {"job_offer": job_offer, "company": company}, "name"
		)
		if not isinstance(resolved_employee, str) or not resolved_employee:
			return False
		user_account = frappe.db.get_value(EMPLOYEE_DOCTYPE, resolved_employee, "user_id")
		if not isinstance(user_account, str) or not user_account.strip():
			return False
		return _has_idpass_link(frappe, user_account.strip(), require_active_membership=True)

	def _to_record(self, doc) -> OnboardingRecord:
		import frappe

		if not frappe.has_permission(ONBOARDING_DOCTYPE, "read", doc=doc):
			raise PermissionError("Reading this Employee Onboarding record is not permitted.")
		can_read_tasks = bool(frappe.db.exists("DocType", TASK_DOCTYPE)) and bool(
			frappe.has_permission(TASK_DOCTYPE, "read")
		)
		steps = []
		for row in getattr(doc, "activities", ()) or ():
			task_id = getattr(row, "task", None) or None
			task_status = "Open"
			if task_id and can_read_tasks:
				stored_status = frappe.db.get_value(TASK_DOCTYPE, task_id, "status")
				if isinstance(stored_status, str) and stored_status:
					task_status = stored_status
			steps.append(
				OnboardingStep(
					activity_name=str(getattr(row, "activity_name", "")),
					task=task_id,
					task_status=task_status,
					role=getattr(row, "role", None) or None,
					user=getattr(row, "user", None) or None,
					begin_on=int(getattr(row, "begin_on", 0) or 0),
					duration=int(getattr(row, "duration", 0) or 0),
					required_for_employee_creation=bool(
						int(getattr(row, "required_for_employee_creation", 0) or 0)
					),
				)
			)
		employee_id = getattr(doc, "employee", None) or None
		company_name = str(getattr(doc, "company", ""))
		offer_id = str(getattr(doc, "job_offer", ""))
		return OnboardingRecord(
			name=str(doc.name),
			company=company_name,
			job_offer=offer_id,
			employee_name=str(getattr(doc, "employee_name", "")),
			date_of_joining=str(getattr(doc, "date_of_joining", "")),
			boarding_begins_on=str(getattr(doc, "boarding_begins_on", "")),
			boarding_status=str(getattr(doc, "boarding_status", "Pending")),
			employee_onboarding_template=getattr(doc, "employee_onboarding_template", None) or None,
			project=getattr(doc, "project", None) or None,
			employee=employee_id,
			identity_linked=self._employee_identity_linked(employee_id, offer_id, company_name),
			steps=tuple(steps),
		)

	def find_onboarding(
		self,
		*,
		onboarding: str | None = None,
		job_offer: str | None = None,
		employee: str | None = None,
		company: str | None = None,
	) -> OnboardingRecord | None:
		"""Find one non-cancelled Employee Onboarding record visible to the session user."""
		import frappe

		if onboarding:
			if not frappe.db.exists(ONBOARDING_DOCTYPE, onboarding):
				return None
			doc = frappe.get_doc(ONBOARDING_DOCTYPE, onboarding)
			if getattr(doc, "docstatus", 0) == 2:
				return None
			if company and getattr(doc, "company", None) != company:
				raise PermissionError("Employee Onboarding belongs to another company.")
			return self._to_record(doc)

		filters: dict[str, object] = {"docstatus": ("!=", 2)}
		if job_offer:
			filters["job_offer"] = job_offer
		if employee:
			filters["employee"] = employee
		if company:
			filters["company"] = company
		matches = frappe.get_list(ONBOARDING_DOCTYPE, filters=filters, fields=["name"], limit_page_length=1)
		if not matches:
			if (
				job_offer
				and company
				and frappe.db.exists(ONBOARDING_DOCTYPE, {"job_offer": job_offer, "docstatus": ("!=", 2)})
			):
				raise PermissionError("Job Offer already belongs to another company onboarding.")
			return None
		record_name = matches[0]["name"] if isinstance(matches[0], Mapping) else matches[0].name
		return self._to_record(frappe.get_doc(ONBOARDING_DOCTYPE, record_name))

	def template_steps(self, template: str, company: str) -> tuple[OnboardingStep, ...]:
		"""Load template activities through HRMS's whitelisted `get_onboarding_details` function."""
		import frappe

		template_doc = frappe.get_doc(TEMPLATE_DOCTYPE, template)
		if not frappe.has_permission(TEMPLATE_DOCTYPE, "read", doc=template_doc):
			raise PermissionError("Reading this Employee Onboarding Template is not permitted.")
		template_company = getattr(template_doc, "company", None)
		if template_company and template_company != company:
			raise PermissionError("Employee Onboarding Template belongs to another company.")
		loader = frappe.get_attr(UPSTREAM_TEMPLATE_DETAILS)
		rows = loader(parent=template, parenttype=TEMPLATE_DOCTYPE) or []
		return tuple(
			OnboardingStep(
				activity_name=str(row.get("activity_name", "")),
				role=row.get("role") or None,
				user=row.get("user") or None,
				begin_on=int(row.get("begin_on", 0) or 0),
				duration=int(row.get("duration", 0) or 0),
				required_for_employee_creation=bool(int(row.get("required_for_employee_creation", 0) or 0)),
			)
			for row in rows
			if row.get("activity_name")
		)

	def create_from_template(
		self,
		*,
		job_offer: str,
		template: str,
		company: str,
		employee_name: str,
		date_of_joining: str,
		boarding_begins_on: str,
		steps: tuple[OnboardingStep, ...],
		holiday_list: str | None = None,
		employee: str | None = None,
	) -> OnboardingRecord:
		"""Create and submit one Employee Onboarding record so HRMS creates tasks once."""
		import frappe

		fields: dict[str, object] = {
			"doctype": ONBOARDING_DOCTYPE,
			"job_offer": job_offer,
			"employee_onboarding_template": template,
			"company": company,
			"employee_name": employee_name,
			"date_of_joining": date_of_joining,
			"boarding_begins_on": boarding_begins_on,
			"notify_users_by_email": 0,
			"activities": [_step_to_activity_row(step) for step in steps],
		}
		if holiday_list:
			fields["holiday_list"] = holiday_list
		if employee:
			fields["employee"] = employee
		doc = frappe.get_doc(fields)
		doc.insert()
		doc.submit()
		return self._to_record(frappe.get_doc(ONBOARDING_DOCTYPE, doc.name))

	def submit_existing_draft(
		self, record: OnboardingRecord, steps: tuple[OnboardingStep, ...]
	) -> OnboardingRecord:
		"""Populate missing template activities on a draft Employee Onboarding and submit once."""
		import frappe

		doc = frappe.get_doc(ONBOARDING_DOCTYPE, record.name)
		if not getattr(doc, "activities", None):
			doc.activities = [_step_to_activity_row(step) for step in steps]
			doc.save()
		doc.submit()
		return self._to_record(frappe.get_doc(ONBOARDING_DOCTYPE, doc.name))


def site_onboarding() -> OnboardingService:
	"""Build the production onboarding domain service wired to the active Frappe site adapter."""
	return OnboardingService(FrappeOnboardingAdapter())
