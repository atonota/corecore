# SPDX-License-Identifier: MIT
"""AI read tool declaration for Workstation production capacity verification (CC-P687)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

TOOL_PATH = "erpnext_bridge.capacity_ai_tools"


class WorkstationCapacityArguments(BaseModel):
	"""Arguments for verifying Work Order load against one Workstation calendar and capacity."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	workstation: str = Field(min_length=1, max_length=140)
	from_date: str = Field(min_length=10, max_length=10)
	to_date: str = Field(min_length=10, max_length=10)
	production_plan: str | None = Field(default=None, min_length=1, max_length=140)


def declarations() -> list[dict]:
	"""Return the read-only AI tool declaration that reuses the permission-checked HTTP endpoint."""
	return [{
		"name": "verify_workstation_capacity",
		"description": "Verify Work Order operations against the holidays, working hours and capacity of one ERPNext Workstation.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.WorkstationCapacityArguments",
		"handler": "erpnext_bridge.api.capacity.verify_workstation_capacity",
	}]
