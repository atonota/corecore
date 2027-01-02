# SPDX-License-Identifier: MIT
"""FLOW-09: a record change of a module becomes one module event for its automation rules.

A module names the event of its own record type in its hooks.py, for example
`module_record_events = {"Flow Note": "note_changed"}`. Rules listen with the existing
`module_event_listeners` hook, for example `{"flow_09.note_changed": "rules.on_note_changed"}`.

- The core publishes the event from the Frappe `on_change` doc event, after the save.
- One record publishes at most one event per transaction, so a second save runs no second rule.
- The event reaches the rules only after the commit. A rollback drops it.
- A record that no longer exists after the commit runs no rule. A deletion is not a record change.
- The core commits after each rule. When a rule fails, the core rolls it back and keeps the error log.
- While a rule runs, the records it changes publish no event, so a rule starts no loop.
  This covers the process of the rule only. A rule that queues a job guards the job itself.
- The payload names the record and its company only. A rule reads field values with its own permissions.
  It runs as the session user and calls `check_permission` itself.
- After the rules, `raven_events.forward` posts the event to its Raven channel, if one is set (CC-P753).
"""

from functools import partial

import frappe
from frappe import _
from frappe.utils import CallbackManager

from platform_core import subscription
from platform_core.sdk import raven_events
from platform_core.shell.app_modules import (
	ALWAYS_OPEN,
	EVENT_NAME,
	ModuleEvent,
	ModuleEventBus,
	_endpoints_open,
	closed_modules,
)

RECORD_EVENTS_HOOK = "module_record_events"
PENDING_FLAG = "module_record_events_pending"
RUNNING_FLAG = "in_module_automation"


def _event_name(app: str, doctype: str) -> str | None:
	"""Return the event name module `app` declares for its own record type, or None."""
	declared = frappe.get_hooks(RECORD_EVENTS_HOOK, app_name=app)
	name = declared.get(doctype) if isinstance(declared, dict) else None
	if isinstance(name, list):
		# Frappe merges hook values into lists. The last declaration wins.
		name = name[-1] if name else None
	return name if isinstance(name, str) else None


def _settle(title: str, step, *args):
	"""Run one step and commit it. On an error undo the step, then keep its error log.

	The user transaction is already committed, so no later code commits these writes.
	"""
	try:
		answer = step(*args)
		frappe.db.commit()
		return answer
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=title)
		frappe.db.commit()
		return None


def _deliver(event: ModuleEvent) -> None:
	"""Give the event to each rule in its own transaction, if the record still exists."""
	bus = ModuleEventBus(frappe.db)
	failed = _("Module event listener failed: {0}", context="platform_core.shell").format(event.key)
	quota_failed = _("Module event quota failed: {0}", context="platform_core.shell").format(event.key)
	# A savepoint rollback or a deletion can remove the record before the commit.
	if not _settle(failed, frappe.db.exists, event.payload["doctype"], event.payload["name"]):
		return
	_settle(quota_failed, subscription.record_module_event, event)
	for listener in _settle(failed, bus.listeners, event) or ():
		_settle(failed, listener, event)
	channel_failed = _("Module event channel failed: {0}", context="platform_core.shell").format(event.key)
	_settle(channel_failed, raven_events.forward, event)


def _run_rules() -> None:
	"""Hand the committed events to their rules. Changes made by the rules publish no new event."""
	flags, db = frappe.flags, frappe.db
	events = flags.pop(PENDING_FLAG, None) or {}
	previous = flags.get(RUNNING_FLAG)
	# A rule commits and rolls back. The callbacks the user transaction still has in its queue
	# wait outside, so a rollback does not drop them and they do not run under the flag.
	waiting, db.after_commit = db.after_commit, CallbackManager()
	flags[RUNNING_FLAG] = True
	try:
		for event in events.values():
			_deliver(event)
	finally:
		flags[RUNNING_FLAG] = previous
		db.after_commit = waiting


def _pending_events() -> dict:
	"""Return the events of the open transaction. The first event adds the only commit callback."""
	flags, db = frappe.flags, frappe.db
	if flags.get(PENDING_FLAG) is None:
		flags[PENDING_FLAG] = {}
		drop = partial(flags.pop, PENDING_FLAG, None)
		db.after_rollback.add(drop)
		# A commit empties `after_rollback` first. Add it again, because a callback that runs
		# before `_run_rules` may roll back and remove `_run_rules` from the queue.
		db.before_commit.add(partial(db.after_rollback.add, drop))
		db.after_commit.add(_run_rules)
	return flags[PENDING_FLAG]


def publish_record_change(doc, method=None) -> None:
	"""doc_events `on_change` hook: queue the module event of the saved record once."""
	flags = frappe.flags
	if flags.get(RUNNING_FLAG) or flags.in_install or flags.in_migrate or flags.in_patch:
		return
	try:
		app = frappe.get_doctype_app(doc.doctype)
	except (KeyError, frappe.DoesNotExistError):
		return
	if app in ALWAYS_OPEN:
		return
	# Most record types declare no event, so this check comes before the subscription check.
	name = _event_name(app, doc.doctype)
	if not name or app in closed_modules() or not _endpoints_open(app):
		return
	if not EVENT_NAME.fullmatch(name):
		# A wrong declaration must not stop the user from saving the record.
		title = _("The event name is not valid.", context="platform_core.shell")
		frappe.log_error(title=title, message=f"{app}: {doc.doctype}: {name}")
		return
	payload = {"doctype": doc.doctype, "name": doc.name}
	if doc.get("company"):
		payload["company"] = doc.get("company")
	_pending_events().setdefault((app, name, doc.doctype, doc.name), ModuleEvent(app, name, payload))
