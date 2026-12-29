"""One read of a conversation's audit trail: tool calls, approvals and model costs (G-87).

The agent database links each conversation digest to the tenant audit references.

- The caller must hold "System Manager". The role is checked before any read.
- Every read keeps the caller's record permissions. Nothing here skips them.
- The trail carries no message content, no tool arguments, no previews and no IP address.
- The digest is not proof of identity. The site and user boundary still hold (G-64).
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
import re
from typing import Any

import frappe

from platform_core.model_gateway.api import audit_references

LOG = "PLT AI Action Log"
PROPOSAL = "PLT AI Action Proposal"
USAGE_LOG = "PLT AI Usage Log"
CONDUCTOR_TOOL = "ai_conductor"
# A conversation digest is the lowercase SHA-256 hex text of the client header.
DIGEST = re.compile(r"[0-9a-f]{64}")
# Rows read from each source at most. A fuller source is named in `truncated`.
MAX_ROWS = 500
# Stages of the action log that belong to an approval. Other stages are tool events.
APPROVAL_STAGES = frozenset({"preview", "approve", "reject"})
HUMAN_DECISION_STAGES = frozenset({"approve", "reject"})
POTENTIALLY_BILLED_RESULTS = frozenset(
	{"pending", "unknown", "upstream", "timeout", "invalid_response", "rejected", "success", "resolved"}
)

LOG_FIELDS = [
	"name",
	"creation",
	"user",
	"stage",
	"tool",
	"tool_class",
	"decision",
	"deny_reason",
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


def _registered_specialist_names() -> frozenset[str]:
	local_state = getattr(frappe, "local", None)
	if local_state is None or not getattr(local_state, "site", None):
		return frozenset()
	try:
		from . import registry

		return frozenset(tool.name for tool in registry.all_tools() if tool.specialist is not None)
	except Exception:
		return frozenset()


class ConversationAuditTrailService:
	"""Read and aggregate one conversation's action, proposal and model cost events."""

	def __init__(
		self,
		*,
		role_checker: Callable[..., Any],
		permission_checker: Callable[..., Any],
		reference_reader: Callable[[str, str], list[str]],
		records_reader: Callable[..., list[Any]],
		specialist_names_reader: Callable[[], frozenset[str]] = _registered_specialist_names,
		max_rows: int = MAX_ROWS,
	) -> None:
		self._role_checker = role_checker
		self._permission_checker = permission_checker
		self._reference_reader = reference_reader
		self._records_reader = records_reader
		self._specialist_names_reader = specialist_names_reader
		self._max_rows = max_rows

	def read_trail(self, session_id: str) -> dict[str, Any]:
		self._role_checker("System Manager")
		if not isinstance(session_id, str) or not DIGEST.fullmatch(session_id):
			raise frappe.ValidationError("session_id")
		truncated: list[str] = []

		def read_source(doctype: str, fields: list[str], time_field: str) -> list[Any]:
			self._permission_checker(doctype, "read", throw=True)
			references = self._reference_reader(session_id, doctype)
			limit = self._max_rows + 1
			rows: list[Any] = []
			for offset in range(0, len(references), limit):
				batch = self._records_reader(
					doctype,
					filters={"session_id": ["in", references[offset : offset + limit]]},
					fields=fields,
					order_by=f"{time_field} asc, name asc",
					limit_page_length=limit,
				)
				rows = sorted(rows + batch, key=lambda record: (record[time_field], record["name"]))[:limit]
			if len(rows) > self._max_rows:
				truncated.append(doctype)
			return rows[: self._max_rows]

		log_rows = read_source(LOG, LOG_FIELDS, "creation")
		proposal_rows = read_source(PROPOSAL, PROPOSAL_FIELDS, "creation")
		usage_rows = read_source(USAGE_LOG, USAGE_FIELDS, "attempted_at")
		specialist_names = self._specialist_names_reader()

		events: list[dict[str, Any]] = []
		for row in log_rows:
			kind = "approval" if row.stage in APPROVAL_STAGES else "tool"
			step_kind = _action_step_kind(row, specialist_names)
			events.append(_event(kind, step_kind, LOG, row.creation, row))
		for row in proposal_rows:
			events.append(_event("approval", "approval", PROPOSAL, row.creation, row))
		for row in usage_rows:
			events.append(_event("cost", "model", USAGE_LOG, row.attempted_at, _usage(row)))
		events.sort(key=lambda event: (event["at"], event["source"], event["name"]))

		cost_summary = _summarize_usage_costs(usage_rows, usage_truncated=USAGE_LOG in truncated)
		return {
			"session_id": session_id,
			"events": events,
			"truncated": truncated,
			**cost_summary,
		}


