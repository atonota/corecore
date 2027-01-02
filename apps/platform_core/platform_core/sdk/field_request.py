# SPDX-License-Identifier: MIT
"""CC-P731 (HYB-REF02): a field request moves from request to assignment to completion.

Frappe does the work. `frappe.desk.form.assign_to.add` writes the assignment and
`frappe.model.workflow.apply_workflow` moves the Workflow state under the transition roles and
the record permission. The module's Workflow comes from its `approval` declaration (CC-P409).
This adapter adds only what Frappe leaves open (frappe/model/workflow.py, 1e59ebb):

- `run_workflow_transition` reloads the document (line 128), so it would act on a version the
  user never saw. Every write here refuses a version older than the stored one.
- `has_approval_access` (line 307) compares the user only with the owner. Here the assignee who
  did the work may not approve it either, so a second person with the approving role approves.
- An assignee must be an enabled user of this site. A suggestion made on another site is refused.

AI contract: `suggest_assignee` only proposes an assignee through the model gateway and writes
nothing. A human accepts it with `assign`. When the model is closed only the suggestion fails;
manual assignment and Workflow actions go on.
"""

import json

CONTEXT = "platform_core.sdk.field_request"
SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["assignee", "reason"],
	"properties": {"assignee": {"type": "string", "maxLength": 140}, "reason": {"type": "string", "maxLength": 500}},
}


def _current(frappe, doctype: str, name: str, version: str, permission: str):
	doc = frappe.get_doc(doctype, name)
	doc.check_permission(permission)
	if str(version) != str(doc.modified):
		raise frappe.TimestampMismatchError(
			frappe._("The request changed after you opened it. Reload it and try again.", context=CONTEXT)
		)
	return doc


def _assignees(doc) -> list[str]:
	return json.loads(doc.get("_assign") or "[]")


def suggest_assignee(doctype: str, name: str, route: str, candidates: list[str]) -> dict:
	"""Ask the model gateway for an assignee among `candidates`. Nothing is written."""
	import frappe
	from platform_core.model_gateway import api

	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	messages = [
		{"role": "system", "content": "Pick one assignee for the field request from the candidates."},
		{"role": "user", "content": json.dumps({"request": doc.get("description") or "", "candidates": candidates})},
	]
	answer = json.loads(api.complete(route, messages, schema=SUGGESTION_SCHEMA, limit=256)["text"])
	if answer.get("assignee") not in candidates:
		raise frappe.ValidationError(frappe._("The suggestion is not one of the candidates.", context=CONTEXT))
	return {
		"assignee": answer["assignee"],
		"reason": answer.get("reason", ""),
		"site": frappe.local.site,
		"version": str(doc.modified),
		"needs_human_approval": True,
	}


def assign(doctype: str, name: str, assignee: str, version: str, site: str | None = None) -> list[str]:
	"""A human assigns the request, by hand or by accepting a suggestion of this site."""
	import frappe
	from frappe.desk.form import assign_to
	from platform_core.ai import access

	access.require_human("call", tool="field_request.assign")
	doc = _current(frappe, doctype, name, version, "write")
	on_site = (site or frappe.local.site) == frappe.local.site
	if not on_site or not frappe.db.get_value("User", {"name": assignee, "enabled": 1}, "name"):
		raise frappe.PermissionError(frappe._("The assignee is not a user of this site.", context=CONTEXT))
	return assign_to.add({"doctype": doctype, "name": name, "assign_to": [assignee]})


def act(doctype: str, name: str, action: str, version: str):
	"""A human applies a Workflow action. The assignee may not approve their own work."""
	import frappe
	from frappe.model import workflow
	from platform_core.ai import access

	access.require_human("call", tool="field_request.act")
	doc = _current(frappe, doctype, name, version, "read")
	transition = next((row for row in workflow.get_transitions(doc) if row.get("action") == action), None)
	if transition and not transition.get("allow_self_approval") and frappe.session.user in _assignees(doc):
		raise frappe.PermissionError(frappe._("A second person must approve this work.", context=CONTEXT))
	return workflow.apply_workflow(doc.as_dict(), action)
