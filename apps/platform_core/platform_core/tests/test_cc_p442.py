# SPDX-License-Identifier: MIT
"""CC-P442: project tasks open on ERPNext Project and Task records through `erpnext_bridge`.

- CC-P442-A: a manager assigns a task to a project member. The member sees it and is notified.
- CC-P442-B: a person outside the project asks for the tasks. No task is shown.
- CC-P442-C: two tasks wait for each other. The record is refused with the reason.

The `cc-p442` trial site has one project, three tasks and two users. The test calls the module
actions declared in the bridge `hooks.py`; Frappe and ERPNext are an in-memory fake.

(cd apps/platform_core && python3.14 -B -m unittest platform_core.tests.test_cc_p442 -v)
"""

from __future__ import annotations

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[4]
BRIDGE_APP = REPO / "apps" / "erpnext_bridge"
for app_path in (REPO / "apps" / "platform_core", BRIDGE_APP):
	if str(app_path) not in sys.path:
		sys.path.insert(0, str(app_path))

MANAGER = "manager@cc-p442.example.test"
MEMBER = "member@cc-p442.example.test"
OUTSIDER = "outsider@cc-p442.example.test"
COMPANY = "Primary Co"
OTHER_COMPANY = "Sibling Co"
PROJECT = "PROJ-0001"
OTHER_PROJECT = "PROJ-0002"


class FakePermissionError(Exception):
	pass


class FakeValidationError(Exception):
	pass


class FakeTask(dict):
	def __init__(self, site: TrialSite, values: dict):
		super().__init__(values)
		self.site = site

	def __getattr__(self, key: str):
		if key == "is_new":
			return lambda: "name" not in self
		return self.get(key)

	def append(self, table: str, row: dict) -> None:
		self.setdefault(table, []).append(row)

	def insert(self):
		self["name"] = f"TASK-{len(self.site.tasks) + 1:04d}"
		return self.save()

	def save(self):
		self.site.tasks[self["name"]] = dict(self)
		return self


class TrialSite:
	"""The `cc-p442` trial site: one project with two members, three tasks and an outsider."""

	def __init__(self) -> None:
		self.user = MANAGER
		self.projects = {PROJECT: COMPANY, OTHER_PROJECT: OTHER_COMPANY}
		self.user_companies = {MANAGER: {COMPANY}, MEMBER: {COMPANY}, OUTSIDER: {COMPANY}}
		self.members = {PROJECT: [MANAGER, MEMBER], OTHER_PROJECT: [MEMBER]}
		self.tasks = {
			f"TASK-000{number}": {
				"name": f"TASK-000{number}",
				"project": PROJECT,
				"company": COMPANY,
				"subject": f"Step {number}",
			}
			for number in (1, 2, 3)
		}
		self.notifications: list[dict] = []

	def has_permission(self, doctype: str, _ptype: str = "read", doc=None, user: str | None = None, throw: bool = False, **_kwargs):
		if doctype == "Company" and isinstance(doc, str):
			allowed = doc in self.user_companies.get(user or self.user, set())
			if not allowed and throw:
				raise FakePermissionError("Company is not permitted.")
			return allowed
		return True

	def get_all(self, doctype: str, filters: dict, fields=None, pluck=None, **_kwargs):
		if doctype == "Project":
			wanted = filters["name"][1] if isinstance(filters["name"], list) else [filters["name"]]
			return [{"name": name, "company": self.projects[name]} for name in wanted if name in self.projects]
		if doctype == "Project User" and "user" in filters:
			return [project for project, users in self.members.items() if filters["user"] in users]
		if doctype == "Project User":
			return list(self.members.get(filters["parent"], []))
		if doctype == "Task Depends On":
			return [row["task"] for row in self.tasks.get(filters["parent"], {}).get("depends_on", [])]
		rows = [task for task in self.tasks.values() if task.get("project") == filters["project"]]
		return [{field: row.get(field) for field in fields} for row in rows]

	def get_doc(self, doctype_or_values, name: str | None = None) -> FakeTask:
		if isinstance(doctype_or_values, dict):
			return FakeTask(self, doctype_or_values)
		return FakeTask(self, dict(self.tasks[name]))

	def assign(self, args: dict) -> None:
		self.notifications.append(dict(args))

	def frappe(self) -> dict[str, types.ModuleType]:
		runtime = types.ModuleType("frappe")
		runtime.PermissionError = FakePermissionError
		runtime.ValidationError = FakeValidationError
		runtime._ = lambda text: text
		runtime.session = types.SimpleNamespace(user=self.user)
		runtime.whitelist = lambda **_kwargs: (lambda function: function)
		runtime.has_permission = self.has_permission
		runtime.get_all = self.get_all
		runtime.get_doc = self.get_doc

		def throw(message: str, exc: type[Exception] = FakeValidationError):
			raise exc(message)

		runtime.throw = throw
		assign_module = types.ModuleType("frappe.desk.form.assign_to")
		assign_module.add = self.assign
		return {"frappe": runtime, "frappe.desk.form.assign_to": assign_module}