def conversation_trail(session_id: str) -> dict:
	"""Return the tool, approval and cost events of one conversation, oldest first."""
	service = ConversationAuditTrailService(
		role_checker=frappe.only_for,
		permission_checker=frappe.has_permission,
		reference_reader=audit_references,
		records_reader=frappe.get_list,
		max_rows=MAX_ROWS,
	)
	return service.read_trail(session_id)


def _action_step_kind(row: Mapping[str, Any] | Any, specialist_names: frozenset[str]) -> str:
	tool_name = row.get("tool") if hasattr(row, "get") else getattr(row, "tool", None)
	stage_name = row.get("stage") if hasattr(row, "get") else getattr(row, "stage", None)
	if tool_name == CONDUCTOR_TOOL:
		return "conductor"
	if isinstance(tool_name, str) and tool_name in specialist_names:
		return "specialist"
	if stage_name in HUMAN_DECISION_STAGES:
		return "approval"
	return "tool"


def _summarize_usage_costs(usage_rows: list[Any], *, usage_truncated: bool) -> dict[str, Any]:
	groups: dict[str, dict[str, Any]] = {}
	unknown_billed_count = 0
	for row in usage_rows:
		currency = str(row.get("currency") or "")
		bucket = groups.setdefault(
			currency,
			{
				"currency": currency or None,
				"requests": 0,
				"input_tokens": 0,
				"output_tokens": 0,
				"usage_unknown": 0,
				"cost": Decimal(0),
				"cost_unknown": 0,
			},
		)
		bucket["requests"] += 1
		if bool(row.get("usage_known")):
			bucket["input_tokens"] += int(row.get("input_tokens") or 0)
			bucket["output_tokens"] += int(row.get("output_tokens") or 0)
		else:
			bucket["usage_unknown"] += 1
		known_cost = bool(row.get("cost_known"))
		outcome = row.get("result")
		if known_cost:
			bucket["cost"] += Decimal(str(row.get("cost") or 0))
		elif outcome in POTENTIALLY_BILLED_RESULTS:
			bucket["cost_unknown"] += 1
			unknown_billed_count += 1

	totals = [
		{
			**bucket,
			"cost": _decimal_text(bucket["cost"]),
		}
		for _currency_key, bucket in sorted(groups.items())
	]
	all_costs_known = unknown_billed_count == 0 and not usage_truncated
	if not totals and all_costs_known:
		return {
			"total_cost": "0",
			"currency": None,
			"cost_known": True,
			"totals": [],
		}
	if all_costs_known and len(totals) == 1 and totals[0]["currency"] is not None:
		return {
			"total_cost": totals[0]["cost"],
			"currency": totals[0]["currency"],
			"cost_known": True,
			"totals": totals,
		}
	return {
		"total_cost": None,
		"currency": None,
		"cost_known": all_costs_known and len(totals) <= 1,
		"totals": totals,
	}


def _event(kind: str, step_kind: str, source: str, at: datetime, row: dict) -> dict:
	return {**row, "kind": kind, "step_kind": step_kind, "source": source, "at": at}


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
