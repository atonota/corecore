# SPDX-License-Identifier: MIT
"""AI read tool for project tasks (CC-P442).

The tool runs as the signed-in caller. A person outside the project gets a permission error
before any task is read, so no task data reaches a model.
"""

from __future__ import annotations

import frappe
from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.projects import ErpnextTaskService

TOOL_PATH = "erpnext_bridge.projects_ai_tools"


class ListProjectTasksArguments(BaseModel):
	"""Arguments for listing the tasks of one ERPNext project."""

	model_config = ConfigDict(strict=True, extra="forbid")
	project: str = Field(min_length=1, max_length=140)


def read_project_tasks(project: str) -> dict:
	"""List a project's tasks with the project membership check."""
	return ErpnextTaskService(frappe).list_tasks(project=project)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for project tasks."""
	return [
		{
			"name": "list_project_tasks",
			"description": "List the tasks, assignees and due dates of an ERPNext project the caller is a member of.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.ListProjectTasksArguments",
			"handler": f"{TOOL_PATH}.read_project_tasks",
		},
	]
