# SPDX-License-Identifier: AGPL-3.0
"""CC-P174: the right of a team to use a plan comes from its paid "PTR Subscription Period" records.

A plan payment writes one period (CC-17). ``current`` reads the period that covers a day. The
tenant site reads this right through ``press_tr.renewal.get_subscription_info``.

``grant`` runs in the payment transition, after the period is written. It reads the right back
and checks that it shows the paid plan and the last paid day. When the check fails, the caller
keeps the payment open and sends no "Your plan is active" email.
"""

import frappe

PERIOD_DOCTYPE = "PTR Subscription Period"


class EntitlementError(frappe.ValidationError):
	http_status_code = 503


def current(team, day=None):
	"""Return the plan and the last paid day of the team on ``day``, or ``None``.

	When several paid periods cover the day, the newest period wins.
	"""
	if not team:
		return None
	day = frappe.utils.getdate(day)
	rows = frappe.get_all(
		PERIOD_DOCTYPE,
		filters={"team": team, "period_start": ["<=", day], "period_end": [">=", day]},
		fields=["plan", "period_end"],
		order_by="period_start desc, creation desc",
		limit=1,
	)
	if not rows:
		return None
	return {"plan": rows[0]["plan"], "period_end": frappe.utils.getdate(rows[0]["period_end"])}


def grant(team, plan, period_end):
	"""Check that the team now has ``plan`` until ``period_end``. Raise ``EntitlementError`` if not."""
	right = current(team)
	if not right or right["plan"] != plan or right["period_end"] != frappe.utils.getdate(period_end):
		raise EntitlementError(
			frappe._("The plan could not be opened. Try again in a moment.", context="press_tr")
		)
	return right
