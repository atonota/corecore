# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoints for project tasks on ERPNext sites (CC-P442)."""

from __future__ import annotations

import frappe

from erpnext_bridge.projects import TASK_DOCTYPE, ErpnextTaskService


def _service() -> ErpnextTaskService:
	if frappe.session.user in ("", "Guest"):
		raise frappe.PermissionError
	return ErpnextTaskService(frappe)


@frappe.whitelist(methods=["POST"])
def create_task(project: str, subject: str, assign_to: str, due_date: str) -> dict:
	"""Open a task in an ERPNext project, assign it to a project member and notify that member."""
	if not frappe.has_permission(TASK_DOCTYPE, "create"):
		frappe.throw(frappe._("You do not have permission to use project tasks."), frappe.PermissionError)
	return _service().create_task(project=project, subject=subject, assign_to=assign_to, due_date=due_date)


@frappe.whitelist(methods=["GET"])
def list_project_tasks(project: str) -> dict:
	"""List the tasks of a project. Only project members see them."""
	if not frappe.has_permission(TASK_DOCTYPE, "read"):
		frappe.throw(frappe._("You do not have permission to use project tasks."), frappe.PermissionError)
	return _service().list_tasks(project=project)


@frappe.whitelist(methods=["POST"])
def add_task_dependency(task: str, depends_on: str) -> dict:
	"""Make a task wait for another task. A dependency loop is refused with its reason."""
	if not frappe.has_permission(TASK_DOCTYPE, "write"):
		frappe.throw(frappe._("You do not have permission to use project tasks."), frappe.PermissionError)
	return _service().add_dependency(task=task, depends_on=depends_on)
