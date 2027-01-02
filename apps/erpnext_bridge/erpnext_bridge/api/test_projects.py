# SPDX-License-Identifier: MIT
"""Endpoint authorization tests for `erpnext_bridge.api.projects` (CC-P442).

A guest and a person outside the project are refused on the `cc-p442` trial site.
No task, dependency or notification changes.
"""

from __future__ import annotations

import copy
import importlib
import sys
import unittest
from unittest.mock import patch

from platform_core.tests.test_cc_p442 import OUTSIDER, PROJECT, FakePermissionError, TrialSite

MEMBER_ONLY_SUBJECT = "Step 1"


class TestProjectEndpointAccess(unittest.TestCase):
	"""Verify guest denial and outsider denial for every project task endpoint."""

	def assert_refused(self, caller: str, endpoint: str, **params) -> None:
		"""Call `endpoint` as `caller`. It must raise a permission error, leak no task and change nothing."""
		site = TrialSite()
		site.user = caller
		before = copy.deepcopy(site.tasks)
		with patch.dict(sys.modules, site.frappe()):
			sys.modules.pop("erpnext_bridge.projects", None)
			api = importlib.reload(importlib.import_module("erpnext_bridge.api.projects"))
			with self.assertRaises(FakePermissionError) as refusal:
				getattr(api, endpoint)(**params)
		self.assertNotIn(MEMBER_ONLY_SUBJECT, str(refusal.exception))
		self.assertEqual(site.tasks, before)
		self.assertEqual(site.notifications, [])

	def test_create_task_guest_denied(self):
		self.assert_refused(
			"Guest", "create_task", project=PROJECT, subject="X", assign_to=OUTSIDER, due_date="2027-01-15"
		)

	def test_create_task_foreign_data_denied(self):
		self.assert_refused(
			OUTSIDER, "create_task", project=PROJECT, subject="X", assign_to=OUTSIDER, due_date="2027-01-15"
		)

	def test_list_project_tasks_guest_denied(self):
		self.assert_refused("Guest", "list_project_tasks", project=PROJECT)

	def test_list_project_tasks_foreign_data_denied(self):
		self.assert_refused(OUTSIDER, "list_project_tasks", project=PROJECT)

	def test_add_task_dependency_guest_denied(self):
		self.assert_refused("Guest", "add_task_dependency", task="TASK-0002", depends_on="TASK-0001")

	def test_add_task_dependency_foreign_data_denied(self):
		self.assert_refused(OUTSIDER, "add_task_dependency", task="TASK-0002", depends_on="TASK-0001")


if __name__ == "__main__":
	unittest.main()
