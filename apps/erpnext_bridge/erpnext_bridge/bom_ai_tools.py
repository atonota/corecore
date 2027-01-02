# SPDX-License-Identifier: MIT
"""AI read tool declaration for ERPNext bills of materials (CC-P685)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.bom import ErpnextBomService

TOOL_PATH = "erpnext_bridge.bom_ai_tools"


class BillOfMaterialsArguments(BaseModel):
	"""Arguments for reading the active ERPNext bill of materials of an item."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	item_code: str = Field(min_length=1, max_length=140)
	bom: str | None = Field(default=None, min_length=1, max_length=140)


def read_bill_of_materials(company: str, item_code: str, bom: str | None = None) -> dict:
	"""Read the BOM tree with the same server permission checks as the HTTP endpoint."""
	return ErpnextBomService().get_bill_of_materials(company=company, item_code=item_code, bom=bom)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration for ERPNext bills of materials."""
	return [{
		"name": "get_bill_of_materials",
		"description": "Read the active ERPNext bill of materials of an item with quantities and units.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.BillOfMaterialsArguments",
		"handler": f"{TOOL_PATH}.read_bill_of_materials",
	}]
