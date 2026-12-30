"""Market gate: a purchase completes only in an open market (AJA-1768, AJA-1732).

The market is separate from the language. Choosing a German interface does not open the DE
market. The server checks the market on every purchase request.

The open markets come from one setting: `config/open_markets.json`. The product owner changes
only that file. This module holds no market code of its own.

A refused request gets HTTP 422. The error type (`exc_type`) and `market_error.code` carry the
machine-readable code: `MarketRequiredError` for an empty market and `MarketNotOpenError` for a
market that is not open.

CC-P271: a module may declare the markets it opens in (`app_module_markets`). Before a module
opens, `ModuleMarketGate` compares the tenant's billing country and market with that rule.
A refused opening gets HTTP 422 with `ModuleMarketError` and `module_market_error`.
"""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import frappe
from frappe import _

from platform_core import country_check
from platform_core.private_countries import refuse_private_country

SETTING_FILE = Path(__file__).parent / "config" / "open_markets.json"


class MarketRequiredError(frappe.ValidationError):
	"""The purchase request has no market."""

	http_status_code = 422


class MarketNotOpenError(frappe.ValidationError):
	"""The market of the purchase request is not open."""

	http_status_code = 422


def read_setting() -> dict[str, Any]:
	return json.loads(SETTING_FILE.read_text(encoding="utf-8"))


def open_markets() -> list[str]:
	"""Market codes that are open on this platform, in the order of the setting."""
	return list(read_setting()["open_markets"])


def _refuse(error: type[frappe.ValidationError], market: str | None, markets: list[str], message: str):
	frappe.local.response["market_error"] = {
		"code": error.__name__,
		"market": market,
		"open_markets": markets,
	}
	frappe.throw(message, error)


def require_open_market(market: str | None) -> str:
	"""Refuse an empty market or a market that is not open. Return the market code."""
	markets = open_markets()
	code = (market or "").strip()
	if not code:
		_refuse(
			MarketRequiredError,
			None,
			markets,
			_("Choose a market before you buy.", context="platform_core.market_gate"),
		)
	if code not in markets:
		_refuse(
			MarketNotOpenError,
			code,
			markets,
			_("Purchases are not open in this market.", context="platform_core.market_gate"),
		)
	return code


def create_in_open_market(
	doctype: str,
	values: dict[str, Any],
	market: str | None,
	*,
	screening_gate: Any = None,
	screening_input: Any = None,
	billing_country: str | None = None,
	payment_answer: Mapping[str, Any] | None = None,
	usage_country: str | None = None,
):
	"""Create a purchase record only after the market and optional screening checks pass.

	CC-P329: the saved purchase then compares the billing country with the card country of the
	payment answer and the usage country. A mismatch opens a review record and never stops the
	purchase. `country_check` in the response carries the result.
	"""
	require_open_market(market)
	refuse_private_country(billing_country)
	if screening_gate is not None:
		screening_gate.require_clear(screening_input, reference_doctype=doctype)
	doc = frappe.get_doc({**values, "doctype": doctype}).insert()
	country_check.review_purchase(doc, billing_country, payment_answer, usage_country)
	return doc


# CC-P271: a module declares the markets it may open in. The declaration is a hook of the module:
# `app_module_markets = {"allowed_markets": ["TR"], "blocked_markets": []}`.
# The rule only limits a module. It never opens a market and never reads `open_markets`.
MODULE_MARKETS_HOOK = "app_module_markets"
# Tenant settings are Frappe global defaults (see shell/session_locale.py).
TENANT_DEFAULTS = "__default"
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")

NOT_ALLOWED = "market_not_allowed"
BLOCKED = "market_blocked"
UNKNOWN = "market_unknown"


class ModuleMarketError(frappe.ValidationError):
	"""The market rule of the module refuses the tenant's billing country or market."""

	http_status_code = 422


def _country(raw_code: Any) -> str | None:
	code = raw_code.strip().upper() if isinstance(raw_code, str) else ""
	return code if COUNTRY_CODE.fullmatch(code) else None


def _codes(raw_codes: Any) -> tuple[str, ...]:
	if isinstance(raw_codes, str):
		raw_codes = [raw_codes]
	if not isinstance(raw_codes, list | tuple):
		return ()
	return tuple(dict.fromkeys(code for code in map(_country, raw_codes) if code))


