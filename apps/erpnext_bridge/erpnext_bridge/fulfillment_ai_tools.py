# SPDX-License-Identifier: MIT
"""AI read tool declaration for Sales Order delivery and return tracking (CC-P699)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.fulfillment import FulfillmentService

TOOL_PATH = "erpnext_bridge.fulfillment_ai_tools"


class SalesOrderFulfillmentArguments(BaseModel):
	"""Arguments for reading the delivered, returned and open quantity of one Sales Order."""

	model_config = ConfigDict(strict=True, extra="forbid")
	sales_order: str = Field(min_length=1, max_length=140)


def read_sales_order_fulfillment(sales_order: str) -> dict:
	"""Read Sales Order fulfillment with the caller's record permissions."""
	return FulfillmentService().sales_order_fulfillment(sales_order)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for Sales Order fulfillment."""
	return [{
		"name": "get_sales_order_fulfillment",
		"description": "Read delivered and returned quantities of a Sales Order and its linked ERPNext shipments.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.SalesOrderFulfillmentArguments",
		"handler": f"{TOOL_PATH}.read_sales_order_fulfillment",
	}]
