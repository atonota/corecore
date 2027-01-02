# SPDX-License-Identifier: MIT
"""AI read tool declaration for the sales order reconciliation (CC-P752)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.order_trace import OrderTraceService

TOOL_PATH = "erpnext_bridge.order_trace_ai_tools"


class ReconcileSalesOrderArguments(BaseModel):
	"""Arguments for reconciling one submitted ERPNext sales order."""

	model_config = ConfigDict(strict=True, extra="forbid")
	sales_order: str = Field(min_length=1, max_length=140)


def read_sales_order_reconciliation(sales_order: str) -> dict:
	"""Reconcile the sales order as the signed-in caller. Nothing is written."""
	return OrderTraceService().reconcile(sales_order)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for the sales order reconciliation."""
	return [{
		"name": "reconcile_sales_order",
		"description": "Compare a sales order's deliveries, invoices, payments and returns with its GL and stock ledgers.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.ReconcileSalesOrderArguments",
		"handler": f"{TOOL_PATH}.read_sales_order_reconciliation",
	}]