@dataclass(frozen=True, slots=True)
class TenantMarket:
	"""Billing country and market of the current tenant. Each may be unknown."""

	billing_country: str | None
	market: str | None

	def codes(self) -> tuple[str, ...]:
		return tuple(code for code in (self.billing_country, self.market) if code)


class TenantMarketReader:
	"""Read the tenant's billing country and market from the site's global defaults."""

	def read(self) -> TenantMarket:
		return TenantMarket(
			billing_country=_country(frappe.db.get_default("billing_country", TENANT_DEFAULTS)),
			market=_country(frappe.db.get_default("market", TENANT_DEFAULTS)),
		)


@dataclass(frozen=True, slots=True)
class ModuleMarketRule:
	"""The `allowed_markets` and `blocked_markets` lists a module declares."""

	allowed_markets: tuple[str, ...] = ()
	blocked_markets: tuple[str, ...] = ()

	@classmethod
	def declared(cls, app: str) -> "ModuleMarketRule":
		declaration = frappe.get_hooks(MODULE_MARKETS_HOOK, app_name=app)
		if not isinstance(declaration, dict):
			return cls()
		return cls(_codes(declaration.get("allowed_markets")), _codes(declaration.get("blocked_markets")))

	def refusal(self, tenant: TenantMarket) -> str | None:
		"""Return why the rule refuses the tenant, or None when the module may open."""
		codes = tenant.codes()
		if any(code in self.blocked_markets for code in codes):
			return BLOCKED
		if not self.allowed_markets:
			return None
		if not codes:
			return UNKNOWN
		if any(code not in self.allowed_markets for code in codes):
			return NOT_ALLOWED
		return None

	def limits(self) -> bool:
		"""A module without both lists opens in every market. Its tenant is never read."""
		return bool(self.allowed_markets or self.blocked_markets)

	def payload(self) -> dict[str, list[str]]:
		return {"allowed_markets": list(self.allowed_markets), "blocked_markets": list(self.blocked_markets)}


class ModuleMarketGate:
	"""Check a module's market rule against the current tenant. The tenant source comes through the constructor."""

	def __init__(self, tenant_reader: TenantMarketReader) -> None:
		if tenant_reader is None or not callable(getattr(tenant_reader, "read", None)):
			raise TypeError("ModuleMarketGate needs a tenant market reader.")
		self._tenant_reader = tenant_reader

	def check_permission(self) -> None:
		"""Only the System Manager reads the market state of the site's modules."""
		frappe.only_for("System Manager")

	def refusal(self, app: str) -> str | None:
		rule = ModuleMarketRule.declared(app)
		return rule.refusal(self._tenant_reader.read()) if rule.limits() else None

	def require_allowed(self, app: str) -> None:
		"""Refuse to open a module whose rule does not allow the tenant. Nothing is written."""
		rule = ModuleMarketRule.declared(app)
		if not rule.limits():
			return
		tenant = self._tenant_reader.read()
		reason = rule.refusal(tenant)
		if reason is None:
			return
		frappe.local.response["module_market_error"] = {
			"code": ModuleMarketError.__name__,
			"module": app,
			"reason": reason,
			"billing_country": tenant.billing_country,
			"market": tenant.market,
			**rule.payload(),
		}
		frappe.throw(
			_(
				"This module is not available in the market of this company.",
				context="platform_core.market_gate",
			),
			ModuleMarketError,
		)

	def closure_preview(self, open_apps: Iterable[str]) -> dict[str, Any]:
		"""List the open modules the rule now refuses. Read only: nothing is closed."""
		tenant = self._tenant_reader.read()
		modules = []
		for app in sorted(open_apps):
			rule = ModuleMarketRule.declared(app)
			reason = rule.refusal(tenant)
			if reason is not None:
				modules.append({"module": app, "reason": reason, **rule.payload()})
		return {
			"read_only": True,
			"billing_country": tenant.billing_country,
			"market": tenant.market,
			"modules": modules,
		}


def module_market_gate() -> ModuleMarketGate:
	"""Build the production gate. It reads the tenant defaults of the current site."""
	return ModuleMarketGate(TenantMarketReader())
