# SPDX-License-Identifier: MIT
"""AI write tool declaration for starting a customer journey on an ERPNext Campaign (CC-P709).

The tool has `kind="write"`, so the shared proposal layer only opens a pending proposal. Nothing
starts until a signed-in human approves it. Without a model the HTTP endpoint keeps working.
"""

from __future__ import annotations

import frappe
from pydantic import BaseModel, ConfigDict, Field

from erpnext_bridge import campaign_journey

TOOL_PATH = "erpnext_bridge.campaign_journey_ai_tools"


class CampaignJourneyArguments(BaseModel):
	"""Arguments for proposing a customer journey on the steps of an ERPNext Campaign."""

	model_config = ConfigDict(strict=True, extra="forbid")
	campaign: str = Field(min_length=1, max_length=140)
	reference_doctype: str = Field(pattern="^(Contact|CRM Deal|CRM Lead)$")
	reference_name: str = Field(min_length=1, max_length=140)
	start_date: str = Field(min_length=10, max_length=10)


def preview_campaign_journey(campaign: str, reference_doctype: str, reference_name: str, start_date: str) -> dict:
	"""Resolve the existing Contact and check permissions without writing anything."""
	contact = campaign_journey.resolve_contact(frappe, reference_doctype, reference_name)
	frappe.get_doc(campaign_journey.CONTACT, contact).check_permission("read")
	frappe.has_permission(campaign_journey.EMAIL_CAMPAIGN, "create", throw=True)
	return {
		"action": "create",
		"summary": f"Start Campaign {campaign} for Contact {contact} on {start_date}",
		"target_doctype": campaign_journey.EMAIL_CAMPAIGN,
		"details": {"contact": contact, "reference_doctype": reference_doctype, "reference_name": reference_name},
	}


def execute_campaign_journey(campaign: str, reference_doctype: str, reference_name: str, start_date: str) -> dict:
	"""Open the Email Campaign in the approving human's session."""
	return campaign_journey.start_journey(frappe, campaign, reference_doctype, reference_name, start_date)


def declarations() -> list[dict]:
	"""Return the AI write tool declaration for starting a campaign journey."""
	return [{
		"name": "start_campaign_journey",
		"description": "Propose starting the steps of an ERPNext Campaign for the existing Contact of a CRM record.",
		"kind": "write",
		"arguments": f"{TOOL_PATH}.CampaignJourneyArguments",
		"preview": f"{TOOL_PATH}.preview_campaign_journey",
		"handler": f"{TOOL_PATH}.execute_campaign_journey",
	}]
