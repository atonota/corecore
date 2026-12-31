# SPDX-License-Identifier: MIT
"""AI read tool declarations for team occupancy verification (CC-P443)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from platform_core.privacy.masking import mask_value

from erpnext_bridge.occupancy import TeamOccupancyService

TOOL_PATH = "erpnext_bridge.occupancy_ai_tools"


class TeamOccupancyArguments(BaseModel):
	"""Arguments for verifying team occupancy from ERPNext tasks, timesheets and work calendars."""

	model_config = ConfigDict(strict=True, extra="forbid")
	company: str = Field(min_length=1, max_length=140)
	from_date: str = Field(min_length=10, max_length=10)
	to_date: str = Field(min_length=10, max_length=10)
	employee: str | None = Field(default=None, min_length=1, max_length=140)
	project: str | None = Field(default=None, min_length=1, max_length=140)


def read_team_occupancy(
	company: str, from_date: str, to_date: str, employee: str | None = None, project: str | None = None
) -> dict:
	"""Read team occupancy with server permission checks and personal e-mail masking."""
	reply = TeamOccupancyService().verify_team_occupancy(
		company=company, from_date=from_date, to_date=to_date, employee=employee, project=project
	)
	for row in reply.get("members", ()):
		if isinstance(row.get("user"), str) and "@" in row["user"]:
			row["user"] = mask_value(row["user"])
	return reply


def declarations() -> list[dict]:
	"""Return read-only AI tool declarations for ERPNext team occupancy verification."""
	return [{
		"name": "verify_team_occupancy",
		"description": "Verify team occupancy from ERPNext tasks, timesheets and country work calendars without scoring staff.",
		"kind": "read",
		"arguments": f"{TOOL_PATH}.TeamOccupancyArguments",
		"handler": f"{TOOL_PATH}.read_team_occupancy",
	}]
