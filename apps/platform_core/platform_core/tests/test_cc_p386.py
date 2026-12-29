# SPDX-License-Identifier: MIT
"""CC-P386 acceptance tests: a support ticket past its Helpdesk SLA time goes to the escalation contact.

Each test opens an isolated "cc-p386" trial site with Helpdesk installed (the CC-P385 trial) and
fictional users. A stand-in of Helpdesk v16.4.0 writes the SLA deadline (`response_by`) on the
ticket, as `HD Service Level Agreement.apply` does. The test moves the site clock forward and
starts the check from the product entries: the `escalate_overdue_tickets` HTTP command and the
`HD Ticket` `on_update` document event registered in `hooks.py`. Frappe's assignment and
notification calls are stand-ins of Frappe 16.68.0 `assign_to._add` and
`enqueue_create_notification`.

- CC-P386-A: The response time runs out. The ticket goes to the escalation contact. One notification goes.
- CC-P386-B: The team answers in time. The ticket is not escalated.
- CC-P386-C: The check runs twice. The second run sends no notification.
- CC-P386-D: One ticket fails. Its half-written rows are undone, the other tickets are escalated, and
  the response names the failed ticket. The next run tries it again and sends one notification.
"""

from __future__ import annotations

import ast
import importlib
import sys
import types
import unittest
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from platform_core.tests import test_cc_p234 as support_harness
from platform_core.tests.test_cc_p385 import HelpdeskTicketStandIn, open_cc_p385_trial

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
CUSTOMER = "ayse@cc-p315.example.test"
SUPPORT_LEAD = "lead@cc-p386.example.test"
MANAGER = "manager@cc-p386.example.test"
SLA_NAME = "Corecore Standard"
OPENED_AT = datetime(2026, 12, 28, 8, 30, tzinfo=UTC)
RESPONSE_HOURS = 4


def hooked_function(doctype: str, event: str):
	"""Resolve the function that `hooks.py` registers for `doctype` and `event` in `doc_events`."""
	hooks = ast.parse((PACKAGE_ROOT / "hooks.py").read_text(encoding="utf-8"))
	for node in hooks.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets
		):
			paths = ast.literal_eval(node.value).get(doctype, {}).get(event, [])
			paths = [paths] if isinstance(paths, str) else paths
			if len(paths) != 1:
				raise AssertionError(f"Expected one {doctype} {event} hook, found {paths}")
			module_path, function_name = paths[0].rsplit(".", 1)
			return getattr(importlib.import_module(module_path), function_name)
	raise AssertionError("hooks.py has no doc_events")


class CommitQueueStandIn(list):
	"""`frappe.db.after_commit` of Frappe 16.68.0, which queues a notification only after the commit."""

	def truncate(self, length: int) -> None:
		del self[length:]


class QueryDeadlockError(Exception):
	"""Stands in for `frappe.QueryDeadlockError`."""


class FrappeAssignmentStandIn:
	"""`ToDo` and `Notification Log` writes of Frappe 16.68.0 `assign_to._add` and notifications."""

	def __init__(self) -> None:
		self.todos: list[dict[str, str]] = []
		self.notifications: list[dict[str, str]] = []
		self.comments: list[dict[str, str]] = []
		self.savepoints: dict[str, tuple[list, list]] = {}
		self.committed: tuple[list, list] = ([], [])
		self.after_commit = CommitQueueStandIn()
		self.error_logs: list[dict[str, object]] = []

	def add(self, args):
		for user in args["assign_to"]:
			if self.open_todos(args["name"], user):
				continue
			todo = {
				"allocated_to": user,
				"reference_type": args["doctype"],
				"reference_name": args["name"],
				"description": args["description"],
				"assigned_by": args.get("assigned_by") or "",
				"status": "Open",
			}
			self.todos.append(todo)
			# Frappe skips the notification only for a self-assignment.
			if todo["assigned_by"] != user:
				self.enqueue_create_notification(
					user,
					{
						"type": "Assignment",
						"document_type": args["doctype"],
						"document_name": args["name"],
						"subject": args["description"],
					},
				)

	def savepoint(self, save_point: str) -> None:
		self.savepoints[save_point] = (list(self.todos), list(self.comments))

	def rollback(self, *, save_point: str | None = None) -> None:
		"""A savepoint rollback undoes rows only. A full rollback also drops the queued notifications."""
		if save_point is None:
			self.todos, self.comments = list(self.committed[0]), list(self.committed[1])
			self.after_commit.clear()
			self.savepoints.clear()
			return
		self.todos, self.comments = self.savepoints[save_point]

	def release_savepoint(self, save_point: str) -> None:
		del self.savepoints[save_point]

	def commit(self) -> None:
		self.committed = (list(self.todos), list(self.comments))
		self.notifications.extend(self.after_commit)
		self.after_commit.clear()

	def deadlock(self, error: type[Exception]) -> None:
		"""MariaDB drops the whole transaction and its savepoints. Frappe's queue stays until a rollback."""
		self.todos, self.comments = list(self.committed[0]), list(self.committed[1])
		self.savepoints.clear()
		raise error("Record has changed since last read")

	def open_todos(self, ticket: str, user: str) -> list[dict[str, str]]:
		return [
			todo
			for todo in self.todos
			if todo["reference_name"] == ticket and todo["allocated_to"] == user and todo["status"] == "Open"
		]

	def enqueue_create_notification(self, users, doc) -> None:
		for user in [users] if isinstance(users, str) else users:
			self.after_commit.append({"for_user": user, **doc})