class ProjectTaskTest(unittest.TestCase):
	def setUp(self) -> None:
		self.site = TrialSite()

	def call(self, user: str, action: str, **params):
		self.site.user = user
		tree = ast.parse((BRIDGE_APP / "erpnext_bridge" / "hooks.py").read_text(encoding="utf-8"))
		hooks = {
			node.targets[0].id: ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
		}
		target = hooks["app_module_actions"][action]
		self.assertIn(target, hooks["website_user_allowed_methods"])
		module_name, _dot, function_name = target.rpartition(".")
		with patch.dict(sys.modules, self.site.frappe()):
			sys.modules.pop("erpnext_bridge.projects", None)
			module = importlib.reload(importlib.import_module(module_name))
			return getattr(module, function_name)(**params)

	def test_cc_p442_a_assigned_member_sees_task_and_is_notified(self):
		created = self.call(
			MANAGER, "create_task", project=PROJECT, subject="Prepare offer", assign_to=MEMBER, due_date="2027-01-15"
		)
		self.assertEqual(self.site.tasks[created["name"]]["exp_end_date"], "2027-01-15")
		self.assertEqual(self.site.tasks[created["name"]]["company"], COMPANY)
		self.assertEqual(self.site.notifications[-1]["assign_to"], [MEMBER])
		self.assertEqual(self.site.notifications[-1]["notify"], 1)
		visible = self.call(MEMBER, "list_project_tasks", project=PROJECT)["tasks"]
		self.assertIn(created["name"], [task["name"] for task in visible])

	def test_assignee_outside_the_project_is_refused(self):
		with self.assertRaises(FakeValidationError):
			self.call(MANAGER, "create_task", project=PROJECT, subject="X", assign_to=OUTSIDER, due_date="2027-01-15")
		self.assertEqual(len(self.site.tasks), 3)

	def test_cc_p442_b_outsider_sees_no_task(self):
		with self.assertRaises(FakePermissionError):
			self.call(OUTSIDER, "list_project_tasks", project=PROJECT)
		with patch.dict(sys.modules, self.site.frappe()):
			sys.modules.pop("erpnext_bridge.projects", None)
			from erpnext_bridge.projects import task_has_permission, task_query_conditions

			self.assertFalse(task_has_permission(FakeTask(self.site, self.site.tasks["TASK-0001"]), user=OUTSIDER))
			self.assertTrue(task_has_permission(FakeTask(self.site, self.site.tasks["TASK-0001"]), user=MEMBER))
			foreign_task = FakeTask(
				self.site, {"name": "TASK-0099", "project": OTHER_PROJECT, "company": OTHER_COMPANY, "subject": "Other"}
			)
			self.assertFalse(task_has_permission(foreign_task, user=MEMBER))
			sys.modules["frappe"].db = types.SimpleNamespace(escape=lambda text: f"'{text}'")
			self.assertNotIn(PROJECT, task_query_conditions(OUTSIDER))
			self.assertIn(f"'{PROJECT}'", task_query_conditions(MEMBER))
			self.assertNotIn(OTHER_PROJECT, task_query_conditions(MEMBER))
			fake_pydantic = types.ModuleType("pydantic")
			fake_pydantic.BaseModel, fake_pydantic.ConfigDict, fake_pydantic.Field = object, dict, dict
			sys.modules["pydantic"] = fake_pydantic
			sys.modules.pop("erpnext_bridge.projects_ai_tools", None)
			ai_tools = importlib.import_module("erpnext_bridge.projects_ai_tools")
			sys.modules["frappe"].session.user = OUTSIDER
			with self.assertRaises(FakePermissionError):
				ai_tools.read_project_tasks(PROJECT)

	def test_sibling_company_project_is_denied_without_company_permission(self):
		with self.assertRaises(FakePermissionError):
			self.call(MEMBER, "list_project_tasks", project=OTHER_PROJECT)
		with self.assertRaises(FakePermissionError):
			self.call(
				MEMBER, "create_task", project=OTHER_PROJECT, subject="X", assign_to=MEMBER, due_date="2027-01-15"
			)
		with self.assertRaises(FakePermissionError):
			self.call(MANAGER, "add_task_dependency", task="TASK-0001", depends_on="TASK-9999")

	def test_cc_p442_c_tasks_waiting_for_each_other_are_refused_with_reason(self):
		self.call(MANAGER, "add_task_dependency", task="TASK-0002", depends_on="TASK-0001")
		self.call(MANAGER, "add_task_dependency", task="TASK-0003", depends_on="TASK-0002")
		with self.assertRaises(FakeValidationError) as refusal:
			self.call(MANAGER, "add_task_dependency", task="TASK-0001", depends_on="TASK-0003")
		self.assertIn("TASK-0003 -> TASK-0002 -> TASK-0001", str(refusal.exception))
		self.assertNotIn("depends_on", self.site.tasks["TASK-0001"])
		with self.assertRaises(FakeValidationError):
			self.call(MANAGER, "add_task_dependency", task="TASK-0001", depends_on="TASK-0001")
		with patch.dict(sys.modules, self.site.frappe()):
			sys.modules.pop("erpnext_bridge.projects", None)
			from erpnext_bridge.projects import validate_task

			draft = FakeTask(self.site, {**self.site.tasks["TASK-0001"], "depends_on": [{"task": "TASK-0003"}]})
			with self.assertRaises(FakeValidationError) as desk_refusal:
				validate_task(draft)
			self.assertIn("TASK-0003 -> TASK-0002 -> TASK-0001", str(desk_refusal.exception))


if __name__ == "__main__":
	unittest.main()
