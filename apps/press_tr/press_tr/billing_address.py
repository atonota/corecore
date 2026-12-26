# SPDX-License-Identifier: AGPL-3.0
"""Press sends the full Team and Address documents to create-fc-invoice."""

import re

import frappe
from frappe import _


def _valid_vkn(digits: list[int]) -> bool:
	total = 0
	for position, digit in enumerate(digits[:9]):
		weight = 9 - position
		shifted = (digit + weight) % 10
		if shifted:
			total += (shifted * 2**weight) % 9 or 9
	return -total % 10 == digits[9]


def _valid_tckn(digits: list[int]) -> bool:
	odd = sum(digits[:9:2])
	even = sum(digits[1:9:2])
	return digits[0] != 0 and (7 * odd - even) % 10 == digits[9] and sum(digits[:10]) % 10 == digits[10]


def validate_address(doc, method=None):
	number = doc.tax_id
	if doc.country not in ("Türkiye", "Turkey") or number is None or number == "":
		return
	if isinstance(number, str) and re.fullmatch(r"[0-9]{10,11}", number):
		check = _valid_vkn if len(number) == 10 else _valid_tckn
		if check(list(map(int, number))):
			return
	frappe.throw(_("Enter a valid Turkish tax or identity number.", context="press_tr"))


class BillingAddress:
	def __init__(self, db):
		self.db = db

	def require_for_checkout(self, team: str) -> None:
		# Only the authenticated team's stored link counts, never the provider form.
		row = self.db.get_value("Team", team, ["billing_address", "country"])
		if not row or not row[0]:
			frappe.throw(_("Add a billing address before payment.", context="press_tr"))
		address, country = row
		if not country or self.db.get_value("Address", address, "country") != country:
			frappe.throw(_("The billing address country must match the team country.", context="press_tr"))
