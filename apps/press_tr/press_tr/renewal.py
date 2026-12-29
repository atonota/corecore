# SPDX-License-Identifier: AGPL-3.0
"""Keep the last paid day on the team subscription. Press invoice dates are inclusive."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.rate_limiter import rate_limit
from press.api.developer.marketplace import DeveloperApiHandler

from press_tr import entitlement
from press_tr.press_identity.customer import team_admin


@frappe.whitelist(methods=["POST"])
def stop_renewal(subscription: str) -> dict:
	if frappe.session.user == "Guest":
		raise frappe.PermissionError
	team = team_admin({"subscription"})
	doc = frappe.get_doc("Subscription", subscription, for_update=True)
	if doc.team != team.name or doc.document_type != "Marketplace App":
		raise frappe.PermissionError
	if not doc.nonrenewal_period_end:
		invoice = team.get_upcoming_invoice(for_update=True)
		if not doc.enabled or not invoice:
			raise frappe.PermissionError
		doc.nonrenewal_period_end = invoice.period_end
		# ignore-permissions: team_admin verified the owner or admin and the locked record belongs to that team.
		doc.save(ignore_permissions=True)
	return {"renew": False, "period_end": doc.nonrenewal_period_end}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=1200, seconds=60)
def get_subscription_info(secret_key: str) -> dict:
	"""Extend the authenticated Press response without exposing the invoice or team.

	CC-P174: a paid "PTR Subscription Period" of the team decides the plan and the last paid day.
	"""
	if not secret_key or set(frappe.form_dict) - {"cmd", "secret_key"}:
		raise frappe.PermissionError
	marketplace = DeveloperApiHandler(secret_key)
	plan_status = marketplace.get_subscription_info()
	last_day = marketplace.app_subscription_doc.nonrenewal_period_end
	if last_day:
		end = frappe.utils.getdate(last_day) + timedelta(days=1)
		plan_status["access_ends_at"] = datetime.combine(
			end, time.min, ZoneInfo("Europe/Istanbul")
		).timestamp()
		if frappe.utils.getdate() >= end:
			plan_status["enabled"] = 0
	right = entitlement.current(marketplace.app_subscription_doc.team)
	if right:
		end = right["period_end"] + timedelta(days=1)
		plan_status["plan"] = right["plan"]
		plan_status["enabled"] = 1
		plan_status["period_end"] = right["period_end"].isoformat()
		plan_status["access_ends_at"] = datetime.combine(
			end, time.min, ZoneInfo("Europe/Istanbul")
		).timestamp()
	return plan_status


class SubscriptionPeriod:
	def create_usage_record(self, date=None):
		"""Stop before Press can open another invoice, including on repeated billing runs."""
		if self.nonrenewal_period_end:
			last_day = frappe.utils.getdate(self.nonrenewal_period_end)
			if frappe.utils.getdate() > last_day:
				if self.enabled:
					self.enabled = 0
					self.save()
				return None
			if date and frappe.utils.getdate(date) > last_day:
				return None
		return super().create_usage_record(date=date)
