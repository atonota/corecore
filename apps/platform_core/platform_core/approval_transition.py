# SPDX-License-Identifier: MIT
"""Server-side approval step of a module record (CC-P409, part 2).

The module declares its steps, roles and transitions (`platform_core.sdk.approval`). Migrate installs
them as a Frappe Workflow. This service takes one step through Frappe's own `apply_workflow` and
checks again on every request:

- the signed-in user may write the record (record rules and company rules apply),
- the record still has the version that the user saw, under a row lock,
- Frappe offers the user the action from the current state (role and self approval rules).

A repeated request carries an old version, so the step runs once. Each step is appended to the
audit history as `record.approval_step` with the user and the time.
"""

import frappe
from frappe.model.workflow import WorkflowTransitionError, apply_workflow, get_workflow_name

from platform_core.audit_history import AuditEvent, AuditHistory

TRANSLATION_CONTEXT = "platform_core.approvals"
SIGN_IN_REQUIRED = "Sign in to approve records."
INVALID_REQUEST = "The record, action and version must be valid text."
NOT_ALLOWED = "You cannot take this approval step."
STALE_RECORD = "The record has changed since you opened it. Open it again."
MAX_TEXT_LENGTH = 140


class ApprovalTransition:
	"""Takes one approval step. Collaborators come through the constructor."""

	def __init__(self, history: AuditHistory | None = None) -> None:
		self._history = AuditHistory.current() if history is None else history

	@staticmethod
	def _refuse(message: str, error: type[Exception]) -> None:
		frappe.throw(frappe._(message, context=TRANSLATION_CONTEXT), error)

	def record(self, doctype: object, name: object) -> object:
		"""Return the record of a request from a signed-in user, or refuse the request."""
		if frappe.session.user in (None, "", "Guest"):
			self._refuse(SIGN_IN_REQUIRED, frappe.PermissionError)
		if not all(isinstance(text, str) and 0 < len(text) <= MAX_TEXT_LENGTH for text in (doctype, name)):
			self._refuse(INVALID_REQUEST, frappe.ValidationError)
		if not get_workflow_name(doctype) or not frappe.db.exists(doctype, name):
			self._refuse(NOT_ALLOWED, frappe.PermissionError)
		return frappe.get_doc(doctype, name)

	def apply(self, doc, action: object, modified: object) -> dict:
		"""Take the step on a record whose write right the caller has checked for this request."""
		if not all(isinstance(text, str) and 0 < len(text) <= MAX_TEXT_LENGTH for text in (action, modified)):
			self._refuse(INVALID_REQUEST, frappe.ValidationError)
		workflow = frappe.get_doc("Workflow", get_workflow_name(doc.doctype))
		field = workflow.workflow_state_field
		# The lock makes a second request wait for the first one and then read the new version.
		current, state = frappe.db.get_value(doc.doctype, doc.name, ["modified", field], for_update=True)
		if str(current) != modified:
			self._refuse(STALE_RECORD, frappe.TimestampMismatchError)
		steps = [row.state == state and row.action == action for row in workflow.transitions]
		if True not in steps:
			self._refuse(NOT_ALLOWED, frappe.PermissionError)
		try:
			doc = apply_workflow(doc, action)
		except WorkflowTransitionError:
			self._refuse(NOT_ALLOWED, frappe.PermissionError)
		step = steps.index(True) + 1
		entry = self._history.append(
			AuditEvent.activity("record.approval_step", doc.doctype, doc.name, approval_step=step)
		)
		return {
			"doctype": doc.doctype,
			"name": doc.name,
			"state": doc.get(field),
			"modified": str(doc.modified),
			"actor": entry.actor,
			"recorded_at": entry.recorded_at,
		}


@frappe.whitelist(methods=["POST"])
def apply_approval(doctype: str, name: str, action: str, modified: str) -> dict:
	"""Take one approval step on a record. `modified` is the version that the user saw."""
	service = ApprovalTransition()
	doc = service.record(doctype, name)
	doc.check_permission("write")
	return service.apply(doc, action, modified)
