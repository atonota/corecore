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

These checks open each record, so one request checks at most `MAX_SCANNED_ROWS` rows. When rows are
left, the reply carries a cursor. The next request continues after the last checked row.
"""

import base64
import json
from datetime import datetime
from typing import NamedTuple

import frappe
from frappe.rate_limiter import rate_limit

WORKFLOW_ACTION = "Workflow Action"
PERMITTED_ROLE = "Workflow Action Permitted Role"
TRANSLATION_CONTEXT = "platform_core.approvals"
SIGN_IN_REQUIRED = "Sign in to see your pending approvals."
INVALID_PAGE = "The page start and page length must be whole numbers."
INVALID_CURSOR = "The page cursor is not valid. Open the list again."
DEFAULT_PAGE_LENGTH = 20
MAX_PAGE_LENGTH = 100
MAX_SCANNED_ROWS = 200
MAX_CURSOR_LENGTH = 512
MAX_NAME_LENGTH = 140
ACTION_FIELDS = ["name", "reference_doctype", "reference_name", "owner", "creation"]


class Cursor(NamedTuple):
	"""The last checked row, and how many approvable items the caller still wants to skip.

	It grants nothing: every row after it is checked for the signed-in user again.
	"""

	creation: str
	name: str
	skip: int

	def encode(self) -> str:
		return base64.urlsafe_b64encode(json.dumps(self).encode()).rstrip(b"=").decode()

	@classmethod
	def decode(cls, encoded: object) -> Cursor:
		if not isinstance(encoded, str) or len(encoded) > MAX_CURSOR_LENGTH:
			raise ValueError("cursor")
		padding = "=" * (-len(encoded) % 4)
		creation, name, skip = json.loads(base64.b64decode(encoded + padding, altchars=b"-_", validate=True))
		if not isinstance(creation, str) or not isinstance(name, str) or type(skip) is not int:
			raise ValueError("cursor")
		if not 0 < len(name) <= MAX_NAME_LENGTH or skip < 0:
			raise ValueError("cursor")
		name.encode()  # A lone surrogate raises ValueError here instead of failing in the database.
		return cls(_stamp(creation), name, skip)


class FrappeApprovalSource:
	"""Reads workflow rows, records and rights through Frappe."""

	def roles_of(self, user: str) -> list[str]:
		return frappe.get_roles(user)

	def open_actions(self, roles: list[str], after: Cursor | None, limit: int) -> list:
		"""Open Workflow Action rows that name one of the roles, oldest first, after the cursor row."""
		filters = self._open_for(roles)
		following = None
		if after:
			filters.append(["creation", ">=", after.creation])
			following = [["creation", ">", after.creation], ["name", ">", after.name]]
		return self._rows(filters, following, limit)

	def earlier_records(self, roles: list[str], until: Cursor, names: list[str]) -> set[tuple[str, str]]:
		"""The named records that already had an open row at or before the cursor row."""
		filters = [*self._open_for(roles), ["reference_name", "in", names], ["creation", "<=", until.creation]]
		preceding = [["creation", "<", until.creation], ["name", "<=", until.name]]
		return {(row.reference_doctype, row.reference_name) for row in self._rows(filters, preceding)}

	@staticmethod
	def _open_for(roles: list[str]) -> list[list]:
		return [["status", "=", "Open"], [PERMITTED_ROLE, "role", "in", roles]]

	@staticmethod
	def _rows(filters: list[list], or_filters: list[list] | None, limit: int | None = None) -> list:
		return frappe.get_all(
			WORKFLOW_ACTION,
			filters=filters,
			or_filters=or_filters,
			fields=ACTION_FIELDS,
			order_by="creation asc, name asc",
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


def _stamp(stored_time) -> str:
	return _moment(stored_time).isoformat(sep=" ", timespec="microseconds")


class PendingApprovals:
	"""Builds one page of the user's pending approvals. The source comes through the constructor."""

	def __init__(self, source):
		self._source = source

	def page(self, user: str, start: int, page_length: int, cursor: Cursor | None = None) -> dict:
		roles = sorted(set(self._source.roles_of(user)))
		approvals: list[dict] = []
		next_cursor: Cursor | None = None
		if roles:
			# One extra row shows whether anything is left after the last checked row.
			rows = self._source.open_actions(roles, cursor, MAX_SCANNED_ROWS + 1)
			scanned = rows[:MAX_SCANNED_ROWS]
			seen: set[tuple[str, str]] = set()
			if cursor and scanned:
				names = sorted({action.reference_name for action in scanned})
				seen = self._source.earlier_records(roles, cursor, names)
			now = self._source.now()
			skip = cursor.skip if cursor else start
			last = cursor
			for action in scanned:
				key = (action.reference_doctype, action.reference_name)
				approval = None if key in seen else self._approval(user, action, now)
				if approval is not None:
					if not skip and len(approvals) == page_length:
						next_cursor = last
						break
					seen.add(key)
					if skip:
						skip -= 1
					else:
						approvals.append(approval)
				last = Cursor(_stamp(action.creation), action.name, skip)
			else:
				if len(rows) > len(scanned):
					next_cursor = last
		return {
			"approvals": approvals,
			"start": start,
			"page_length": page_length,
			"has_more": next_cursor is not None,
			"next_cursor": next_cursor.encode() if next_cursor else None,
		}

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


def _cursor(requested) -> Cursor | None:
	if requested is None or requested == "":
		return None
	try:
		return Cursor.decode(requested)
	except (ValueError, TypeError, OverflowError, RecursionError):
		frappe.throw(frappe._(INVALID_CURSOR, context=TRANSLATION_CONTEXT), frappe.ValidationError)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def list_pending_approvals(start=0, page_length=DEFAULT_PAGE_LENGTH, cursor=None) -> dict:
	"""One page of the records that the signed-in user can approve now, oldest request first."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(frappe._(SIGN_IN_REQUIRED, context=TRANSLATION_CONTEXT), frappe.PermissionError)
	# Frappe 16 gives the Workflow Action read right to "Desk User" only. Each record is checked later.
	if not frappe.has_permission(WORKFLOW_ACTION, "read", user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	first = max(0, _whole_number(start, 0))
	size = max(1, min(_whole_number(page_length, DEFAULT_PAGE_LENGTH), MAX_PAGE_LENGTH))
	return PendingApprovals(FrappeApprovalSource()).page(user, first, size, _cursor(cursor))
