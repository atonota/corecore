# SPDX-License-Identifier: AGPL-3.0
"""A plan owns its country prices and snapshots the rate when issued."""

import re
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, localcontext

import frappe

FIELDS = ("country_code", "currency_code", "fixed_price", "usd_rate", "buffer_percent", "rounding_rule")


def check_key(country, currency):
	if not re.fullmatch("[A-Z]{2}", country or "") or not re.fullmatch("[A-Z]{3}", currency or ""):
		frappe.throw(frappe._("Enter a two-letter country and a three-letter currency.", context="press_tr"))


def amount(row, dollars):
	fixed = row.get("fixed_price")
	rate = row.get("usd_rate")
	buffer = row.get("buffer_percent") or "0"
	rule = row.get("rounding_rule") or "Cents"
	if fixed:
		if rate or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", fixed) or buffer != "0":
			frappe.throw(frappe._("Enter a fixed price without a rate or buffer.", context="press_tr"))
		return Decimal(fixed)
	if (
		not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,10})?", rate or "")
		or Decimal(rate) <= 0
		or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,6})?", buffer)
		or rule not in ("Cents", "Whole", "End in .99")
	):
		frappe.throw(frappe._("Check the rate, buffer and rounding rule.", context="press_tr"))
	with localcontext() as ctx:
		ctx.prec = 50
		buffered_price = Decimal(str(dollars or 0)) * Decimal(rate) * (1 + Decimal(buffer) / 100)
		if rule == "End in .99" and buffered_price:
			end = Decimal("0.99")
			return (buffered_price - end).to_integral_value(rounding=ROUND_CEILING) + end
		return buffered_price.quantize(Decimal("1" if rule == "Whole" else "0.01"), rounding=ROUND_HALF_UP)


def validate_prices(doc, before):
	def entries(plan):
		return [tuple(row.get(key) or "" for key in FIELDS) for row in plan.get("regional_prices") or []]

	if before and sorted(entries(before)) != sorted(entries(doc)):
		frappe.throw(frappe._("Create a new plan to change its price.", context="press_tr"))
	seen = set()
	for row in doc.get("regional_prices") or []:
		key = (row.get("country_code"), row.get("currency_code"))
		check_key(*key)
		if key in seen:
			frappe.throw(frappe._("Enter only one price per country and currency.", context="press_tr"))
		seen.add(key)
		amount(row, doc.get("price_usd"))


class PriceBook:
	def __init__(self, get_all):
		self.get_all = get_all

	def apply(self, plans, country, currency):
		check_key(country, currency)
		# list-limit: only rows of the plans already selected for this caller, one per plan.
		rows = self.get_all(
			"PTR Plan Price",
			filters={
				"parenttype": "Site Plan",
				"parentfield": "regional_prices",
				"parent": ["in", [plan["name"] for plan in plans]],
				"country_code": country,
				"currency_code": currency,
			},
			fields=["parent", *FIELDS],
		)
		prices = {row["parent"]: row for row in rows}
		for plan in plans:
			row = prices.get(plan["name"])
			dollars = plan["price_usd"]
			if row and dollars is not None:
				plan.update(currency=currency, price=float(amount(row, dollars)))
			else:
				plan.update(currency="USD", price=dollars)
		return plans
