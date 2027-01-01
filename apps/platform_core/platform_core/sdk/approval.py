# SPDX-License-Identifier: MIT
"""CC-P409: a module writes its approval states, roles and transitions in the `approval` field of
its `sdk_modules` hook. The core checks it and installs one Frappe Workflow per open module at migrate.
"""

from collections.abc import Mapping

from platform_core.sdk import Registry, sdk_message

_APPROVAL_KEYS = frozenset({"doctype", "states", "transitions"})
_STATE_KEYS = frozenset({"state", "doc_status", "allow_edit"})
_TRANSITION_KEYS = frozenset({"state", "action", "next_state", "allowed", "allow_self_approval"})


def _invalid() -> ValueError:
	return ValueError(sdk_message("Invalid module definition."))


def _text(label) -> str:
	if not isinstance(label, str) or not label.strip() or label != label.strip():
		raise _invalid()
	return label


def _rows(rows, required: frozenset[str], allowed: frozenset[str]) -> list[Mapping]:
	if not isinstance(rows, (list, tuple)):
		raise _invalid()
	for row in rows:
		if not isinstance(row, Mapping) or not required <= set(row) or not set(row) <= allowed:
			raise _invalid()
	return list(rows)


def workflow_document(app: str, hook: Mapping) -> dict:
	"""Return the Frappe Workflow for one module declaration or raise ValueError."""
	approval = hook.get("approval")
	if not isinstance(approval, Mapping) or set(approval) != _APPROVAL_KEYS:
		raise _invalid()
	states = _rows(approval["states"], _STATE_KEYS, _STATE_KEYS)
	transitions = _rows(approval["transitions"], _TRANSITION_KEYS - {"allow_self_approval"}, _TRANSITION_KEYS)
	if len(states) < 2 or not transitions:
		raise _invalid()
	doc_status = {}
	for row in states:
		status = row["doc_status"]
		_text(row["allow_edit"])
		if _text(row["state"]) in doc_status or status not in (0, 1, 2) or isinstance(status, bool):
			raise _invalid()
		doc_status[row["state"]] = row["doc_status"]
	seen = set()
	for row in transitions:
		source, target = row["state"], row["next_state"]
		_text(row["allowed"])
		if source not in doc_status or target not in doc_status or source == target:
			raise _invalid()
		# Frappe Workflow refuses these docstatus moves, so they are refused before migrate writes.
		before, after = doc_status[source], doc_status[target]
		if before == 2 or after < before or (before, after) == (0, 2):
			raise _invalid()
		if (source, _text(row["action"])) in seen or not isinstance(row.get("allow_self_approval", False), bool):
			raise _invalid()
		seen.add((source, row["action"]))
	return {
		"doctype": "Workflow",
		"workflow_name": f"{app}.{hook['name']}",
		"document_type": _text(approval["doctype"]),
		"is_active": 1,
		"override_status": 0,
		"send_email_alert": 0,
		"workflow_state_field": "workflow_state",
		"states": [
			{"state": row["state"], "doc_status": str(row["doc_status"]), "allow_edit": row["allow_edit"]}
			for row in states
		],
		"transitions": [
			{"state": row["state"], "action": row["action"], "next_state": row["next_state"],
				"allowed": row["allowed"], "allow_self_approval": int(row.get("allow_self_approval", False))}
			for row in transitions
		],
	}


def _ensure(frappe, doctype: str, name_field: str, name: str) -> None:
	if not frappe.db.exists(doctype, name):
		frappe.get_doc({"doctype": doctype, name_field: name}).insert()


def install_workflows() -> None:
	"""after_migrate: install the approval Workflow of every open module on this site.

	Migrate runs as Administrator, so the writes keep the normal permission checks.
	"""
	import frappe

	workflows = [
		workflow_document(app, hook)
		for app in Registry.current().apps()
		for hook in frappe.get_hooks("sdk_modules", app_name=app) or []
		if isinstance(hook, Mapping) and "approval" in hook
	]
	# Every declaration is checked before the first write, so a bad one leaves the site unchanged.
	for workflow in workflows:
		for row in workflow["states"]:
			_ensure(frappe, "Workflow State", "workflow_state_name", row["state"])
			_ensure(frappe, "Role", "role_name", row["allow_edit"])
		for row in workflow["transitions"]:
			_ensure(frappe, "Workflow Action Master", "workflow_action_name", row["action"])
			_ensure(frappe, "Role", "role_name", row["allowed"])
		if not frappe.db.exists("Workflow", workflow["workflow_name"]):
			frappe.get_doc(workflow).insert()
			continue
		doc = frappe.get_doc("Workflow", workflow["workflow_name"])
		doc.update(workflow)
		doc.save()
