# SPDX-License-Identifier: MIT
"""Writes of an `Automation Flow` that a support session starts follow the rules of that session.

Frappe queues a trigger row and runs it later in one shared job. The runner changes the user with
`frappe.set_user`, and that call clears the session id and the impersonator.

The tests queue a real trigger row, then call Frappe's own drain job as a worker does. Only the commits
of the drain are left out, so every test rolls back.
"""

import json
from unittest.mock import Mock, patch

import frappe
from frappe.automation_engine import events
from frappe.automation_engine.registry import clear_automation_cache
from frappe.tests import IntegrationTestCase

from platform_core.identity import impersonation, support_automation, support_jobs
from platform_core.identity.tests import test_impersonation_write_hooks as write_hooks

QUEUE = "Automation Trigger Queue"
PREFIX = "Fictional Automation"
CREATED_ROLE = f"{PREFIX} Role"
CREATED_TODO = f"{PREFIX} task"


class TestSupportAutomation(IntegrationTestCase):
	insert = write_hooks.TestImpersonationWriteHooks.insert
	open_support_session = write_hooks.TestImpersonationWriteHooks.open_support_session
	close_session = write_hooks.TestImpersonationWriteHooks.close_session
	sample_consent = write_hooks.TestImpersonationWriteHooks.sample_consent
	audit_details = write_hooks.TestImpersonationWriteHooks.audit_details
	run_as_worker = write_hooks.TestImpersonationWriteHooks.run_as_worker
	queue_job = write_hooks.TestImpersonationWriteHooks.queue_job
	link_customer_request = write_hooks.TestImpersonationWriteHooks.link_customer_request

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(clear_automation_cache)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(support_jobs.clear_state)
		support_jobs.install()
		self.contact = self.insert("Contact", first_name=f"{PREFIX} Contact")

	def add_flow(self, doctype, values, **fields):
		"""The customer's own flow: a changed contact creates a record."""
		flow = frappe.get_doc(
			{
				"doctype": "Automation Flow",
				"title": f"{PREFIX} {doctype}",
				"trigger_type": "Doc Updated",
				"document_type": "Contact",
				"enabled": 1,
				"actions": [
					{
						"action_type": "CreateDocument",
						"params": json.dumps({"doctype": doctype, "values": values}),
					}
				],
				**fields,
			}
		).insert()
		clear_automation_cache()
		return flow.name

	def change_contact(self):
		contact = frappe.get_doc("Contact", self.contact)
		contact.last_name = frappe.generate_hash(length=8)
		contact.save()

	def drain(self, **worker):
		job = self.queue_job(write_hooks.DRAIN_JOB)
		with patch.object(frappe.db, "commit"):
			self.run_as_worker(job, **worker)

	def runs(self, flow):
		return frappe.get_all("Automation Run", filters={"automation": flow}, pluck="status")

	def test_customer_automation_creates_a_restricted_record(self):
		flow = self.add_flow("Role", {"role_name": CREATED_ROLE})
		self.change_contact()
		self.drain()
		self.assertEqual(self.runs(flow), ["Success"])
		self.assertTrue(frappe.db.exists("Role", CREATED_ROLE))

	def test_automation_of_a_support_session_never_creates_a_restricted_record(self):
		flow = self.add_flow("Role", {"role_name": CREATED_ROLE})
		self.open_support_session()
		self.change_contact()
		self.drain()
		self.assertFalse(frappe.db.exists("Role", CREATED_ROLE))
		self.assertEqual(self.runs(flow), ["Failed"])

	def test_automation_of_a_support_session_gets_an_audit_row(self):
		self.add_flow("ToDo", {"description": CREATED_TODO})
		self.open_support_session()
		self.change_contact()
		self.drain()
		name = frappe.db.get_value("ToDo", {"description": CREATED_TODO}, "name")
		self.assertTrue(name)
		self.assertIn(
			("insert", "ToDo", name, write_hooks.OPERATOR_SUBJECT),
			[
				(row["action"], row["reference_doctype"], row["reference_name"], row["operator_subject"])
				for row in self.audit_details()
			],
		)

	def end_support_session(self):
		frappe.cache.delete_value(f"{impersonation.BINDING_SID_PREFIX}{write_hooks.SUPPORT_SID}")

	def leave_support_session(self):
		"""Another person's request follows: the state of the support session is gone."""
		frappe.set_user("Administrator")
		support_jobs.clear_state()

	def test_automation_writes_nothing_after_the_support_session_ended(self):
		self.add_flow("ToDo", {"description": CREATED_TODO})
		self.open_support_session()
		self.change_contact()
		self.end_support_session()
		self.drain()
		self.assertEqual(frappe.db.get_value(QUEUE, {"ref_name": self.contact}, "status"), "Failed")
		self.assertFalse(frappe.db.exists("ToDo", {"description": CREATED_TODO}))

	def test_a_support_session_does_not_change_the_automation_of_another_user(self):
		# The job of the ended session runs the rows of all users.
		flow = self.add_flow("Role", {"role_name": CREATED_ROLE})
		self.change_contact()
		self.open_support_session()
		job = self.queue_job(write_hooks.DRAIN_JOB)
		self.end_support_session()
		with patch.object(frappe.db, "commit"):
			self.run_as_worker(job)
		self.assertEqual(self.runs(flow), ["Success"])
		self.assertTrue(frappe.db.exists("Role", CREATED_ROLE))
		self.assertFalse(self.audit_details())

	def drain_shared_change(self, support_first):
		if not support_first:
			self.change_contact()
		self.open_support_session()
		self.change_contact()
		self.leave_support_session()
		if support_first:
			self.change_contact()
		self.assertEqual(frappe.db.count(QUEUE, {"ref_name": self.contact}), 1)
		self.drain()

	def test_a_shared_row_keeps_the_support_session_in_both_orders(self):
		# One row stands for both changes, and its run reads the operator's values.
		for support_first in (True, False):
			with self.subTest(support_first=support_first):
				frappe.db.savepoint("shared_row")
				flow = self.add_flow("Role", {"role_name": CREATED_ROLE})
				self.drain_shared_change(support_first)
				self.assertFalse(frappe.db.exists("Role", CREATED_ROLE))
				self.assertEqual(self.runs(flow), ["Failed"])

				# A later customer change starts a new run without the previous restrictions.
				self.change_contact()
				self.drain()
				self.assertTrue(frappe.db.exists("Role", CREATED_ROLE))
				self.assertCountEqual(self.runs(flow), ["Failed", "Success"])
				frappe.db.rollback(save_point="shared_row")

	def test_a_shared_row_performs_an_allowed_action_once_in_both_orders(self):
		for support_first in (True, False):
			with self.subTest(support_first=support_first):
				frappe.db.savepoint("shared_row")
				flow = self.add_flow("ToDo", {"description": CREATED_TODO})
				self.drain_shared_change(support_first)
				self.assertEqual(self.runs(flow), ["Success"])
				tasks = frappe.get_all("ToDo", filters={"description": CREATED_TODO}, pluck="name")
				self.assertEqual(len(tasks), 1)
				self.assertIn(
					("ToDo", tasks[0], write_hooks.OPERATOR_SUBJECT),
					[
						(row["reference_doctype"], row["reference_name"], row["operator_subject"])
						for row in self.audit_details()
					],
				)
				frappe.db.rollback(save_point="shared_row")

	def test_a_shared_row_keeps_the_link(self):
		self.add_flow("ToDo", {"description": CREATED_TODO})
		record = self.link_customer_request()
		self.change_contact()
		frappe.local.plt_support_link = None
		self.change_contact()
		self.drain()
		self.assertIn(
			("insert", record),
			[(row["action"], row["support_session"]) for row in self.audit_details("support_linked_write")],
		)

	def test_a_row_of_an_ended_session_does_not_stop_the_rows_after_it(self):
		self.add_flow("ToDo", {"description": CREATED_TODO})
		self.open_support_session()
		self.change_contact()
		job = self.queue_job(write_hooks.DRAIN_JOB)
		self.end_support_session()
		self.leave_support_session()
		ended = frappe.db.get_value(QUEUE, {"ref_name": self.contact}, "name")
		flow = self.add_flow("Role", {"role_name": CREATED_ROLE})
		frappe.db.set_value(QUEUE, ended, "attempt", 99)
		row = frappe.get_doc(
			{
				"doctype": QUEUE,
				"automation": flow,
				"ref_doctype": write_hooks.CUSTOMER_TYPE,
				"ref_name": self.contact,
				"status": "Pending",
				"triggered_by": "Administrator",
			}
		).insert()
		with patch.object(frappe.db, "commit"):
			self.run_as_worker(job)
		self.assertEqual(frappe.db.get_value(QUEUE, ended, "status"), "Failed")
		self.assertNotEqual(frappe.db.get_value(QUEUE, row.name, "status"), "Failed")
		self.assertTrue(frappe.db.exists("Role", CREATED_ROLE))
		self.assertFalse(frappe.db.exists("ToDo", {"description": CREATED_TODO}))

	def test_a_run_stops_writing_when_its_session_is_closed(self):
		self.open_support_session()
		frappe.local.plt_support_job = True
		frappe.local.plt_support_sid = write_hooks.SUPPORT_SID
		frappe.set_user("Administrator")
		impersonation.FrappeImpersonationSessionGateway().forget_closed_session(write_hooks.SUPPORT_SID)
		with self.assertRaises(frappe.PermissionError):
			self.insert("ToDo", description=CREATED_TODO)

	def test_a_run_that_waits_keeps_the_support_session(self):
		flow = self.add_flow(
			"Role",
			{},
			actions=[
				{"step_type": "Wait", "params": json.dumps({"value": 1, "unit": "Hours"})},
				{
					"action_type": "CreateDocument",
					"params": json.dumps({"doctype": "Role", "values": {"role_name": CREATED_ROLE}}),
				},
			],
		)
		self.open_support_session()
		self.change_contact()
		self.drain()
		self.leave_support_session()
		self.assertEqual(self.runs(flow), ["Waiting"])
		frappe.db.set_value(QUEUE, {"automation": flow}, "run_after", None)
		self.drain()
		self.assertFalse(frappe.db.exists("Role", CREATED_ROLE))

	def test_an_event_of_a_support_session_resumes_a_run_under_its_rules(self):
		event = "test.fictional.reply"
		validation = patch.object(events, "validate_event")
		validation.start()
		self.addCleanup(validation.stop)
		flow = self.add_flow(
			"Role",
			{},
			actions=[
				{
					"step_type": "WaitForEvent",
					"params": json.dumps(
						{
							"event_name": event,
							"correlation_key": "test-key",
							"timeout_value": 1,
							"timeout_unit": "Hours",
						}
					),
				},
				{
					"action_type": "CreateDocument",
					"params": json.dumps({"doctype": "Role", "values": {"role_name": CREATED_ROLE}}),
				},
			],
		)
		self.change_contact()
		self.drain()
		self.assertEqual(self.runs(flow), ["Waiting"])
		self.open_support_session()
		self.assertEqual(events.emit(event, correlation_key="test-key")["resumed"], 1)
		self.leave_support_session()
		self.drain()
		self.assertFalse(frappe.db.exists("Role", CREATED_ROLE))

	def test_a_job_of_an_automation_run_keeps_the_support_session(self):
		# An action can move its write to a job of the automation user.
		self.open_support_session()
		frappe.local.plt_support_sid = write_hooks.SUPPORT_SID
		frappe.set_user("Administrator")
		job = self.queue_job("frappe.model.delete_doc.delete_doc", doctype="Role", name="Newsletter Manager")
		self.assertEqual(job.meta[support_jobs.META_KEY], write_hooks.SUPPORT_RECORD)
		support_jobs.clear_state()
		with self.assertRaisesRegex(frappe.PermissionError, write_hooks.REFUSED):
			self.run_as_worker(job)

	def test_server_code_that_changes_the_user_keeps_the_write_rules(self):
		self.open_support_session()
		frappe.local.plt_support_sid = write_hooks.SUPPORT_SID
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(frappe.PermissionError, write_hooks.REFUSED):
			self.insert("Role", role_name=CREATED_ROLE)

	def test_a_job_queued_after_commit_keeps_the_user_of_the_run(self):
		# The commit follows later, when the shared job has its own user again.
		user = self.insert("User", email="automation@example.com", first_name=PREFIX, send_welcome_email=0)
		self.open_support_session()
		frappe.local.plt_support_job = True
		frappe.local.plt_support_sid = write_hooks.SUPPORT_SID
		frappe.set_user(user)
		callbacks = Mock()
		with patch.object(frappe.db, "after_commit", callbacks):
			frappe.enqueue("frappe.ping", enqueue_after_commit=True)
		self.leave_support_session()
		job = callbacks.add.call_args.args[0]()
		self.addCleanup(job.delete)
		self.assertEqual(job.kwargs["user"], user)
		self.run_as_worker(job)
		task = frappe.get_doc({"doctype": "ToDo", "description": CREATED_TODO})
		self.assertTrue(task.insert(ignore_permissions=True).name)

	def test_automation_of_a_linked_write_keeps_the_link(self):
		self.add_flow("ToDo", {"description": CREATED_TODO})
		record = self.link_customer_request()
		self.change_contact()
		frappe.local.plt_support_link = None
		self.drain()
		name = frappe.db.get_value("ToDo", {"description": CREATED_TODO}, "name")
		self.assertIn(
			("insert", name, record),
			[
				(row["action"], row["reference_name"], row["support_session"])
				for row in self.audit_details("support_linked_write")
			],
		)
		self.assertIsNone(frappe.local.plt_support_link)

	def test_a_caller_never_chooses_the_origin_of_a_row(self):
		flow = self.add_flow("ToDo", {"description": CREATED_TODO})
		fieldname = support_automation.FIELDS[support_jobs.LINK_META_KEY]
		row = frappe.get_doc({"doctype": QUEUE, "automation": flow, "status": "Pending", fieldname: "forged"})
		row.insert()
		self.assertFalse(row.get(fieldname))
