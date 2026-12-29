# SPDX-License-Identifier: MIT
"""Keep the support session of a request in the background jobs that the request starts (CC-P231).

Frappe starts a job with the user name only (`_execute_job` in `frappe/utils/background_jobs.py`).
The worker then sees a normal session of the customer, so the write rules and the audit rows of an
impersonation session did not run. Frappe itself moves a write to a job, for example a rename with
`enqueue`, or a list action that deletes more than 10 records.

- `install` wraps `get_queue`, the only place where `frappe.enqueue` opens a queue. A job that an
  impersonation session starts gets the name of its support record in the RQ job metadata. The
  session id is a login secret, so it never goes into the queue.
- `restore_support_session` is the first `before_job` hook. It puts the session id back, so
  `guard_write` and `record_write` work in the job as they do in the request.

The job starts with the session only while the session is open: its row, the consent of the user and
the consent on Press must all be valid. After the session ended, the job still runs, but every
document write is refused. Frappe repeats a job after a database deadlock as the same user, and this
hook checks the session again. A job that runs as another user than the customer writes nothing,
unless server code had already changed the user when it queued the job.

A customer's own write can name a support session with the header `X-Support-Session` (CW-P42). Its jobs
get the name of the support record in a second key, so `support_link` writes the audit rows of the job too.
The job is the customer's own work, so it runs also after the support session ended.
`SHARED_JOBS` do not carry the link. They do the work of all users (waiting automations, scheduled jobs),
so a link would name the operator for the writes of other people. Each waiting automation names its own
origin instead (`support_automation`). A deduplicated job that is already queued or running keeps the
metadata of the request that queued it.
"""

from typing import Any

import frappe

from platform_core.identity import impersonation, support_link, support_session

META_KEY = "plt_support_session_record"
LINK_META_KEY = "plt_support_link_record"
# Set when server code had changed the user before it queued the job. Only that user may run the job.
USER_META_KEY = "plt_support_job_user"
SHARED_JOBS = frozenset(
	{
		"frappe.automation_engine.drainer.drain",
		"frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job",
	}
)
# No record and no cache key has this name, so an ended session never finds a binding.
ENDED_SID = "support-session-ended"


def _support_record(gateway: impersonation.FrappeImpersonationSessionGateway) -> str | None:
	"""Return the support record of the current session, or None in a normal session."""
	binding = gateway.get_impersonation_binding(gateway.current_sid())
	if binding is None and gateway.current_impersonator() is None:
		# Server code changed the user with `frappe.set_user`, for example an automation run.
		kept_sid = gateway.kept_support_sid()
		if not kept_sid:
			return None
		binding = gateway.get_impersonation_binding(kept_sid)
	return ENDED_SID if binding is None else binding.support_session


def job_marks() -> dict[str, str]:
	"""Return the job metadata of the current session. It is empty in a normal session."""
	if getattr(frappe.local, "session", None) is None:
		return {}
	marks = {}
	record_name = _support_record(impersonation.FrappeImpersonationSessionGateway())
	if record_name is not None:
		marks[META_KEY] = record_name
	link = getattr(frappe.local, "plt_support_link", None)
	if link is not None:
		marks[LINK_META_KEY] = link.record_name
	return marks


def _changed_user() -> dict[str, str]:
	"""Name the user that server code selected in the support session, for example an automation user."""
	if impersonation.FrappeImpersonationSessionGateway().current_impersonator() is not None:
		return {}
	return {USER_META_KEY: frappe.session.user}


def _is_shared_job(queue_args: dict[str, Any]) -> bool:
	method = queue_args.get("method")
	if callable(method):
		method = f"{method.__module__}.{method.__qualname__}"
	return method in SHARED_JOBS


def _mark_jobs(queue: Any) -> Any:
	"""Add the support record to every job of this queue object, when a support session is behind it."""
	marks = job_marks()
	if not marks:
		return queue
	if META_KEY in marks:
		# Read the user now. Frappe can add the job after the commit, when the session is another one.
		marks.update(_changed_user())
	enqueue_call = queue.enqueue_call

	def enqueue_marked_call(*args: Any, **kwargs: Any) -> Any:
		queue_args = kwargs.get("kwargs") or {}
		meta = dict(marks)
		if _is_shared_job(queue_args):
			meta.pop(LINK_META_KEY, None)
		kwargs["meta"] = {**(kwargs.get("meta") or {}), **meta}
		return enqueue_call(*args, **kwargs)

	queue.enqueue_call = enqueue_marked_call
	return queue


