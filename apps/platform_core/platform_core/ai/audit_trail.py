"""One read of a conversation's audit trail: tool calls, approvals and model costs (G-87).

The conversation digest resolves to tenant record references for tool calls, proposals and costs.
This read joins those sources with their normal permissions and orders the events by time.

- The caller must hold "System Manager". The role is checked before any read.
- Every read keeps the caller's record permissions. Nothing here skips them.
- The trail carries no message content, no tool arguments, no previews and no IP address.
- The digest is not proof of identity. The site and user boundary still hold (G-64).
"""

import re
from datetime import datetime
from decimal import Decimal

import frappe
from frappe.utils import add_days, now_datetime

from platform_core.ai.retention import SESSION_DAYS
from platform_core.model_gateway.api import session_filter

LOG = "PLT AI Action Log"
PROPOSAL = "PLT AI Action Proposal"
USAGE_LOG = "PLT AI Usage Log"
# A conversation digest is the lowercase SHA-256 hex text of the client header.
DIGEST = re.compile(r"[0-9a-f]{64}")
# Rows read from each source at most. A fuller source is named in `truncated`.
MAX_ROWS = 500
# Stages of the action log that belong to an approval. Other stages are tool events.
APPROVAL_STAGES = frozenset({"preview", "approve", "reject"})

LOG_FIELDS = [
	"name",
	"creation",
	"user",
	"stage",
	"tool",
	"tool_class",
	"decision",
	"result",
	"proposal",
	"approval_state",
	"target_doctype",
	"version",
	"duration_ms",
]
PROPOSAL_FIELDS = [
	"name",
	"creation",
	"user",
	"tool",
	"status",
	"result",
	"risk_level",
	"decided_at",
	"second_approver",
	"second_approved_at",
]
USAGE_FIELDS = [
	"name",
	"attempted_at",
	"user",
	"model",
	"usage_known",
	"input_tokens",
	"output_tokens",
	"cost_known",
	"cost",
	"currency",
	"result",
]


def conversation_trail(session_id: str) -> dict:
	"""Return the tool, approval and cost events of one conversation, oldest first."""
	frappe.only_for("System Manager")
	if not isinstance(session_id, str) or not DIGEST.fullmatch(session_id):
		raise frappe.ValidationError("session_id")
	trace_filter = session_filter(session_id)
	truncated = []

	def read(doctype: str, fields: list[str], time_field: str) -> list:
		filters = {"session_id": trace_filter}
		if isinstance(trace_filter, list):
			filters[time_field] = [">=", add_days(now_datetime(), -SESSION_DAYS)]
		rows = frappe.get_list(
			doctype,
			filters=filters,
			fields=fields,
			order_by=f"{time_field} asc, name asc",
			limit_page_length=MAX_ROWS + 1,
		)
		if len(rows) > MAX_ROWS:
			truncated.append(doctype)
		return rows[:MAX_ROWS]

	events = []
	for row in read(LOG, LOG_FIELDS, "creation"):
		kind = "approval" if row.stage in APPROVAL_STAGES else "tool"
		events.append(_event(kind, LOG, row.creation, row))
	for row in read(PROPOSAL, PROPOSAL_FIELDS, "creation"):
		events.append(_event("approval", PROPOSAL, row.creation, row))
	for row in read(USAGE_LOG, USAGE_FIELDS, "attempted_at"):
		events.append(_event("cost", USAGE_LOG, row.attempted_at, _usage(row)))
	events.sort(key=lambda event: (event["at"], event["source"], event["name"]))
	return {"session_id": session_id, "events": events, "truncated": truncated}


def _event(kind: str, source: str, at: datetime, row: dict) -> dict:
	return {**row, "kind": kind, "source": source, "at": at}


def _usage(row: dict) -> dict:
	"""A usage row with exact cost text. An unknown cost or token count stays unknown."""
	known_usage = bool(row.usage_known)
	known_cost = bool(row.cost_known)
	return {
		**row,
		"input_tokens": row.input_tokens if known_usage else None,
		"output_tokens": row.output_tokens if known_usage else None,
		"cost": _decimal_text(row.cost) if known_cost else None,
	}


def _decimal_text(amount: object) -> str:
	"""Exact decimal text without trailing zeros. A whole cost has no point: 9.0 becomes "9"."""
	text = format(Decimal(str(amount)), "f")
	return text.rstrip("0").rstrip(".") if "." in text else text
