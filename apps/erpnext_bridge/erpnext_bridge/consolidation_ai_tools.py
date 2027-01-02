# SPDX-License-Identifier: MIT
"""AI read tool declarations for permitted group company consolidation (CC-P677)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.consolidation import PROFIT_AND_LOSS, ErpnextConsolidationService

TOOL_PATH = "erpnext_bridge.consolidation_ai_tools"


class ConsolidatedStatementArguments(BaseModel):
	"""Arguments for reading permitted group company totals from ERPNext consolidation."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	from_date: str = Field(min_length=10, max_length=10)
	to_date: str = Field(min_length=10, max_length=10)
	statement: str = Field(default=PROFIT_AND_LOSS, min_length=1, max_length=40)
	currency: str | None = Field(default=None, min_length=3, max_length=3)
	require_complete_group: bool = Field(default=False)


def read_consolidated_financial_statement(
	company: str,
	from_date: str,
	to_date: str,
	statement: str = PROFIT_AND_LOSS,
	currency: str | None = None,
	require_complete_group: bool = False,
) -> dict:
	"""Read permitted group company consolidation with server-side permission enforcement."""
	return ErpnextConsolidationService().get_consolidated_financial_statement(
		company=company,
		from_date=from_date,
		to_date=to_date,
		statement=statement,
		currency=currency,
		require_complete_group=require_complete_group,
	)


def declarations() -> list[dict]:
	"""Return read-only AI tool declarations for ERPNext group company consolidation."""
	return [{
		"name": "get_consolidated_financial_statement",
		"description": "Read permitted group company totals from ERPNext Consolidated Financial Statement without mixing inaccessible companies.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.ConsolidatedStatementArguments",
		"handler": f"{TOOL_PATH}.read_consolidated_financial_statement",
	}]
