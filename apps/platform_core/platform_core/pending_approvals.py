# SPDX-License-Identifier: MIT
"""Pending approvals of the signed-in user across every module (CC-P410).

Frappe Workflow opens one "Workflow Action" row when a record enters a step that waits for a role.
The row keeps the record, the step and the roles that may act. Frappe completes the row when the
step is taken (Frappe 16 frappe/workflow/doctype/workflow_action/workflow_action.py:92).

The stored roles are a snapshot. So the list checks each open row again on every request:

- the user holds one of the stored roles now,
- the record still exists and the user may read it (record rules and company rules apply),
- Frappe's own `get_transitions` offers the user a step from the record's current state,
- the user is not approving their own record, unless the step allows it (`has_approval_access`).

A user who loses a role therefore loses the item on the next request. No row is changed.
"""

from datetime import datetime

import frappe
from frappe.rate_limiter import rate_limit

WORKFLOW_ACTION = "Workflow Action"
PERMITTED_ROLE = "Workflow Action Permitted Role"
TRANSLATION_CONTEXT = "platform_core.approvals"
SIGN_IN_REQUIRED = "Sign in to see your pending approvals."
INVALID_PAGE = "The page start and page length must be whole numbers."
DEFAULT_PAGE_LENGTH = 20
MAX_PAGE_LENGTH = 100
# Open rows are read in batches, because some rows drop out after the checks above.
BATCH_SIZE = 200
ACTION_FIELDS = ["name", "reference_doctype", "reference_name", "owner", "creation"]


class FrappeApprovalSource:
	"""Reads workflow rows, records and rights through Frappe."""

	def roles_of(self, user: str) -> list[str]:
		return frappe.get_roles(user)

	def open_actions(self, roles: list[str], start: int, limit: int) -> list:
		"""Open Workflow Action rows that name one of the roles, oldest first."""
		return frappe.get_all(
			WORKFLOW_ACTION,
			filters=[["status", "=", "Open"], [PERMITTED_ROLE, "role", "in", roles]],
			fields=ACTION_FIELDS,
			order_by="creation asc, name asc",
			start=start,
			page_length=limit,
			distinct=True,
		)

	def record(self, doctype: str, name: str):
		try:
			return frappe.get_doc(doctype, name)
		except frappe.DoesNotExistError:
			return None

	def can_read(self, doc, user: str) -> bool:
		return bool(frappe.has_permission(doc.doctype, "read", doc=doc, user=user))

	def steps(self, doc, user: str) -> tuple[str | None, list[str]]:
		"""The record's current state and the actions Frappe offers the user there, in workflow order."""
		from frappe.model.workflow import (
			get_transitions,
			get_workflow_name,
			get_workflow_state_field,
			has_approval_access,
		)

		workflow = get_workflow_name(doc.doctype)
		if not workflow:
			return None, []
		try:
			transitions = get_transitions(doc)
		except (frappe.PermissionError, frappe.ValidationError):
			return None, []
		actions = [t["action"] for t in transitions if has_approval_access(user, doc, t)]
		return doc.get(get_workflow_state_field(workflow)), list(dict.fromkeys(actions))

	def module_of(self, doctype: str) -> str:
		return frappe.get_meta(doctype).module

	def now(self) -> datetime:
		return frappe.utils.now_datetime()


def _moment(stored_time) -> datetime:
	if isinstance(stored_time, datetime):
		return stored_time.replace(tzinfo=None)
	return datetime.fromisoformat(str(stored_time)).replace(tzinfo=None)


class PendingApprovals:
	"""Builds one page of the user's pending approvals. The source comes through the constructor."""

	def __init__(self, source):
		self._source = source

	def page(self, user: str, start: int, page_length: int) -> dict:
		roles = sorted(set(self._source.roles_of(user)))
		approvals: list[dict] = []
		has_more = False
		if roles:
			now = self._source.now()
			seen: set[tuple[str, str]] = set()
			skipped = 0
			offset = 0
			while not has_more:
				batch = self._source.open_actions(roles, offset, BATCH_SIZE)
				for action in batch:
					key = (action.reference_doctype, action.reference_name)
					if key in seen:
						continue
					approval = self._approval(user, action, now)
					if approval is None:
						continue
					seen.add(key)
					if skipped < start:
						skipped += 1
					elif len(approvals) < page_length:
						approvals.append(approval)
					else:
						has_more = True
						break
				if len(batch) < BATCH_SIZE:
					break
				offset += BATCH_SIZE
		return {"approvals": approvals, "start": start, "page_length": page_length, "has_more": has_more}

	def _approval(self, user: str, action, now: datetime) -> dict | None:
		doc = self._source.record(action.reference_doctype, action.reference_name)
		if doc is None or not self._source.can_read(doc, user):
			return None
		step, actions = self._source.steps(doc, user)
		if not actions:
			return None
		requested_at = _moment(action.creation)
		return {
			"module": self._source.module_of(doc.doctype),
			"reference_doctype": doc.doctype,
			"reference_name": doc.name,
			"step": step,
			"actions": actions,
			"requested_by": action.owner,
			"requested_at": requested_at.isoformat(sep=" "),
			"waiting_seconds": max(0, int((now - requested_at).total_seconds())),
		}


def _whole_number(requested, default: int) -> int:
	if requested is None or requested == "":
		return default
	if isinstance(requested, bool):
		requested = None
	try:
		return int(requested)
	except (TypeError, ValueError):
		frappe.throw(frappe._(INVALID_PAGE, context=TRANSLATION_CONTEXT), frappe.ValidationError)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_pending_approvals(start=0, page_length=DEFAULT_PAGE_LENGTH) -> dict:
	"""One page of the records that the signed-in user can approve now, oldest request first."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(frappe._(SIGN_IN_REQUIRED, context=TRANSLATION_CONTEXT), frappe.PermissionError)
	# Frappe 16 gives the Workflow Action read right to "Desk User" only. Each record is checked later.
	if not frappe.has_permission(WORKFLOW_ACTION, "read", user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	first = max(0, _whole_number(start, 0))
	size = max(1, min(_whole_number(page_length, DEFAULT_PAGE_LENGTH), MAX_PAGE_LENGTH))
	return PendingApprovals(FrappeApprovalSource()).page(user, first, size)
