# SPDX-License-Identifier: MIT
"""Turn on the Deal closure that Frappe CRM already ships (CC-P389).

Frappe CRM 16.11 marks a Deal as won when a Sales Order made from the Deal's Quotation is
submitted (`crm.integrations.erpnext.deal_outcomes`). The rule stays off until "ERPNext CRM
Settings" has `close_deals_from_erpnext` with a Won stage, a Lost stage and a loss reason.
This module fills that setting once per site. It copies no CRM code.
"""

import frappe
from frappe import _

SETTINGS = "ERPNext CRM Settings"
# Site default that records the one-time setup, so a later opt-out of the site stays.
DONE_KEY = "erpnext_bridge_crm_deal_closure"
PREFERRED_LOSS_REASON = "Other"


def configure_deal_closure() -> str:
	"""Fill the CRM closure setting once and return what happened."""
	if "crm" not in frappe.get_installed_apps():
		return "no_crm"
	if frappe.db.get_default(DONE_KEY):
		return "already_done"
	if not frappe.get_meta(SETTINGS).has_field("close_deals_from_erpnext"):
		return "unsupported_crm"
	settings = frappe.get_single(SETTINGS)
	# CRM closes Deals only when ERPNext runs on the same site.
	if settings.is_erpnext_in_different_site:
		return "remote_erpnext"
	if not settings.close_deals_from_erpnext:
		won, lost, reason = first_stage("Won"), first_stage("Lost"), loss_reason()
		if not (won and lost and reason):
			return "no_stages"
		settings.update(
			{
				"enabled": 1,
				"close_deals_from_erpnext": 1,
				"won_deal_status": won,
				"lost_deal_status": lost,
				"default_deal_loss_reason": reason,
			}
		)
		# Install and migrate hooks run as Administrator, so the standard checks pass.
		settings.save()
	frappe.db.set_default(DONE_KEY, "1")
	return "configured"


def first_stage(stage_type: str) -> str | None:
	stages = frappe.get_all(
		"CRM Deal Status", filters={"type": stage_type}, pluck="name", order_by="position asc", limit=1
	)
	return stages[0] if stages else None


def loss_reason() -> str | None:
	if frappe.db.exists("CRM Lost Reason", PREFERRED_LOSS_REASON):
		return PREFERRED_LOSS_REASON
	reasons = frappe.get_all("CRM Lost Reason", pluck="name", order_by="name asc", limit=1)
	return reasons[0] if reasons else None


def after_install() -> None:
	setup_deal_closure()


def after_migrate() -> None:
	setup_deal_closure()


def setup_deal_closure() -> None:
	"""A CRM validation error must not stop the install or the migrate."""
	try:
		configure_deal_closure()
	except Exception:
		frappe.log_error(title=_("CRM Deal closure could not be turned on"))
