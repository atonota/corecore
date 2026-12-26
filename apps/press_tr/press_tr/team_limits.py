# SPDX-License-Identifier: AGPL-3.0
"""CC-P217 (G-25, SA-4): the spending limit and budget alert of a Turkish team come from lira.

Press v0.154.1 ``Team.create_new`` sets ``apply_limits`` to 1 and ``spending_limit`` to a fixed
100 USD before ``team.insert``. Press compares the limit with plan ``price_usd``, so the limit
stays in US dollars. For a new team in Turkey this ``before_insert`` hook sets ``apply_limits``
to 1 and writes the dollar value of the "Team Spending Limit (TRY)" field of "Press Settings".
The rate is the newest ``PTR Exchange Rate`` record (``press_tr.exchange_rates.current_rate``).

The budget alert works the same way. Press reads ``monthly_alert_threshold`` in US dollars. The
team keeps its lira amount in ``budget_alert_threshold_try``. A new Turkish team gets the
"Budget Alert Threshold (TRY)" of "Press Settings". A later change of the lira amount is
converted again in ``validate``.

The team always opens. When the rate or the lira setting is missing, the new team keeps the
Press limit and System Managers get an email. When the newest rate is older than 3 days, it is
used and System Managers get an email too. The Team Tier table is not changed here.
"""

from decimal import Decimal, InvalidOperation

import frappe
from frappe import _

from press_tr.exchange_rates import _mail_admins, commercial_round, current_rate, rate_warning
from press_tr.pricing import TURKEY_COUNTRY_NAMES

SETTINGS = "Press Settings"
LIMIT_SETTING = "try_team_spending_limit"
ALERT_SETTING = "try_budget_alert_threshold"
ALERT_FIELD = "budget_alert_threshold_try"


def to_usd(amount_try, rate) -> float:
	"""Turn a Turkish lira amount into US dollars with Commercial Rounding."""
	return float(commercial_round(Decimal(str(amount_try)) / Decimal(str(rate))))


def _amount(raw):
	"""Return a lira amount of zero or more, or None when it is empty or not usable."""
	if raw in (None, ""):
		return None
	try:
		amount = Decimal(str(raw))
	except InvalidOperation:
		return None
	return amount if amount.is_finite() and amount >= 0 else None


def set_new_team_limits(doc, method=None):
	if doc.get("country") not in TURKEY_COUNTRY_NAMES:
		return
	doc.apply_limits = 1
	limit = _amount(frappe.db.get_single_value(SETTINGS, LIMIT_SETTING))
	alert = _amount(frappe.db.get_single_value(SETTINGS, ALERT_SETTING))
	if alert:
		doc.budget_alert_threshold_try = float(alert)
	rate = current_rate()
	problems = []
	if not limit:
		problems.append(
			_("The team spending limit in Turkish lira is not set in Press Settings.", context="press_tr")
		)
	warning = rate_warning(rate)
	if warning:
		problems.append(warning)
	if rate is not None:
		if limit:
			doc.spending_limit = to_usd(limit, rate["rate"])
		if alert:
			doc.monthly_alert_threshold = to_usd(alert, rate["rate"])
	if problems:
		_warn_operators(doc, problems)


def convert_budget_alert_threshold(doc, method=None):
	"""Convert a changed lira alert amount of an existing team. New teams are set before insert."""
	before = doc.get_doc_before_save()
	if before is None or before.get(ALERT_FIELD) == doc.get(ALERT_FIELD):
		return
	raw = doc.get(ALERT_FIELD)
	if raw in (None, "", 0):
		return
	amount = _amount(raw)
	if amount is None:
		frappe.throw(_("Enter a budget alert amount of zero or more.", context="press_tr"))
	rate = current_rate()
	if rate is None:
		frappe.throw(_("No Turkish lira rate is recorded yet.", context="press_tr"))
	doc.monthly_alert_threshold = to_usd(amount, rate["rate"])


def _warn_operators(doc, problems):
	title = _("New team limit needs a check", context="press_tr")
	message = "\n".join(
		[
			_(
				"Team {0} was opened. Its limit may not be the Turkish lira amount. Check the team limit.",
				context="press_tr",
			).format(doc.get("user") or doc.get("name") or ""),
			*problems,
		]
	)
	frappe.log_error(title=title, message=message)
	_mail_admins(title, message)
