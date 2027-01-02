# SPDX-License-Identifier: MIT
"""Project tasks on ERPNext Project, Task and Task Depends On records (CC-P442).

No new record type is added. A task of a project is visible only to the project's members
(`Project User` rows). A task is assigned with Frappe's built-in assignment, which writes the
ToDo and the notification. A dependency that would make tasks wait for each other is refused
with the waiting chain as the reason.
"""

from __future__ import annotations

from datetime import date
from importlib import import_module

PROJECT_DOCTYPE = "Project"
TASK_DOCTYPE = "Task"
PROJECT_MEMBER_DOCTYPE = "Project User"
DEPENDENCY_DOCTYPE = "Task Depends On"
TASK_FIELDS = ["name", "subject", "status", "exp_end_date", "_assign"]
MAX_SUBJECT = 140
MAX_LISTED_TASKS = 500


class ErpnextTaskService:
	"""Create, assign, list and chain project tasks for the session user."""

	def __init__(self, frappe_module):
		self._frappe = frappe_module

	def _fail(self, message: str, *values: object, exc: type[Exception] | None = None):
		frappe = self._frappe
		frappe.throw(frappe._(message).format(*values), exc or frappe.ValidationError)

	def _company_allowed(self, company: str | None, user: str) -> bool:
		if not company or user == "Administrator":
			return True
		return bool(self._frappe.has_permission("Company", "read", doc=company, user=user))

	def _project_company(self, project: str) -> tuple[bool, str | None]:
		rows = self._frappe.get_all(PROJECT_DOCTYPE, filters={"name": project}, fields=["name", "company"], limit=1)
		return (True, rows[0].get("company")) if rows else (False, None)

	def permitted_projects(self, projects: list[str], user: str) -> list[str]:
		"""Keep only existing projects whose company the user may read."""
		if not projects:
			return []
		rows = self._frappe.get_all(
			PROJECT_DOCTYPE, filters={"name": ["in", projects]}, fields=["name", "company"], limit=len(projects)
		)
		companies = {row["name"]: row.get("company") for row in rows}
		return [name for name in projects if name in companies and self._company_allowed(companies[name], user)]

	def members(self, project: str) -> set[str]:
		"""Return the users listed on the project's ERPNext member table."""
		filters = {"parent": project, "parenttype": "Project"}
		return set(self._frappe.get_all(PROJECT_MEMBER_DOCTYPE, filters=filters, pluck="user"))

	def can_see(self, project: str | None, user: str, company: str | None = None) -> bool:
		"""A task without a project follows role and company permissions. A project task also needs membership."""
		if user == "Administrator":
			return True
		if not project:
			return self._company_allowed(company, user)
		exists, project_company = self._project_company(project)
		return exists and self._company_allowed(company or project_company, user) and user in self.members(project)

	def _visible_task(self, name: object, ptype: str):
		frappe = self._frappe
		if not isinstance(name, str) or not name.strip():
			self._fail("A task name is required.")
		does_not_exist = getattr(frappe, "DoesNotExistError", KeyError)
		try:
			task = frappe.get_doc(TASK_DOCTYPE, name.strip())
		except (KeyError, does_not_exist):
			self._fail("This task is not available.", exc=frappe.PermissionError)
		if not self.can_see(task.get("project"), frappe.session.user, task.get("company")):
			self._fail("This task is not available.", exc=frappe.PermissionError)
		frappe.has_permission(TASK_DOCTYPE, ptype, doc=task, throw=True)
		return task

	def create_task(self, project: str, subject: str, assign_to: str, due_date: str) -> dict:
		"""Open one task in the project, assign it to a member and notify the member."""
		frappe = self._frappe
		if not isinstance(subject, str) or not 0 < len(subject.strip()) <= MAX_SUBJECT:
			self._fail("The subject must be text of 1 to {0} characters.", MAX_SUBJECT)
		try:
			due = date.fromisoformat(str(due_date)).isoformat()
		except ValueError:
			self._fail("The due date must be an ISO date such as 2027-01-15.")
		if not isinstance(project, str) or not self.can_see(project, frappe.session.user):
			self._fail("This project is not available.", exc=frappe.PermissionError)
		if assign_to not in self.members(project):
			self._fail("{0} is not a member of project {1}. Add the person to the project first.", assign_to, project)
		_exists, project_company = self._project_company(project)
		values = {"doctype": TASK_DOCTYPE, "project": project, "subject": subject.strip(), "exp_end_date": due}
		if project_company:
			values["company"] = project_company
		task = frappe.get_doc(values).insert()
		import_module("frappe.desk.form.assign_to").add(
			{"assign_to": [assign_to], "doctype": TASK_DOCTYPE, "name": task.name, "date": due, "notify": 1}
		)
		return {"name": task.name, "project": project, "assigned_to": assign_to, "due_date": due}

	def list_tasks(self, project: str) -> dict:
		"""List the project's tasks. A person outside the project gets a permission error."""
		frappe = self._frappe
		if not isinstance(project, str) or not self.can_see(project, frappe.session.user):
			self._fail("This project is not available.", exc=frappe.PermissionError)
		frappe.has_permission(TASK_DOCTYPE, "read", throw=True)
		tasks = frappe.get_all(
			TASK_DOCTYPE, filters={"project": project}, fields=TASK_FIELDS, order_by="name asc", limit=MAX_LISTED_TASKS
		)
		return {"project": project, "tasks": tasks}

	def waiting_chain(self, task: str, depends_on: str) -> list[str] | None:
		"""Return the chain from `depends_on` back to `task` if `task` waiting for it closes a loop."""
		parents: dict[str, str | None] = {depends_on: None}
		queue = [depends_on]
		while queue:
			current = queue.pop(0)
			if current == task:
				chain = [current]
				while parents[chain[-1]] is not None:
					chain.append(parents[chain[-1]])
				return chain[::-1]
			filters = {"parent": current, "parenttype": TASK_DOCTYPE}
			for waited in self._frappe.get_all(DEPENDENCY_DOCTYPE, filters=filters, pluck="task"):
				if waited not in parents:
					parents[waited] = current
					queue.append(waited)
		return None

	def refuse_loop(self, task: str, depends_on: str) -> None:
		"""Raise a validation error naming the loop when `task` must not wait for `depends_on`."""
		chain = self.waiting_chain(task, depends_on)
		if chain is not None:
			self._fail(
				"Task {0} cannot wait for {1}: the tasks would wait for each other ({2}).",
				task,
				depends_on,
				" -> ".join(chain),
			)

	def add_dependency(self, task: str, depends_on: str) -> dict:
		"""Make `task` wait for `depends_on` after checking access and loops."""
		record = self._visible_task(task, "write")
		waited = self._visible_task(depends_on, "read")
		self.refuse_loop(record.name, waited.name)
		record.append("depends_on", {"task": waited.name})
		record.save()
		return {"name": record.name, "depends_on": waited.name}


