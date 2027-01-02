# SPDX-License-Identifier: MIT
"""AI read and write tool declarations for ERPNext Pick List serial and batch traces (CC-P698)."""

from __future__ import annotations

import frappe
from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge.pick_list import PICK_LIST_DOCTYPE, ErpnextPickListService

TOOL_PATH = "erpnext_bridge.pick_list_ai_tools"


class PickListTraceArguments(BaseModel):
	"""Arguments for reading a Pick List with real Warehouse, Batch and Serial No traces."""

	model_config = ConfigDict(strict=True, extra="forbid")
	pick_list: str = Field(min_length=1, max_length=140)


class CompletePickListArguments(BaseModel):
	"""Arguments for proposing completion of a draft Pick List at an expected version."""

	model_config = ConfigDict(strict=True, extra="forbid")
	pick_list: str = Field(min_length=1, max_length=140)
	expected_version: str = Field(min_length=1, max_length=140)


def read_pick_list_trace(pick_list: str) -> dict:
	"""Read one Pick List trace with server-side company and document permission checks."""
	return ErpnextPickListService(frappe_module=frappe).get_pick_list_trace(pick_list=pick_list)


def preview_complete_pick_list(pick_list: str, expected_version: str) -> dict:
	"""Preview Pick List completion and trace readiness without writing or submitting records."""
	if not frappe.has_permission(PICK_LIST_DOCTYPE, "submit"):
		frappe.throw(frappe._("You do not have permission to complete pick lists."), frappe.PermissionError)
	traced = ErpnextPickListService(frappe_module=frappe).get_pick_list_trace(pick_list=pick_list)
	return {
		"action": "submit",
		"summary": f"Complete Pick List {traced['name']} ({len(traced['lines'])} rows)",
		"target_doctype": PICK_LIST_DOCTYPE,
		"target_name": traced["name"],
		"target_version": str(expected_version),
		"completable": traced["completable"],
	}


def execute_complete_pick_list(pick_list: str, expected_version: str) -> dict:
	"""Complete the Pick List in the approving human's browser session."""
	return ErpnextPickListService(frappe_module=frappe).complete_pick_list(
		pick_list=pick_list,
		expected_version=expected_version,
	)


def declarations() -> list[dict]:
	"""Return AI read and proposal-only write tool declarations for Pick List traces."""
	return [
		{
			"name": "get_pick_list_trace",
			"description": "Read an ERPNext Pick List with real Warehouse, Batch and Serial No traces per row.",
			"kind": "read",
			"arguments": f"{TOOL_PATH}.PickListTraceArguments",
			"handler": f"{TOOL_PATH}.read_pick_list_trace",
		},
		{
			"name": "complete_pick_list",
			"description": "Propose completing a draft ERPNext Pick List after verifying warehouse serial traces.",
			"kind": "write",
			"destructive": True,
			"versioned": True,
			"arguments": f"{TOOL_PATH}.CompletePickListArguments",
			"preview": f"{TOOL_PATH}.preview_complete_pick_list",
			"handler": f"{TOOL_PATH}.execute_complete_pick_list",
		},
	]
