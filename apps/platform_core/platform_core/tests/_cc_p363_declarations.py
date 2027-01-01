# SPDX-License-Identifier: MIT
"""CC-P363 specialist declarations shared by the CC-P363 to CC-P369 acceptance tests.

`clause_reviewer` and `summary_helper` are the two fake specialists of the isolated `cc-p363`
trial site. Their handlers and schemas live in the in-memory `FAKE_MODULE`.
"""

from __future__ import annotations

SPECIALIST_ROLE = "Accounts User"

FAKE_MODULE = "platform_core.tests._cc_p363_fake_specialists"


def _clause_reviewer_declaration(**overrides: object) -> dict[str, object]:
	base: dict[str, object] = {
		"name": "clause_reviewer",
		"description": "Review contract clauses for missing commercial fields.",
		"non_goals": [
			"Does not give legal advice.",
			"Does not calculate taxes or post ledger entries.",
		],
		"connection_type": "mcp",
		"arguments": f"{FAKE_MODULE}.ReviewClauseArguments",
		"output_schema": f"{FAKE_MODULE}.ReviewClauseOutput",
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "agent_token",
		"license": "MIT",
		"version": "1.2.0",
		"data_destination": "https://clause-reviewer.cc-p363.example.test/mcp",
		"timeout_seconds": 15.0,
		"max_cost": "0.05",
		"fallback_specialist": "summary_helper",
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_clause_reviewer",
	}
	for field_name, field_val in overrides.items():
		if field_val is None and field_name == "_drop_identity":
			continue
		base[field_name] = field_val
	return base


def _summary_helper_declaration(**overrides: object) -> dict[str, object]:
	base: dict[str, object] = {
		"name": "summary_helper",
		"description": "Produce a plain clause summary inside the company site.",
		"non_goals": ["Does not approve or sign contracts."],
		"connection_type": "in_process",
		"arguments": f"{FAKE_MODULE}.ReviewClauseArguments",
		"output_schema": {
			"type": "object",
			"required": ["specialist_used", "verdict", "checked_code"],
			"properties": {
				"specialist_used": {"type": "string"},
				"verdict": {"type": "string"},
				"checked_code": {"type": "string"},
			},
			"additionalProperties": False,
		},
		"kind": "read",
		"roles": [SPECIALIST_ROLE],
		"max_risk_level": "R0",
		"identity_propagation": "session_user",
		"license": "Apache-2.0",
		"version": "2.0.1",
		"data_destination": "site",
		"timeout_seconds": 5.0,
		"max_cost": "0.01",
		"fallback_specialist": None,
		"enabled": True,
		"handler": f"{FAKE_MODULE}.run_summary_helper",
	}
	base.update(overrides)
	return base
