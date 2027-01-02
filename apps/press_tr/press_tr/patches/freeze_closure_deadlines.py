# SPDX-License-Identifier: AGPL-3.0
"""CC-P762: older closures did not have a published withdrawal deadline."""

from datetime import timedelta

import frappe
from frappe import _

from press_tr.press_identity.closure_periods import DEFAULT_WITHDRAWAL_DAYS, WITHDRAWAL_DAYS, positive_days
from press_tr.press_identity.tenant_erasure import CLOSURE_DOCTYPE, pages


def execute():
	# Press Settings custom fields may not yet be synced during an upgrade.
	stored = frappe.db.get_singles_dict("Press Settings").get(WITHDRAWAL_DAYS)
	try:
		days = DEFAULT_WITHDRAWAL_DAYS if stored in (None, "") else positive_days(stored)
		period = timedelta(days=days)
	except (frappe.ValidationError, OverflowError):
		frappe.log_error(title=_("Organization closure period is invalid", context="press_tr"))
		return
	for row in pages(CLOSURE_DOCTYPE, {}, ["name", "closed_at", "delete_on", "withdraw_until"]):
		if row["delete_on"] and row["closed_at"] and not row["withdraw_until"]:
			try:
				end = row["closed_at"] + period
			except OverflowError:
				frappe.log_error(title=_("Organization closure period is invalid", context="press_tr"))
				continue
			frappe.db.set_value(CLOSURE_DOCTYPE, row["name"], "withdraw_until", end)
