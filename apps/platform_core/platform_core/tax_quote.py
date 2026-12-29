"""Price quote: split the discount over the lines, then work out the tax per line (AJA-1757).

The result follows the TaxResult schema in contracts/tax_result.openapi.json (AJA-1756).
Tax is rounded per line, half to even, as the contract's x-rounding says. A quote is a read:
it writes no record, so it needs no idempotency key and has no invoice copy.

The billing country decides the tax. The interface language never does. Callers may pass the
language, but it does not reach the calculation or the result.

This module holds no tax rate. The caller passes a rule table:

    {"<country>": {"<tax class>": {"status": ..., "reason": ..., "rate": "<percent>"}}}

`rules=None` means the tax rule service could not be reached. With `rules_timed_out=True` the
service was too slow: the reason code is then TAX_SERVICE_TIMEOUT, not TAX_SERVICE_UNAVAILABLE.

Amounts are Decimal and leave as decimal text. A float never takes part.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal
from typing import Any

from platform_core.private_countries import is_private_country

CENT = Decimal("0.01")

KNOWN_TAX = {"calculated", "zero_rated", "exempt", "reverse_charge"}
REASONS = {
	"calculated": {"TAX_STANDARD_RATE", "TAX_REDUCED_RATE"},
	"zero_rated": {"TAX_ZERO_RATE_EXPORT", "TAX_ZERO_RATE_GOODS"},
	"exempt": {"TAX_EXEMPT_BY_LAW", "TAX_EXEMPT_CUSTOMER"},
	"reverse_charge": {"TAX_REVERSE_CHARGE_B2B"},
}


def _money(amount: Decimal, currency: str) -> dict[str, str]:
	return {"value": str(amount.quantize(CENT)), "currency": currency}


def _cents(raw_amount: Any) -> Decimal:
	if isinstance(raw_amount, float):
		raise TypeError("amounts must be decimal text, not float")
	amount = Decimal(str(raw_amount))
	if amount != amount.quantize(CENT):
		raise ValueError(f"amount has more than two decimals: {raw_amount}")
	return amount


def split_discount(nets: Sequence[Decimal], discount: Decimal) -> list[Decimal]:
	"""Share the discount by line net. The shares add up to the discount to the cent.

	Each line first gets its share rounded down. The cents left go one by one to the lines
	with the largest cut remainder. On a tie the earlier line wins.
	"""
	total = sum(nets, Decimal(0))
	if discount < 0:
		raise ValueError("discount cannot be negative")
	if discount > total:
		raise ValueError("discount cannot be larger than the total")
	if discount == 0:
		return [Decimal("0.00")] * len(nets)
	exact = [net * discount / total for net in nets]
	shares = [part.quantize(CENT, rounding=ROUND_DOWN) for part in exact]
	left = int((discount - sum(shares, Decimal(0))) / CENT)
	order = sorted(range(len(nets)), key=lambda i: (-(exact[i] - shares[i]), i))
	for index in order[:left]:
		shares[index] += CENT
	return shares


def _status(status: str, reason: str) -> dict[str, str]:
	return {
		"tax_status": status,
		"reason_code": reason,
		"label_key_short": f"tax.status.{status}.short",
		"label_key_long": f"tax.status.{status}.long",
	}


def _withholding(rule: Mapping[str, Any], net: Decimal, tax: Decimal, currency: str) -> dict[str, Any]:
	"""Split rounded VAT or withhold income tax on the discounted net."""
	kind, rate = rule.get("kind"), rule.get("rate")
	if kind not in ("vat", "income"):
		raise ValueError("unknown withholding kind")
	if not isinstance(rate, str) or not re.fullmatch(r"0\.0*[1-9][0-9]*|1(?:\.0+)?", rate):
		raise ValueError("withholding rate must be decimal text above zero and at most one")
	base = tax if kind == "vat" else net
	held = (base * Decimal(rate)).quantize(CENT, rounding=ROUND_HALF_EVEN)
	return {
		"kind": kind,
		"rate": rate,
		"seller_tax": _money(tax - held if kind == "vat" else tax, currency),
		"buyer_tax": _money(held, currency),
		"payable": _money(net + tax - held, currency),
	}


def _tax_line(
	line: Mapping[str, Any],
	net: Decimal,
	currency: str,
	country_rules: Mapping[str, Any] | None,
	service_down: bool,
	buyer_tax_id: str | None,
	timed_out: bool = False,
) -> dict[str, Any]:
	out: dict[str, Any] = {
		"line_id": str(line["line_id"]),
		"description": str(line.get("description", "")),
		"net": _money(net, currency),
		"tax_rate": None,
		"tax": None,
		"gross": None,
	}
	if service_down:
		reason = "TAX_SERVICE_TIMEOUT" if timed_out else "TAX_SERVICE_UNAVAILABLE"
		return {**out, **_status("service_unavailable", reason)}
	if country_rules is None:
		return {**out, **_status("not_calculated", "TAX_UNSUPPORTED_COUNTRY")}

	rule = country_rules.get(line["tax_class"])
	if rule is None:
		raise ValueError(f"no tax rule for class {line['tax_class']!r}")
	status, reason = rule["status"], rule["reason"]
	if status not in KNOWN_TAX or reason not in REASONS[status]:
		raise ValueError(f"rule has a wrong status or reason: {status} {reason}")
	withholding = rule.get("withholding")
	if "withholding" in rule and (status != "calculated" or not isinstance(withholding, Mapping)):
		raise ValueError("withholding requires a calculated line and a rule object")
	if (status == "reverse_charge" or withholding is not None) and not (buyer_tax_id or "").strip():
		return {**out, **_status("not_calculated", "TAX_MISSING_TAX_ID")}

	tax = Decimal("0.00")
	if status in {"calculated", "zero_rated"}:
		rate = Decimal(str(rule["rate"]))
		out["tax_rate"] = str(rule["rate"])
		tax = (net * rate / 100).quantize(CENT, rounding=ROUND_HALF_EVEN)
	if status != "calculated" and tax != 0:
		raise ValueError(f"{status} must have zero tax")
	if withholding is not None:
		out["withholding"] = _withholding(withholding, net, tax, currency)
	out["tax"] = _money(tax, currency)
	out["gross"] = _money(net + tax, currency)
	return {**out, **_status(status, reason)}


def quote(
	lines: Sequence[Mapping[str, Any]],
	*,
	billing_country: str,
	currency: str,
	discount: Any,
	rules: Mapping[str, Mapping[str, Any]] | None,
	buyer_tax_id: str | None = None,
	language: str | None = None,
	rules_timed_out: bool = False,
) -> dict[str, Any]:
	"""Return a quote result that follows the tax result contract. Writes nothing."""
	del language  # The language never decides the tax (contracts/tax-result.md).
	if rules_timed_out and rules is not None:
		raise ValueError("a timed-out rule service has no rule table")
	country = (billing_country or "").strip().upper()
	if not (country.isascii() and country.isalpha() and len(country) == 2):
		# The contract needs two capital ASCII letters on every result.
		raise ValueError("billing country must be two capital ASCII letters")
	if is_private_country(country):
		# A tax service would read the private code as another place (D-20).
		raise ValueError("a private country code cannot be a billing country")
	if not (
		isinstance(currency, str)
		and currency.isascii()
		and currency.isalpha()
		and currency.isupper()
		and len(currency) == 3
	):
		raise ValueError("currency must be three capital ASCII letters")
	if not lines:
		raise ValueError("a quote needs at least one line")

	nets = [_cents(line["net"]) for line in lines]
	shares = split_discount(nets, _cents(discount))
	country_rules = None if rules is None else rules.get(country)
	out_lines = [
		_tax_line(line, net - share, currency, country_rules, rules is None, buyer_tax_id, rules_timed_out)
		for line, net, share in zip(lines, nets, shares, strict=True)
	]

	net_total = sum((Decimal(line["net"]["value"]) for line in out_lines), Decimal(0))
	known = all(line["tax"] is not None for line in out_lines)
	tax_total = sum((Decimal(line["tax"]["value"]) for line in out_lines), Decimal(0)) if known else None
	return {
		"operation": "quote",
		"idempotency_key": None,
		"billing_country": country,
		"currency": currency,
		"lines": out_lines,
		"totals": {
			"net": _money(net_total, currency),
			"tax": None if tax_total is None else _money(tax_total, currency),
			"gross": None if tax_total is None else _money(net_total + tax_total, currency),
		},
		"invoice": None,
	}