@contextmanager
def open_cc_p386_trial():
	"""Open the isolated `cc-p386` trial site with Helpdesk, an SLA contact and a movable clock."""
	with open_cc_p385_trial() as trial, ExitStack() as stack:
		frappe_runtime = trial.frappe_runtime
		helpdesk = trial.helpdesk_records
		frappe_records = FrappeAssignmentStandIn()
		roles = {CUSTOMER: ["Customer"], MANAGER: ["Agent Manager"], SUPPORT_LEAD: ["Agent"]}
		original_get_all = frappe_runtime.get_all
		original_exists = frappe_runtime.db.exists
		original_get_value = frappe_runtime.db.get_value

		def get_all(doctype: str, filters=None, fields=None, **kwargs):
			if doctype == "HD Ticket":
				rows = [
					ticket
					for ticket in helpdesk.tickets.values()
					if getattr(ticket, "status_category", None) == filters["status_category"]
					and getattr(ticket, "sla", None)
				]
				return [frappe_runtime._dict({key: getattr(row, key, None) for key in fields}) for row in rows]
			if doctype == "ToDo":
				return frappe_records.open_todos(filters["reference_name"], filters["allocated_to"])
			return original_get_all(doctype, filters=filters, fields=fields, **kwargs)

		def exists(doctype, filters=None):
			if doctype == "Comment":
				prefix = filters["content"][1].rstrip("%")
				return any(
					comment["reference_name"] == filters["reference_name"]
					and comment["comment_type"] == filters["comment_type"]
					and comment["content"].startswith(prefix)
					for comment in frappe_records.comments
				)
			return original_exists(doctype, filters)

		def get_value(doctype, filters=None, fieldname=None, **kwargs):
			if doctype == "HD Ticket":
				row = helpdesk.tickets.get(filters)
				if isinstance(fieldname, list):
					trial.before_lock(filters)
					return row and frappe_runtime._dict({key: getattr(row, key, None) for key in fieldname})
				return filters if row else None
			return original_get_value(doctype, filters, fieldname, **kwargs)

		frappe_utils = importlib.import_module("frappe.utils")
		# Helpdesk keeps SLA times in the site's system time zone (Europe/London, UTC in December).
		stack.enter_context(
			patch.object(
				frappe_utils, "now_datetime", lambda: trial.clock.now().replace(tzinfo=None), create=True
			)
		)
		stack.enter_context(
			patch.dict(
				sys.modules,
				{
					"frappe.desk.form.assign_to": types.SimpleNamespace(add=frappe_records.add),
					"frappe.desk.doctype.notification_log.notification_log": types.SimpleNamespace(
						enqueue_create_notification=frappe_records.enqueue_create_notification
					),
				},
			)
		)
		def add_comment(ticket, comment_type="Comment", text=None, **_unused):
			# Frappe 16.68.0 `Document.add_comment` inserts a `Comment` on the document.
			frappe_records.comments.append(
				{"reference_name": ticket.name, "comment_type": comment_type, "content": text or comment_type}
			)

		ticket_writers = {MANAGER}
		original_has_permission = frappe_runtime.has_permission

		def has_permission(doctype, ptype="read", doc=None, user=None):
			# Helpdesk gives this site's Agent Manager write access to every ticket.
			if doctype == "HD Ticket" and doc is None and user in ticket_writers:
				return True
			return original_has_permission(doctype, ptype, doc, user)

		stack.enter_context(patch.object(frappe_runtime, "has_permission", has_permission, create=True))
		stack.enter_context(patch.object(HelpdeskTicketStandIn, "add_comment", add_comment, create=True))
		stack.enter_context(patch.object(frappe_runtime, "get_all", get_all, create=True))
		stack.enter_context(patch.object(frappe_runtime.db, "exists", exists))
		stack.enter_context(patch.object(frappe_runtime.db, "get_value", get_value))
		for name in ("savepoint", "rollback", "release_savepoint", "commit", "after_commit"):
			stack.enter_context(
				patch.object(frappe_runtime.db, name, getattr(frappe_records, name), create=True)
			)
		stack.enter_context(patch.object(frappe_runtime, "clear_messages", lambda: None, create=True))
		stack.enter_context(
			patch.object(frappe_runtime, "QueryDeadlockError", QueryDeadlockError, create=True)
		)
		stack.enter_context(
			patch.object(
				frappe_runtime, "log_error", lambda **error: frappe_records.error_logs.append(error), create=True
			)
		)
		stack.enter_context(
			patch.object(frappe_runtime, "get_roles", lambda user=None: roles.get(user, []), create=True)
		)
		stack.enter_context(
			patch.dict(frappe_runtime.conf, {"support_sla_escalation_contacts": {SLA_NAME: SUPPORT_LEAD}})
		)
		trial.before_lock = lambda _ticket: None
		trial.frappe_records = frappe_records
		trial.escalation_roles = roles
		yield trial


