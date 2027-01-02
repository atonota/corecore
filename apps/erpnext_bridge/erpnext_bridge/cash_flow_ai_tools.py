# SPDX-License-Identifier: MIT
"""AI read tool declaration for the company cash flow (CC-P680).

The handler runs `ErpnextCashFlowService` as the signed-in caller. Permission is checked before
the report runs, so a denied call sends no financial data to a model.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.cash_flow import ErpnextCashFlowService

TOOL_PATH = "erpnext_bridge.cash_flow_ai_tools"


class CashFlowArguments(BaseModel):
	"""Arguments for reading realized cash per period and the due-date forecast of a company."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	from_date: str | None = Field(default=None, min_length=10, max_length=10)
	to_date: str | None = Field(default=None, min_length=10, max_length=10)
	periodicity: str | None = Field(default=None, min_length=6, max_length=11)
	forecast_to_date: str | None = Field(default=None, min_length=10, max_length=10)


def read_cash_flow(
	company: str,
	from_date: str | None = None,
	to_date: str | None = None,
	periodicity: str | None = None,
	forecast_to_date: str | None = None,
) -> dict:
	"""Read the company cash flow with server-side permission checks."""
	return ErpnextCashFlowService().get_cash_flow(
		company=company,
		from_date=from_date,
		to_date=to_date,
		periodicity=periodicity,
		forecast_to_date=forecast_to_date,
	)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for the ERPNext company cash flow."""
	return [
		{
			"name": "get_company_cash_flow",
			"description": "Read realized cash per period from the ERPNext Cash Flow report; open due dates are a separate forecast.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.CashFlowArguments",
			"handler": f"{TOOL_PATH}.read_cash_flow",
		},
	]
