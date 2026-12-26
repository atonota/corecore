# SPDX-License-Identifier: AGPL-3.0
"""CC-P219 (G-30): the press_tr MCP server uninstalls an app only after confirmation.

Acceptance:
- CC-P219-A: an uninstall request without confirmation returns only a preview. The app stays.
- CC-P219-B: a confirmed uninstall request opens a Press Agent Job and records the feedback.

The test calls the tool the way the MCP server does: through ``serve_request`` and the registered
tool table. ``PressSite.uninstall_app`` copies the steps of Press ``Site.uninstall_app``
(``press/press/doctype/site/site.py``): it files the feedback with
``collect_app_uninstall_feedback``, which reads the team from ``frappe.local.team_name`` in a
request, then queues the Agent Job and marks the site "Pending". All names are made up.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p219.py' -v
"""

import unittest
from types import SimpleNamespace

import test_mcp_server as base

SITE = "demo.example.test"


class PressSite:
	"""The Press steps of ``Site.uninstall_app`` that write records."""

	def __init__(self, frappe, name, team, status="Active", apps=("frappe", "crm_tr")):
		self._frappe = frappe
		self.name = name
		self.team = team
		self.status = status
		self.apps = [SimpleNamespace(app=app) for app in apps]
		self.jobs = []
		self.feedback = []
		self.saved = 0

	def uninstall_app(self, app, create_offsite_backup=False, feedback=""):
		if app and feedback and self.name:
			# collect_app_uninstall_feedback reads get_current_team(), which reads team_name.
			self.feedback.append(
				{
					"doctype": "Marketplace App Feedback",
					"marketplace_app": app,
					"feedback": feedback,
					"site": self.name,
					"team": getattr(self._frappe.local, "team_name", None),
				}
			)
		job = SimpleNamespace(
			name=f"job-{len(self.jobs) + 1}",
			job_type="Uninstall App from Site",
			site=self.name,
			app=app,
			create_offsite_backup=create_offsite_backup,
		)
		self.jobs.append(job)
		self.status = "Pending"
		self.saved += 1
		return job.name


class UninstallAppTest(unittest.TestCase):
	def setUp(self):
		base.McpServerTest.setUp(self)
		self.press_site = PressSite(self.frappe, SITE, "team-a")
		self.frappe.docs[("Site", SITE)] = self.press_site

	def tools(self):
		self.server.serve_request()
		return self.server.mcp.tools

	def installed_apps(self):
		return [row.app for row in self.press_site.apps]

	def test_cc_p219_a_without_confirmation_returns_only_a_preview(self):
		tools = self.tools()
		self.frappe.logs.clear()
		preview = tools["uninstall_app"](
			site=SITE, app="crm_tr", create_offsite_backup=True, feedback="  No longer needed.  "
		)
		self.assertEqual(
			preview,
			{
				"action": "uninstall_app",
				"site": SITE,
				"app": "crm_tr",
				"create_offsite_backup": True,
				"feedback": "No longer needed.",
				"preview": True,
				"requires_confirm": True,
				"next_step": "Call again with confirm=true to run this action.",
			},
		)
		# A truthy value that is not the boolean true is not a confirmation.
		for confirm in (False, "true", 1, None):
			with self.subTest(confirm=confirm):
				result = tools["uninstall_app"](site=SITE, app="crm_tr", confirm=confirm)
				self.assertTrue(result["preview"])
		self.assertEqual(self.press_site.jobs, [])
		self.assertEqual(self.press_site.feedback, [])
		self.assertEqual(self.press_site.status, "Active")
		self.assertIn("crm_tr", self.installed_apps())
		self.assertEqual({log["status"] for log in self.frappe.logs}, {"Preview"})

	def test_cc_p219_b_confirmed_uninstall_opens_a_press_job_and_records_feedback(self):
		tools = self.tools()
		self.frappe.logs.clear()
		result = tools["uninstall_app"](
			site=SITE,
			app="crm_tr",
			create_offsite_backup=True,
			feedback="The reports were not enough.",
			confirm=True,
		)
		self.assertEqual(
			result,
			{
				"action": "uninstall_app",
				"site": SITE,
				"app": "crm_tr",
				"create_offsite_backup": True,
				"feedback": "The reports were not enough.",
				"status": "triggered",
				"job": "job-1",
			},
		)
		[job] = self.press_site.jobs
		self.assertEqual((job.job_type, job.site, job.app), ("Uninstall App from Site", SITE, "crm_tr"))
		self.assertTrue(job.create_offsite_backup)
		self.assertEqual(
			self.press_site.feedback,
			[
				{
					"doctype": "Marketplace App Feedback",
					"marketplace_app": "crm_tr",
					"feedback": "The reports were not enough.",
					"site": SITE,
					"team": "team-a",
				}
			],
		)
		self.assertEqual(self.press_site.status, "Pending")
		self.assertFalse(hasattr(self.frappe.local, "team_name"))
		self.assertFalse(hasattr(self.frappe.local, "team"))
		self.assertEqual([log["status"] for log in self.frappe.logs], ["Done"])

	def test_an_inactive_site_is_refused(self):
		tools = self.tools()
		for status in ("Pending", "Installing", "Updating", "Inactive", "Broken", "Suspended", "Archived"):
			with self.subTest(status=status):
				self.press_site.status = status
				for confirm in (False, True):
					with self.assertRaises(base.Invalid):
						tools["uninstall_app"](site=SITE, app="crm_tr", confirm=confirm)
		self.assertEqual(self.press_site.jobs, [])

	def test_only_an_installed_app_other_than_frappe_is_accepted(self):
		tools = self.tools()
		for app in ("frappe", "hrms_tr", ["in", ["crm_tr"]], ""):
			with self.subTest(app=app), self.assertRaises(base.Invalid):
				tools["uninstall_app"](site=SITE, app=app, confirm=True)
		self.assertEqual(self.press_site.jobs, [])

	def test_backup_flag_and_feedback_are_validated(self):
		tools = self.tools()
		bad_arguments = (
			{"create_offsite_backup": "yes"},
			{"create_offsite_backup": 1},
			{"feedback": ["not", "text"]},
			{"feedback": "x" * 2001},
		)
		for arguments in bad_arguments:
			with self.subTest(arguments=arguments), self.assertRaises(base.Invalid):
				tools["uninstall_app"](site=SITE, app="crm_tr", confirm=True, **arguments)
		self.assertEqual(self.press_site.jobs, [])

	def test_without_feedback_press_files_no_feedback(self):
		tools = self.tools()
		result = tools["uninstall_app"](site=SITE, app="crm_tr", confirm=True)
		self.assertEqual(result["status"], "triggered")
		self.assertFalse(self.press_site.jobs[0].create_offsite_backup)
		self.assertEqual(self.press_site.feedback, [])


if __name__ == "__main__":
	unittest.main()
