# SPDX-License-Identifier: MIT
"""FLOW-09: a record change of a module becomes one module event for its automation rules.

A module names the event of its own record type in its hooks.py, for example
`module_record_events = {"Flow Note": "note_changed"}`. Rules listen with the existing
`module_event_listeners` hook, for example `{"flow_09.note_changed": "rules.on_note_changed"}`.

- The core publishes the event from the Frappe `on_change` doc event, after the save.
- One record publishes at most one event per transaction, so a second save runs no second rule.
- The event reaches the rules only after the commit. A rollback drops it.
- While a rule runs, the records it changes publish no event, so a rule starts no loop.
- The payload names the record and its company only. A rule reads field values with its own permissions.
"""

from functools import partial

import frappe

from platform_core.shell.app_modules import ALWAYS_OPEN, ModuleEvent, ModuleEventBus, closed_modules, _endpoints_open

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


def _run_rules(pending: set, key: tuple, event: ModuleEvent) -> None:
	"""Hand the committed event to its rules. Changes made by the rules publish no new event."""
	pending.discard(key)
	previous = frappe.flags.get(RUNNING_FLAG)
	frappe.flags[RUNNING_FLAG] = True
	try:
		ModuleEventBus(frappe.db).deliver(event)
	finally:
		frappe.flags[RUNNING_FLAG] = previous


def publish_record_change(doc, method=None) -> None:
	"""doc_events `on_change` hook: queue the module event of the saved record once."""
	flags = frappe.flags
	if flags.get(RUNNING_FLAG) or flags.in_install or flags.in_migrate or flags.in_patch:
		return
	try:
		app = frappe.get_doctype_app(doc.doctype)
	except (KeyError, frappe.DoesNotExistError):
		return
	if app in ALWAYS_OPEN or app in closed_modules() or not _endpoints_open(app):
		return
	name = _event_name(app, doc.doctype)
	if not name:
		return
	key = (app, name, doc.doctype, doc.name)
	pending = flags.get(PENDING_FLAG)
	if pending is None:
		pending = flags[PENDING_FLAG] = set()
	if key in pending:
		return
	payload = {"doctype": doc.doctype, "name": doc.name}
	if doc.get("company"):
		payload["company"] = doc.get("company")
	event = ModuleEvent(app, name, payload)
	pending.add(key)
	frappe.db.after_rollback.add(partial(pending.discard, key))
	frappe.db.after_commit.add(partial(_run_rules, pending, key, event))
