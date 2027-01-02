# SPDX-License-Identifier: MIT
"""CC-P446: the onboarding steps of a new customer company, completed by real records.

The product owner defines the steps in the site config key `customer_onboarding_steps`, for example
`{"id": "first_invoice", "title": "Submit the first invoice", "doctype": "Sales Invoice",
"submitted": true, "owner_role": "Accounts Manager", "wait_days": 5}`.

A step is complete when the first matching record of the company exists. No user can mark a step.
Frappe's own `Onboarding Step` is site wide and the desk user marks it, so it cannot say which
company finished which step. The module stores nothing: the records and the Company are the source.
A pending step waits since the last earlier completion, or since the Company was created.
The module sends no message and registers no timer.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from platform_core.sdk import Module

STEPS_KEY = "customer_onboarding_steps"
_STEP_ID = re.compile("[a-z][a-z0-9_]*")


@dataclass(frozen=True, slots=True)
class Step:
	id: str
	title: str
	doctype: str
	owner_role: str
	wait_days: int
	# None counts records of the whole site, for example users and customers of a tenant.
	company_field: str | None = "company"
	submitted: bool = False
	# Extra Frappe filters, for example {"name": ["not in", ["Administrator", "Guest"]]}.
	filters: Mapping | None = None


def parse_steps(raw) -> tuple[Step, ...]:
	"""Read the owner's step list. An invalid entry raises ValueError, so no step is guessed."""
	if raw is None:
		return ()
	if not isinstance(raw, list):
		raise ValueError(STEPS_KEY)
	steps = []
	for entry in raw:
		if not isinstance(entry, Mapping):
			raise ValueError(STEPS_KEY)
		step = Step(
			entry.get("id"), entry.get("title"), entry.get("doctype"), entry.get("owner_role"),
			entry.get("wait_days"), entry.get("company_field", "company"), entry.get("submitted", False), entry.get("filters"),
		)
		texts = (step.title, step.doctype, step.owner_role)
		if (
			not isinstance(step.id, str) or not _STEP_ID.fullmatch(step.id)
			or not all(isinstance(text, str) and text.strip() for text in texts)
			or type(step.wait_days) is not int or step.wait_days < 1
			or not (step.company_field is None or isinstance(step.company_field, str) and step.company_field)
			or not isinstance(step.submitted, bool)
			or not (step.filters is None or isinstance(step.filters, Mapping))
			or step.id in {known.id for known in steps}
		):
			raise ValueError(f"{STEPS_KEY}: {entry.get('id')}")
		steps.append(step)
	return tuple(steps)


class OnboardingTracker:
	"""Compute step progress of one company. Every site fact comes through the constructor."""

	def __init__(
		self,
		steps: tuple[Step, ...],
		first_record: Callable[[Step, str], datetime | None],
		company_created: Callable[[str], datetime | None],
		now: Callable[[], datetime],
	) -> None:
		self._steps = steps
		self._first_record = first_record
		self._company_created = company_created
		self._now = now

	def progress(self, company: str) -> list[dict]:
		now = self._now()
		since = self._company_created(company)
		rows = []
		for step in self._steps:
			done = self._first_record(step, company)
			row = {"id": step.id, "title": step.title, "owner_role": step.owner_role, "wait_days": step.wait_days,
				"status": "completed" if done else "pending", "completed_at": _iso(done),
				"waiting_since": None, "waiting_days": None, "overdue": False}
			if done:
				since = done if since is None else max(since, done)
			elif since is not None:
				waited = (now - since).days
				row.update(waiting_since=_iso(since), waiting_days=waited, overdue=waited > step.wait_days)
			rows.append(row)
		return rows


def _iso(moment: datetime | None) -> str | None:
	return moment.isoformat() if moment else None


def _site_first_record(step: Step, company: str) -> datetime | None:
	import frappe

	if not frappe.db.exists("DocType", step.doctype):
		return None
	filters = dict(step.filters or {})
	if step.company_field:
		filters[step.company_field] = company
	if step.submitted:
		filters["docstatus"] = 1
	# ignore-permissions by design: the module checked the Company permission and returns only a time.
	rows = frappe.get_all(step.doctype, filters=filters, fields=["creation"], order_by="creation asc",
		limit_page_length=1)
	return rows[0]["creation"] if rows else None


def site_tracker() -> OnboardingTracker:
	"""Build the production tracker from the current site."""
	import frappe

	try:
		steps = parse_steps(frappe.conf.get(STEPS_KEY))
	except ValueError as error:
		frappe.throw(frappe._("The onboarding steps of this site are not valid: {0}").format(error))
	return OnboardingTracker(
		steps,
		_site_first_record,
		lambda company: frappe.db.get_value("Company", company, "creation"),
		frappe.utils.now_datetime,
	)


class OnboardingModule(Module):
	"""SDK module `customer_onboarding.steps`. Every answer is limited to companies the user may read."""

	actions = ("company_steps", "waiting_steps")

	def __init__(self, tracker: OnboardingTracker | None = None) -> None:
		self._tracker = tracker

	def permitted(self, action: str) -> bool:
		import frappe

		user = frappe.session.user
		return isinstance(user, str) and bool(user) and user != "Guest"

	def _site(self) -> OnboardingTracker:
		return self._tracker or site_tracker()

	def company_steps(self) -> dict:
		"""Steps of the requested company, or of the user's default company. Another company is refused."""
		import frappe

		user = frappe.session.user
		company = frappe.form_dict.get("company") or frappe.defaults.get_user_default("Company", user=user)
		if not isinstance(company, str) or not frappe.has_permission("Company", "read", doc=company, user=user):
			raise frappe.PermissionError(company)
		return {"company": company, "steps": self._site().progress(company)}

	def waiting_steps(self) -> dict:
		"""Overdue steps of readable companies whose responsible role the user holds."""
		import frappe

		roles = set(frappe.get_roles(frappe.session.user))
		tracker = self._site()
		waiting = []
		# list-limit: a tenant site holds a few companies, and the user permission filter narrows them.
		for company in frappe.get_list("Company", pluck="name"):
			for row in tracker.progress(company):
				if row["overdue"] and (row["owner_role"] in roles or "System Manager" in roles):
					waiting.append({"company": company, **{key: row[key] for key in (
						"id", "title", "owner_role", "waiting_since", "waiting_days", "wait_days")}})
		return {"steps": waiting}
