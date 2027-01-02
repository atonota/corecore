# SPDX-License-Identifier: MIT
"""CC-P672 (HYB-HR05): pure domain model and port for HRMS employee onboarding steps.

External Frappe, ERPNext and HRMS classes stay in `onboarding_frappe`. This module uses only the
Python standard library and never calls a language model, database or network service.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OnboardingStep:
	"""One onboarding checklist activity and its linked task state."""

	activity_name: str
	task: str | None = None
	task_status: str = "Open"
	role: str | None = None
	user: str | None = None
	begin_on: int = 0
	duration: int = 0
	required_for_employee_creation: bool = False

	def to_dict(self) -> dict[str, object]:
		"""Return a serializable dictionary representation of one onboarding step."""
		return {
			"activity_name": self.activity_name,
			"task": self.task,
			"task_status": self.task_status,
			"role": self.role,
			"user": self.user,
			"begin_on": self.begin_on,
			"duration": self.duration,
			"required_for_employee_creation": self.required_for_employee_creation,
		}


@dataclass(frozen=True, slots=True)
class OnboardingRecord:
	"""Snapshot of one HRMS Employee Onboarding record and its ordered steps."""

	name: str
	company: str
	job_offer: str
	employee_name: str
	date_of_joining: str
	boarding_begins_on: str
	boarding_status: str
	employee_onboarding_template: str | None = None
	project: str | None = None
	employee: str | None = None
	identity_linked: bool = False
	steps: tuple[OnboardingStep, ...] = ()

	def has_created_tasks(self) -> bool:
		"""Return True when onboarding project or activity tasks were already created."""
		return bool(self.project) or any(bool(step.task) for step in self.steps)

	def to_dict(self) -> dict[str, object]:
		"""Return a serializable dictionary representation of the onboarding record."""
		return {
			"onboarding": self.name,
			"company": self.company,
			"job_offer": self.job_offer,
			"employee_name": self.employee_name,
			"date_of_joining": self.date_of_joining,
			"boarding_begins_on": self.boarding_begins_on,
			"boarding_status": self.boarding_status,
			"employee_onboarding_template": self.employee_onboarding_template,
			"project": self.project,
			"employee": self.employee,
			"identity_linked": self.identity_linked,
			"steps": [step.to_dict() for step in self.steps],
		}


class OnboardingPort(Protocol):
	"""Domain port implemented by the HRMS adapter and by in-memory test doubles."""

	def can_read(self) -> bool:
		"""Return True when the session user may read HRMS Employee Onboarding steps."""

	def can_start(self) -> bool:
		"""Return True when the session user may create and submit an Employee Onboarding."""

	def find_onboarding(
		self,
		*,
		onboarding: str | None = None,
		job_offer: str | None = None,
		employee: str | None = None,
		company: str | None = None,
	) -> OnboardingRecord | None:
		"""Find one active Employee Onboarding record matching the given selector."""

	def template_steps(self, template: str, company: str) -> tuple[OnboardingStep, ...]:
		"""Load the ordered checklist steps of one Employee Onboarding Template."""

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
		"""Create and submit one Employee Onboarding record with its template tasks."""

	def submit_existing_draft(
		self, record: OnboardingRecord, steps: tuple[OnboardingStep, ...]
	) -> OnboardingRecord:
		"""Populate missing activities on an existing draft onboarding and submit it once."""


def _required_text(raw_text: object, field_label: str) -> str:
	if not isinstance(raw_text, str) or not raw_text.strip():
		raise ValueError(f"{field_label} is required.")
	return raw_text.strip()


def _optional_text(raw_text: object) -> str | None:
	if not isinstance(raw_text, str) or not raw_text.strip():
		return None
	return raw_text.strip()


class OnboardingService:
	"""Pure domain service serving onboarding steps and single task creation from a template."""

	def __init__(self, port: OnboardingPort) -> None:
		self._port = port

	def can_read(self) -> bool:
		"""Return True when the active caller is allowed to read onboarding steps."""
		return self._port.can_read() is True

	def can_start(self) -> bool:
		"""Return True when the active caller is allowed to start onboarding from a template."""
		return self._port.can_start() is True

	def steps(
		self,
		*,
		onboarding: str | None = None,
		job_offer: str | None = None,
		employee: str | None = None,
		company: str | None = None,
	) -> dict[str, object]:
		"""Serve onboarding steps from one HRMS Employee Onboarding record."""
		if not self.can_read():
			raise PermissionError("Reading employee onboarding steps is not permitted.")
		onboarding_id = _optional_text(onboarding)
		offer_id = _optional_text(job_offer)
		employee_id = _optional_text(employee)
		company_name = _optional_text(company)
		if not (onboarding_id or offer_id or employee_id):
			raise ValueError("Provide onboarding, job_offer or employee.")
		record = self._port.find_onboarding(
			onboarding=onboarding_id,
			job_offer=offer_id,
			employee=employee_id,
			company=company_name,
		)
		if record is None:
			raise LookupError("Employee Onboarding record was not found.")
		if company_name and record.company != company_name:
			raise PermissionError("Employee Onboarding belongs to another company.")
		return record.to_dict()

	def start(
		self,
		*,
		job_offer: str,
		employee_onboarding_template: str,
		company: str,
		employee_name: str,
		date_of_joining: str,
		boarding_begins_on: str,
		holiday_list: str | None = None,
		employee: str | None = None,
	) -> dict[str, object]:
		"""Create onboarding tasks from the template at most once and return the HRMS steps."""
		if not self.can_start():
			raise PermissionError("Starting employee onboarding is not permitted.")
		offer_id = _required_text(job_offer, "job_offer")
		template_id = _required_text(employee_onboarding_template, "employee_onboarding_template")
		company_name = _required_text(company, "company")
		person_name = _required_text(employee_name, "employee_name")
		joining_date = _required_text(date_of_joining, "date_of_joining")
		start_date = _required_text(boarding_begins_on, "boarding_begins_on")
		existing = self._port.find_onboarding(job_offer=offer_id, company=company_name)
		if existing is not None:
			if existing.company != company_name:
				raise PermissionError("Employee Onboarding belongs to another company.")
			if existing.has_created_tasks():
				return {**existing.to_dict(), "created": False}
			steps = existing.steps or self._port.template_steps(template_id, company_name)
			if not steps:
				raise ValueError("Employee Onboarding Template has no activities.")
			submitted = self._port.submit_existing_draft(existing, steps)
			return {**submitted.to_dict(), "created": True}
		steps = self._port.template_steps(template_id, company_name)
		if not steps:
			raise ValueError("Employee Onboarding Template has no activities.")
		created = self._port.create_from_template(
			job_offer=offer_id,
			template=template_id,
			company=company_name,
			employee_name=person_name,
			date_of_joining=joining_date,
			boarding_begins_on=start_date,
			steps=steps,
			holiday_list=_optional_text(holiday_list),
			employee=_optional_text(employee),
		)
		return {**created.to_dict(), "created": True}
