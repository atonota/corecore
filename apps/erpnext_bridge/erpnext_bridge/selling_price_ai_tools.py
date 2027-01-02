# SPDX-License-Identifier: MIT
"""AI read tool declaration for ERPNext selling prices (CC-P701)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.selling_price import SellingPriceService

TOOL_PATH = "erpnext_bridge.selling_price_ai_tools"


class SellingPriceArguments(BaseModel):
	"""Arguments for pricing one item the way a quotation prices it."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	customer: str = Field(min_length=1, max_length=140)
	item_code: str = Field(min_length=1, max_length=140)
	qty: str = Field(min_length=1, max_length=40)
	price_list: str = Field(min_length=1, max_length=140)
	transaction_date: str | None = Field(default=None, min_length=10, max_length=10)


def read_selling_price(**arguments) -> dict:
	"""Read the quotation rate. The service checks the caller's permissions like the HTTP endpoint."""
	return SellingPriceService().get_selling_price(**arguments)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for ERPNext selling prices."""
	return [{
		"name": "get_selling_price",
		"description": "Read the quotation rate of one item after ERPNext Price List and Pricing Rule.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.SellingPriceArguments",
		"handler": f"{TOOL_PATH}.read_selling_price",
	}]
