# SPDX-License-Identifier: MIT
"""Whitelisted HTTP endpoint that starts a customer journey on an ERPNext Campaign (CC-P709)."""

from __future__ import annotations

import frappe

from erpnext_bridge import campaign_journey


@frappe.whitelist(methods=["POST"])
def start_campaign_journey(
	campaign: str, reference_doctype: str, reference_name: str, start_date: str, sender: str | None = None
) -> dict:
	"""Start the Campaign Email Schedule steps for the Contact behind a Contact or Frappe CRM record."""
	if not frappe.has_permission(campaign_journey.EMAIL_CAMPAIGN, "create"):
		frappe.throw(frappe._("You do not have permission to start a campaign journey."), frappe.PermissionError)
	return campaign_journey.start_journey(frappe, campaign, reference_doctype, reference_name, start_date, sender)