class TestCcP386SlaEscalation(unittest.TestCase):
	"""Verify CC-P386-A, CC-P386-B and CC-P386-C from the product entries."""

	def open_ticket_with_sla(self, trial):
		body = {"subject": "Fatura PDF acilmiyor", "description": "Aralik faturasi bos sayfa gosteriyor."}
		trial.switch_request(user=CUSTOMER, moment=OPENED_AT, idempotency_key=str(uuid4()), payload=body)
		created = trial.support_api.create_ticket(**body)
		ticket = trial.helpdesk_records.tickets[created["name"]]
		# Helpdesk v16.4.0 `HD Service Level Agreement.apply` writes these fields on the ticket.
		opened = OPENED_AT.replace(tzinfo=None)
		ticket.sla = SLA_NAME
		ticket.status_category = "Open"
		ticket.agreement_status = "First Response Due"
		ticket.service_level_agreement_creation = opened
		ticket.response_by = opened + timedelta(hours=RESPONSE_HOURS)
		ticket.first_responded_on = None
		ticket.resolution_by = None
		ticket.resolution_date = None
		ticket.on_hold_since = None
		return ticket

	def run_check(self, trial, *, user: str = MANAGER):
		trial.switch_request(user=user, payload={})
		return trial.support_api.escalate_overdue_tickets()

	def test_cc_p386_a_ticket_past_response_time_goes_to_the_escalation_contact(self):
		with open_cc_p386_trial() as trial:
			ticket = self.open_ticket_with_sla(trial)

			# Before the deadline nothing happens.
			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS - 1))
			self.assertEqual(self.run_check(trial)["escalated"], [])

			# A customer cannot start the check.
			with self.assertRaises(support_harness.sys.modules["frappe"].PermissionError):
				self.run_check(trial, user=CUSTOMER)

			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS, minutes=1))
			summary = self.run_check(trial)

			self.assertEqual(summary["escalated"], [ticket.name])
			todos = trial.frappe_records.todos
			self.assertEqual([(todo["allocated_to"], todo["reference_name"]) for todo in todos], [(SUPPORT_LEAD, ticket.name)])
			self.assertEqual(len(trial.frappe_records.notifications), 1)
			notification = trial.frappe_records.notifications[0]
			self.assertEqual(notification["for_user"], SUPPORT_LEAD)
			self.assertEqual(notification["document_name"], ticket.name)
			self.assertIn("response", notification["subject"])

	def test_cc_p386_a_ticket_save_after_deadline_escalates_through_the_document_event(self):
		with open_cc_p386_trial() as trial:
			ticket = self.open_ticket_with_sla(trial)
			on_update = hooked_function("HD Ticket", "on_update")

			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS, minutes=5))
			on_update(ticket, "on_update")
			trial.frappe_records.commit()

			self.assertEqual([todo["allocated_to"] for todo in trial.frappe_records.todos], [SUPPORT_LEAD])
			self.assertEqual([note["for_user"] for note in trial.frappe_records.notifications], [SUPPORT_LEAD])

	def test_cc_p386_b_ticket_answered_in_time_is_not_escalated(self):
		with open_cc_p386_trial() as trial:
			ticket = self.open_ticket_with_sla(trial)
			# The team answers before the deadline. Helpdesk stamps `first_responded_on`.
			ticket.first_responded_on = (OPENED_AT + timedelta(hours=1)).replace(tzinfo=None)
			ticket.agreement_status = "Fulfilled"

			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS * 3))
			summary = self.run_check(trial)
			hooked_function("HD Ticket", "on_update")(ticket, "on_update")
			trial.frappe_records.commit()

			self.assertEqual(summary["checked"], 1)
			self.assertEqual(summary["escalated"], [])
			self.assertEqual(trial.frappe_records.todos, [])
			self.assertEqual(trial.frappe_records.notifications, [])

	def test_cc_p386_c_second_check_sends_no_second_notification(self):
		with open_cc_p386_trial() as trial:
			ticket = self.open_ticket_with_sla(trial)
			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS, minutes=1))

			first = self.run_check(trial)
			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS + 2))
			second = self.run_check(trial)
			hooked_function("HD Ticket", "on_update")(ticket, "on_update")
			trial.frappe_records.commit()

			self.assertEqual(first["escalated"], [ticket.name])
			self.assertEqual(second["escalated"], [])
			self.assertEqual(second["already_escalated"], [ticket.name])
			self.assertEqual(len(trial.frappe_records.notifications), 1)
			self.assertEqual(len(trial.frappe_records.todos), 1)
			self.assertEqual(len(trial.frappe_records.comments), 1)

	def test_cc_p386_c_existing_assignment_still_gets_exactly_one_notification(self):
		with open_cc_p386_trial() as trial:
			ticket = self.open_ticket_with_sla(trial)
			# The lead already works on the ticket. Frappe would send no assignment notification.
			trial.frappe_records.todos.append(
				{"allocated_to": SUPPORT_LEAD, "reference_type": "HD Ticket", "reference_name": ticket.name,
				 "description": "", "assigned_by": SUPPORT_LEAD, "status": "Open"}
			)
			trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS, minutes=1))

			self.run_check(trial)
			self.run_check(trial)

			self.assertEqual([note["for_user"] for note in trial.frappe_records.notifications], [SUPPORT_LEAD])
			self.assertEqual(trial.frappe_records.notifications[0]["type"], "Alert")

	def open_overdue_tickets(self, trial, count: int) -> list[str]:
		names = [self.open_ticket_with_sla(trial).name for _ticket in range(count)]
		trial.clock.set_moment(OPENED_AT + timedelta(hours=RESPONSE_HOURS, minutes=1))
		return names

	@contextmanager
	def failing_write(self, trial, method: str, ticket: str, *, fail=None, times: int = 99):
		"""Let the write `method` of `ticket` fail, after the write itself was done."""
		target = HelpdeskTicketStandIn if method == "add_comment" else sys.modules["frappe.desk.form.assign_to"]
		original = getattr(target, method)
		left = [times]

		def refuse():
			raise RuntimeError("write refused")

		def write(*args, **kwargs):
			original(*args, **kwargs)
			name = args[0].name if method == "add_comment" else args[0]["name"]
			if name == ticket and left[0] > 0:
				left[0] -= 1
				(fail or refuse)()

		with patch.object(target, method, write):
			yield

	def assert_only_one_failed(self, trial, summary, first: str, broken: str, last: str) -> None:
		records = trial.frappe_records
		self.assertEqual(summary["checked"], 3)
		self.assertEqual(summary["escalated"], [first, last])
		self.assertEqual(summary["failed"], [broken])
		for rows, field in (
			(records.committed[0], "reference_name"),
			(records.committed[1], "reference_name"),
			(records.notifications, "document_name"),
		):
			self.assertEqual([row[field] for row in rows], [first, last])
		self.assertEqual([error["reference_name"] for error in records.error_logs], [broken])

		# The next run takes only the failed ticket, and each contact hears of a ticket once.
		again = self.run_check(trial)
		self.assertEqual(again["escalated"], [broken])
		self.assertEqual(again["already_escalated"], [first, last])
		self.assertEqual(again["failed"], [])
		self.assertEqual([note["document_name"] for note in records.notifications], [first, last, broken])

	def test_cc_p386_d_one_failed_ticket_does_not_stop_the_others(self):
		for method in ("add_comment", "add"):
			with self.subTest(failing=method), open_cc_p386_trial() as trial:
				first, broken, last = self.open_overdue_tickets(trial, 3)
				with self.failing_write(trial, method, broken):
					summary = self.run_check(trial)
				self.assert_only_one_failed(trial, summary, first, broken, last)

	def test_cc_p386_d_deadlock_costs_one_ticket_only(self):
		with open_cc_p386_trial() as trial:
			first, broken, last = self.open_overdue_tickets(trial, 3)
			fail = lambda: trial.frappe_records.deadlock(QueryDeadlockError)  # noqa: E731
			with self.failing_write(trial, "add", broken, fail=fail):
				summary = self.run_check(trial)
			self.assert_only_one_failed(trial, summary, first, broken, last)

	def test_cc_p386_d_ticket_is_escalated_when_the_second_attempt_works(self):
		with open_cc_p386_trial() as trial:
			first, broken = self.open_overdue_tickets(trial, 2)
			records = trial.frappe_records
			fail = lambda: records.deadlock(QueryDeadlockError)  # noqa: E731
			with self.failing_write(trial, "add", broken, fail=fail, times=1):
				summary = self.run_check(trial)
			self.assertEqual((summary["escalated"], summary["failed"]), ([first, broken], []))
			self.assertEqual([note["document_name"] for note in records.notifications], [first, broken])
			self.assertEqual(records.error_logs, [])

	def test_cc_p386_d_ticket_answered_during_the_run_is_not_escalated(self):
		"""The team answers after the run listed the tickets, or while the first attempt is refused."""
		for refused in (False, True):
			with self.subTest(first_attempt_refused=refused), open_cc_p386_trial() as trial:
				first, answered = self.open_overdue_tickets(trial, 2)
				records = trial.frappe_records

				def answer(name, answered=answered, refused=refused, trial=trial, records=records):
					ticket = trial.helpdesk_records.tickets[name]
					if name == answered and ticket.first_responded_on is None:
						ticket.first_responded_on = trial.clock.now().replace(tzinfo=None)
						if refused:
							records.deadlock(QueryDeadlockError)

				trial.before_lock = answer
				summary = self.run_check(trial)

				self.assertEqual((summary["escalated"], summary["failed"]), ([first], []))
				self.assertEqual([todo["reference_name"] for todo in records.todos], [first])
				self.assertEqual([note["document_name"] for note in records.notifications], [first])

	def test_cc_p386_d_unreadable_ticket_or_contact_does_not_stop_the_others(self):
		for label in ("date", "contact"):
			with self.subTest(failing=label), open_cc_p386_trial() as trial:
				service = trial.support_api.support_escalation
				owner, attribute, name_of = {
					"date": (service, "record_from_ticket", lambda ticket: ticket.name),
					"contact": (service.SupportEscalationService, "check_ticket", lambda _self, ticket: ticket.name),
				}[label]
				first, broken, last = self.open_overdue_tickets(trial, 3)
				original = getattr(owner, attribute)

				def read(*args, original=original, name_of=name_of, broken=broken):
					if name_of(*args) == broken:
						raise ValueError("unreadable")
					return original(*args)

				with patch.object(owner, attribute, read):
					summary = self.run_check(trial)
				self.assert_only_one_failed(trial, summary, first, broken, last)

	def test_cc_p386_d_failed_escalation_on_ticket_save_leaves_no_half_written_rows(self):
		for method in ("add_comment", "add"):
			with self.subTest(failing=method), open_cc_p386_trial() as trial:
				(broken,) = self.open_overdue_tickets(trial, 1)
				ticket = trial.helpdesk_records.tickets[broken]
				on_update = hooked_function("HD Ticket", "on_update")
				records = trial.frappe_records

				with self.failing_write(trial, method, broken):
					on_update(ticket, "on_update")
				records.commit()
				self.assertEqual((records.todos, records.comments, records.notifications), ([], [], []))

				on_update(ticket, "on_update")
				records.commit()
				self.assertEqual(len(records.notifications), 1)

	def test_cc_p386_d_lost_ticket_save_is_not_hidden(self):
		"""A deadlock drops the save of the ticket too, so the person who saved it must see an error."""
		with open_cc_p386_trial() as trial:
			(broken,) = self.open_overdue_tickets(trial, 1)
			ticket = trial.helpdesk_records.tickets[broken]
			on_update = hooked_function("HD Ticket", "on_update")
			fail = lambda: trial.frappe_records.deadlock(QueryDeadlockError)  # noqa: E731
			with (
				self.failing_write(trial, "add", broken, fail=fail),
				self.assertRaises(on_update.__globals__["TransactionLostError"]),
			):
				on_update(ticket, "on_update")


if __name__ == "__main__":
	unittest.main()
