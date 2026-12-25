"""One read of a conversation's audit trail: tool calls, approvals and model costs (G-87).

The agent database links each conversation digest to the tenant audit references.

- The caller must hold "System Manager". The role is checked before any read.
- Every read keeps the caller's record permissions. Nothing here skips them.
- The trail carries no message content, no tool arguments, no previews and no IP address.
- The digest is not proof of identity. The site and user boundary still hold (G-64).
"""

import re
from datetime import datetime
from decimal import Decimal

import frappe

from platform_core.model_gateway.api import audit_references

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
	"target_field",
	"reject_reason",
	"model_version",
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
	truncated = []

	def read(doctype: str, fields: list[str], time_field: str) -> list:
		frappe.has_permission(doctype, "read", throw=True)
		references = audit_references(session_id, doctype)
		limit = MAX_ROWS + 1
		rows = []
		for offset in range(0, len(references), limit):
			batch = frappe.get_list(
				doctype,
				filters={"session_id": ["in", references[offset : offset + limit]]},
				fields=fields,
				order_by=f"{time_field} asc, name asc",
				limit_page_length=limit,
			)
			rows = sorted(rows + batch, key=lambda record: (record[time_field], record["name"]))[:limit]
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