def validate_task(doc, method: str | None = None) -> None:
	"""`doc_events` hook: the same loop check for a task saved from the desk or the REST API."""
	import frappe

	if doc.is_new():
		return
	service = ErpnextTaskService(frappe)
	for row in doc.get("depends_on") or []:
		waited = row.get("task") if hasattr(row, "get") else getattr(row, "task", None)
		if waited:
			service.refuse_loop(doc.name, waited)


def task_has_permission(doc, ptype: str | None = None, user: str | None = None, debug: bool = False) -> bool:
	"""`has_permission` hook: a project task opens only for an authorized company and project member."""
	import frappe

	return ErpnextTaskService(frappe).can_see(doc.get("project"), user or frappe.session.user, doc.get("company"))


def task_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""`permission_query_conditions` hook: list only tasks without a project or of the user's projects."""
	import frappe

	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	filters = {"user": user, "parenttype": "Project"}
	# list-limit: every project of the user must be in the condition, or a member loses tasks.
	member_projects = frappe.get_all(PROJECT_MEMBER_DOCTYPE, filters=filters, pluck="parent")
	projects = ErpnextTaskService(frappe).permitted_projects(list(member_projects), user)
	allowed = ", ".join(frappe.db.escape(project) for project in projects) or "''"
	return f"(ifnull(`tabTask`.`project`, '') = '' or `tabTask`.`project` in ({allowed}))"
