# SPDX-License-Identifier: MIT
"""G-64: the “Tenant Admin” reads the AI Action Log of its own site (AJA-6873).

The AI access layer writes one “PLT AI Action Log” row for each step of an AI call and for each
denial. The type itself stays readable only by a System Manager. This endpoint gives a page of
rows to the two roles of `tenant_admin.require_manager`, so the panel shows them.

The page leaves out the conversation digest (`session_id`), the client text and the argument
hash. Each row names its Version record, so the panel links an AI change to the change history.
"""

import frappe
from frappe import _

from platform_core.access import tenant_admin
from platform_core.access.permission_log import InvalidInput, _whole

LOG_DOCTYPE = "PLT AI Action Log"
MAX_PAGE_LENGTH = 100
DEFAULT_PAGE_LENGTH = 20
MAX_NAME = 140
DECISIONS = frozenset({"allowed", "denied", "error"})
LOG_FIELDS = (
	"name",
	"creation",
	"user",
	"stage",
	"tool",
	"tool_class",
	"target_doctype",
	"target_name",
	"decision",
	"deny_reason",
	"approval_state",
	"result",
	"version",
	"ip",
)


def list_ai_action_logs(
	target_doctype: object = None,
	target_name: object = None,
	decision: object = None,
	start: object = 0,
	page_length: object = None,
) -> dict:
	"""A page of AI Action Log rows, the newest first."""
	tenant_admin.require_manager()
	start = _whole(0 if start in (None, "") else start, "start", 0, None)
	page_length = _whole(
		DEFAULT_PAGE_LENGTH if page_length in (None, "") else page_length, "page_length", 1, MAX_PAGE_LENGTH
	)
	filters = {}
	for field, given in (("target_doctype", target_doctype), ("target_name", target_name)):
		if given in (None, ""):
			continue
		if not isinstance(given, str) or len(given) > MAX_NAME:
			frappe.throw(_("{0} must be a name.").format(field), InvalidInput)
		filters[field] = given
	if decision not in (None, ""):
		if not isinstance(decision, str) or decision not in DECISIONS:
			frappe.throw(_("{0} must be a name.").format("decision"), InvalidInput)
		filters["decision"] = decision
	# The caller's right was checked by `require_manager` (exception to G-3).
	rows = frappe.get_all(
		LOG_DOCTYPE,
		filters=filters,
		fields=list(LOG_FIELDS),
		order_by="creation desc, name desc",
		limit_start=start,
		limit_page_length=page_length + 1,
	)
	logs = [
		{
			"name": row.name,
			"created_at": str(row.creation),
			"user": row.user or None,
			"stage": row.stage,
			"tool": row.tool or None,
			"tool_class": row.tool_class or None,
			"target_doctype": row.target_doctype or None,
			"target_name": row.target_name or None,
			"decision": row.decision,
			"deny_reason": row.deny_reason or None,
			"approval_state": row.approval_state or None,
			"result": row.result or None,
			"version": row.version or None,
			"ip": row.ip or None,
		}
		for row in rows[:page_length]
	]
	return {"logs": logs, "start": start, "page_length": page_length, "has_more": len(rows) > page_length}
