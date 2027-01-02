# SPDX-License-Identifier: MIT
"""Period and rounding checks on ERPNext's Exchange Rate Revaluation (CC-P681).

ERPNext computes every row in `ExchangeRateRevaluation.calculate_new_account_balance` with the
rate of the posting date. It puts 0 as the new rate when no rate exists, and the document would
then book the whole base balance as a loss. The `validate` hook refuses such a row. The result
below rounds ERPNext's own amounts with `frappe.utils.flt` at the row's field precision, as
ERPNext does. It has no rate lookup and no arithmetic of its own.
"""

from decimal import Decimal

import frappe
from frappe.utils import flt, getdate
from platform_core.sdk.foreign_amount import MissingExchangeRateError

AMOUNT_FIELDS = ("balance_in_base_currency", "new_balance_in_base_currency", "gain_loss")


def revaluation_result(doc) -> dict:
	"""Return the revaluation rows of `doc` as exact decimal text at ERPNext's precision.

	Raises MissingExchangeRateError when a row with a foreign balance has no rate for the period.
	"""
	period_end = getdate(doc.posting_date)
	base_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	rows = []
	for row in doc.accounts:
		if not row.zero_balance and flt(row.balance_in_account_currency) and not flt(row.new_exchange_rate):
			raise MissingExchangeRateError(row.account_currency, base_currency, period_end)
		amounts = {field: _rounded(getattr(row, field, 0), row.precision(field)) for field in AMOUNT_FIELDS}
		rows.append({"account": row.account, "account_currency": row.account_currency, **amounts})
	return {
		"company": doc.company,
		"posting_date": period_end.isoformat(),
		"base_currency": base_currency,
		"rows": rows,
		"total_gain_loss": str(sum((Decimal(r["gain_loss"]) for r in rows), Decimal("0"))),
	}


def validate_revaluation(doc, method=None) -> None:
	"""`doc_events` hook: refuse a revaluation that would book a row without a rate."""
	try:
		revaluation_result(doc)
	except MissingExchangeRateError as missing:
		frappe.throw(
			frappe._("No {0}/{1} exchange rate for {2}. Add a Currency Exchange record first.").format(
				missing.currency, missing.base_currency, missing.on_date.isoformat()
			),
			frappe.ValidationError,
		)


def _rounded(amount, precision: int) -> str:
	"""Round with Frappe's `flt`, as ERPNext stores the field, and keep the exact decimal text."""
	return f"{Decimal(repr(flt(amount, precision))):.{precision}f}"
