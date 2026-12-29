# SPDX-License-Identifier: MIT
"""Billing country, card country and usage country of a purchase (CC-P329).

A price that differs by market invites buying with a billing address of a cheaper country. So the
purchase compares the billing country with the country of the card (its BIN country) and, when
the caller knows it, the country where the product is used.

- A difference never stops the purchase. The purchase gets one "PLT Country Review" record.
- Two different EU countries are not a difference. The EU geo-blocking regulation forbids treating
  a customer in another EU country differently, so no review record is opened.
- When the billing country or the card country is not known, the result is `unknown`. The
  purchase goes on and no review record is opened.

The card country comes from the answer of the payment provider (`cardCountry`). The usage country
is a country code that the caller gives. This module never reads or keeps a network address.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

import frappe

from platform_core import billing_identity

REVIEW_DOCTYPE = "PLT Country Review"
# The field of the provider answer that holds the BIN country of the card.
CARD_COUNTRY_FIELD = "cardCountry"
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")

MATCH = "match"
EU_CROSS_BORDER = "eu_cross_border"
MISMATCH = "mismatch"
UNKNOWN = "unknown"

__all__ = [
	"CARD_COUNTRY_FIELD",
	"REVIEW_DOCTYPE",
	"CountryCheck",
	"card_country_from_answer",
	"compare_countries",
	"eu_countries",
	"review_purchase",
]


@dataclass(frozen=True)
class CountryCheck:
	"""The result of one comparison. `mismatched` names the sides that differ: card, usage."""

	outcome: str
	billing_country: str | None
	card_country: str | None
	usage_country: str | None
	mismatched: tuple[str, ...] = ()

	@property
	def review(self) -> bool:
		return self.outcome == MISMATCH

	def as_dict(self) -> dict[str, Any]:
		return {
			"result": self.outcome,
			"billing_country": self.billing_country,
			"card_country": self.card_country,
			"usage_country": self.usage_country,
			"mismatched": list(self.mismatched),
			"review": self.review,
		}


def eu_countries() -> frozenset[str]:
	"""The EU member states, read from the billing identity contract."""
	return billing_identity.eu_countries()


def country_code(raw_value: Any) -> str | None:
	"""A two letter country code in capitals, or None for anything else."""
	if not isinstance(raw_value, str):
		return None
	code = raw_value.strip().upper()
	return code if COUNTRY_CODE.fullmatch(code) else None


def compare_countries(
	billing_country: Any,
	card_country: Any,
	usage_country: Any = None,
	*,
	eu_members: Collection[str],
) -> CountryCheck:
	"""Compare the countries of one purchase. A pure function: it reads and writes nothing."""
	billing = country_code(billing_country)
	card = country_code(card_country)
	usage = country_code(usage_country)
	if billing is None or card is None:
		return CountryCheck(UNKNOWN, billing, card, usage)
	mismatched = []
	cross_border = False
	for side, country in (("card", card), ("usage", usage)):
		if country is None or country == billing:
			continue
		if billing in eu_members and country in eu_members:
			cross_border = True
		else:
			mismatched.append(side)
	if mismatched:
		verdict = MISMATCH
	elif cross_border:
		verdict = EU_CROSS_BORDER
	else:
		verdict = MATCH
	return CountryCheck(verdict, billing, card, usage, tuple(mismatched))


def card_country_from_answer(payment_answer: Mapping[str, Any] | None) -> str | None:
	"""The card country in the answer of the payment provider, or None when it has none."""
	if not isinstance(payment_answer, Mapping):
		return None
	return country_code(payment_answer.get(CARD_COUNTRY_FIELD))


def review_purchase(
	purchase,
	billing_country: Any,
	payment_answer: Mapping[str, Any] | None,
	usage_country: Any = None,
) -> CountryCheck:
	"""Compare the countries of a saved purchase. Open a review record on a mismatch.

	The check never raises for the customer. The result goes to `country_check` in the response.
	"""
	check = compare_countries(
		billing_country,
		card_country_from_answer(payment_answer),
		usage_country,
		eu_members=eu_countries(),
	)
	frappe.local.response["country_check"] = check.as_dict()
	if check.review:
		# ignore-permissions: the server opens the review for a purchase it has just saved.
		frappe.get_doc(
			{
				"doctype": REVIEW_DOCTYPE,
				"purchase_doctype": purchase.doctype,
				"purchase_name": purchase.name,
				"billing_country": check.billing_country,
				"card_country": check.card_country,
				"usage_country": check.usage_country,
				"mismatched": ", ".join(check.mismatched),
				"status": "Open",
			}
		).insert(ignore_permissions=True)
	return check
