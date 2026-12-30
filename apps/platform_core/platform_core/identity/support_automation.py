# SPDX-License-Identifier: MIT
"""Keep the support session of a change in the `Automation Flow` runs that the change starts (CC-P231).

Frappe writes one row in `Automation Trigger Queue` for each trigger. One shared job runs the rows of all
users later. So the job metadata of `support_jobs` cannot name the origin of a run. Each row names it:

- `install` marks a new row, a row that a second trigger reuses, and a waiting run that an event resumes.
  Frappe keeps one row for all changes of a record that wait for the same flow. Its run reads the values
  of the support session too, so the stricter rules win: the row stays marked, whoever changes it next.
- The run of a row starts with the marks of that row only, whatever session runs the job.

The write rules and the audit rows then work in the run as they do in the request. The runner changes the
user with `frappe.set_user`, so `impersonation` also looks at the session id that this module keeps.
A run that starts after the support session ended writes nothing, as every other job of the session.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import frappe

from platform_core.identity import support_jobs, support_link, support_session

QUEUE = "Automation Trigger Queue"
# The two marks of `support_jobs`, stored on the queue row.
FIELDS = {
	support_jobs.META_KEY: "custom_plt_support_session",
	support_jobs.LINK_META_KEY: "custom_plt_support_link",
}
LABELS = {
	support_jobs.META_KEY: ("Support Session", "Support session whose change started this run."),
	support_jobs.LINK_META_KEY: ("Support Link", "Support session that the customer's request named."),
}
STATE = ("plt_support_sid", "plt_support_link", "plt_support_job")


def ensure_fields() -> None:
	"""Create the two missing fields. Runs after install and after each migrate."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	if not frappe.db.exists("DocType", QUEUE):
		return
	for mark, fieldname in FIELDS.items():
		label, description = LABELS[mark]
		create_custom_field(
			QUEUE,
			{
				"fieldname": fieldname,
				"label": label,
				"fieldtype": "Data",
				"length": 140,
				"read_only": 1,
				"no_copy": 1,
				"print_hide": 1,
				"translatable": 0,
				"set_only_once": 1,
				"description": description,
			},
		)


def _row_marks() -> dict[str, str | None]:
	"""Return the two field values for a row that the current session queues."""
	marks = support_jobs.job_marks()
	if marks and not _has_fields():
		# The site is not migrated yet, so the row could not name the session.
		support_session.deny()
	return {fieldname: marks.get(mark) for mark, fieldname in FIELDS.items()}


def _has_fields() -> bool:
	meta = frappe.get_meta(QUEUE)
	return all(meta.has_field(fieldname) for fieldname in FIELDS.values())


def _add_marks(name: str, marks: dict[str, str | None]) -> None:
	"""Mark a waiting row that one more change shares. A change outside support never clears a mark."""
	given = {fieldname: record for fieldname, record in marks.items() if record}
	if given:
		frappe.db.set_value(QUEUE, name, given, update_modified=False)


@contextmanager
def _origin_of(name: str) -> Iterator[None]:
	"""Give the run the support session of its own row, and no other."""
	session = frappe.local.session
	kept_state = {field: getattr(frappe.local, field, None) for field in STATE}
	kept_sid, kept_impersonator = session.sid, session.data.get("impersonated_by")
	marks = frappe.db.get_value(QUEUE, name, list(FIELDS.values()), as_dict=True) if _has_fields() else None
	marks = marks or {}
	try:
		support_jobs.clear_state()
		linked_record = marks.get(FIELDS[support_jobs.LINK_META_KEY])
		if linked_record:
			frappe.local.plt_support_link = support_link.stored_link(linked_record)
		support_record = marks.get(FIELDS[support_jobs.META_KEY])
		if support_record:
			support_jobs.enter_support_session(support_jobs.open_binding(support_record))
		yield
	finally:
		for field, state in kept_state.items():
			setattr(frappe.local, field, state)
		frappe.local.session.sid = kept_sid
		if kept_impersonator is None:
			frappe.local.session.data.pop("impersonated_by", None)
		else:
			frappe.local.session.data["impersonated_by"] = kept_impersonator


def install() -> None:
	"""Wrap the four places of Frappe's engine that write or run a queue row. Safe to call many times."""
	try:
		from frappe.automation.doctype.automation_trigger_queue import automation_trigger_queue
		from frappe.automation_engine import dispatch, events, runner
	except ModuleNotFoundError:
		# Frappe added the engine in version 16. An older one has no automation to guard.
		return
	if getattr(runner.execute_automation, "keeps_support_session", False):
		return
	# A Frappe upgrade may rename a function. Then a run would lose the session, so an error here is right.
	touch_row = dispatch._touch_row
	claim_subscription = events._claim_subscription
	execute_automation = runner.execute_automation
	queue_row = automation_trigger_queue.AutomationTriggerQueue
	before_insert = getattr(queue_row, "before_insert", None)

	def mark_new_row(row: Any) -> None:
		if before_insert is not None:
			before_insert(row)
		row.update(_row_marks())

	def touch_marked_row(row: Any, *args: Any, **kwargs: Any) -> Any:
		marks = _row_marks()
		name = touch_row(row, *args, **kwargs)
		_add_marks(row.name, marks)
		return name

	def claim_marked_subscription(name: str, *args: Any, **kwargs: Any) -> int:
		marks = _row_marks()
		resumed = claim_subscription(name, *args, **kwargs)
		if resumed:
			_add_marks(frappe.db.get_value(events.SUBSCRIPTION, name, "resume_queue"), marks)
		return resumed

	def execute_marked_automation(queue_name: str) -> Any:
		with _origin_of(queue_name):
			return execute_automation(queue_name)

	execute_marked_automation.keeps_support_session = True
	queue_row.before_insert = mark_new_row
	dispatch._touch_row = touch_marked_row
	events._claim_subscription = claim_marked_subscription
	runner.execute_automation = execute_marked_automation