def install(*_args: Any, **_kwargs: Any) -> None:
	"""Wrap Frappe's `get_queue`. Safe to call many times (before_request, before_job)."""
	from frappe.utils import background_jobs

	from platform_core.identity import support_automation

	support_automation.install()
	# A Frappe upgrade may rename the function. Then jobs would lose the session, so stop here.
	original = getattr(background_jobs, "get_queue", None)
	if original is None:
		raise RuntimeError("CC-P231 guard cannot find frappe.utils.background_jobs.get_queue")
	if getattr(original, "marks_support_jobs", False):
		return

	def get_queue(*args: Any, **kwargs: Any) -> Any:
		return _mark_jobs(original(*args, **kwargs))

	get_queue.marks_support_jobs = True
	background_jobs.get_queue = get_queue


def _press_confirms(binding: impersonation.ActiveImpersonationBinding) -> bool:
	"""Ask Press once per job, as every request of the session does. No answer is a refusal."""
	try:
		reply = impersonation._press_check_session(binding.session_key, binding.site)
	except Exception:
		return False
	expires_in = reply.get("expires_in")
	return reply.get("consent") == binding.press_consent and type(expires_in) is int and expires_in > 0


def open_binding(record_name: str) -> impersonation.ActiveImpersonationBinding | None:
	"""Return the binding of the support record while its session may still write."""
	# This checks the session row, the site, the end time and the consent of the user.
	if support_session.open_session_key(record_name) is None:
		return None
	gateway = impersonation.FrappeImpersonationSessionGateway()
	sid = frappe.cache.get_value(support_session.OPEN_PREFIX + record_name)
	binding = gateway.get_impersonation_binding(sid)
	if binding is None or gateway.is_revoked_sid(sid):
		return None
	record = gateway.get_support_session(record_name)
	if (record is not None and record.ended) or not _press_confirms(binding):
		return None
	return binding


def _restore_link(record_name: str) -> None:
	try:
		frappe.local.plt_support_link = support_link.stored_link(record_name)
	except frappe.PermissionError:
		# Frappe logs no error of a `before_job` hook, and nothing commits here, so defer the insert.
		frappe.log_error(
			title=frappe._("Support link of a background job is missing", context="platform_core.identity"),
			message=f"The job did not run. PLT Support Session: {record_name}",
			defer_insert=True,
		)
		raise


def clear_state() -> None:
	"""Make the current session a normal one: no support session and no link."""
	frappe.local.plt_support_sid = None
	frappe.local.plt_support_link = None
	frappe.local.plt_support_job = False
	if frappe.session.data.get("impersonated_by"):
		frappe.session.sid = frappe.session.user
		frappe.session.data["impersonated_by"] = None


def enter_support_session(binding: impersonation.ActiveImpersonationBinding | None) -> None:
	"""Continue the support session. Without an open binding, every write is refused."""
	# From here on the write rules also look whether the session was closed while the job runs.
	frappe.local.plt_support_job = True
	sid = ENDED_SID if binding is None else binding.sid
	frappe.local.plt_support_sid = sid
	frappe.session.sid = sid
	frappe.session.data["impersonated_by"] = ENDED_SID if binding is None else binding.impersonated_by


def restore_support_session(*_args: Any, **_kwargs: Any) -> None:
	"""`before_job` hook: give the job the support session of the request that started it."""
	import rq

	install()
	job = rq.get_current_job()
	if job is None:
		return
	linked_record = job.meta.get(LINK_META_KEY)
	if linked_record:
		_restore_link(linked_record)
	record_name = job.meta.get(META_KEY)
	if not record_name:
		return
	binding = open_binding(record_name)
	if binding is not None and frappe.session.user != (job.meta.get(USER_META_KEY) or binding.target_user):
		binding = None
	enter_support_session(binding)
