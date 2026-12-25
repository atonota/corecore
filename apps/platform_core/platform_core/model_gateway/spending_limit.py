# SPDX-License-Identifier: MIT
"""Per-company spending limit for the model gateway (CC-146).

Each company runs on its own Frappe site and database. Before any provider call,
the gateway reserves the upper-bound estimated cost against the company's
monthly spending limit under a site lock. When the attempt finishes, the unused
portion of the reservation is refunded so only the settled cost reduces the
available balance. Requests whose estimated cost exceeds the remaining balance
are denied before any provider call and create no additional cost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

import frappe

from platform_core.model_gateway import ledger
from platform_core.model_gateway.policy import Denied

CONFIG_KEY = "model_gateway_spending_limit"
CURRENCY_PATTERN = re.compile(r"[A-Z]{3}\Z")
MONEY_PATTERN = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,9})?\Z")
MAX_WHOLE_AMOUNT = Decimal("1000000000000")


def _parse_limit_amount(raw_amount: object) -> Decimal:
	if type(raw_amount) is int:
		if raw_amount < 0:
			raise Denied(503, "gateway_unavailable")
		parsed = Decimal(raw_amount)
	elif isinstance(raw_amount, Decimal):
		if not raw_amount.is_finite() or raw_amount < 0 or raw_amount.as_tuple().exponent < -9:
			raise Denied(503, "gateway_unavailable")
		parsed = Decimal(0) if raw_amount == 0 else raw_amount
	elif isinstance(raw_amount, str) and MONEY_PATTERN.fullmatch(raw_amount):
		parsed = Decimal(raw_amount)
	else:
		raise Denied(503, "gateway_unavailable")
	if parsed >= MAX_WHOLE_AMOUNT:
		raise Denied(503, "gateway_unavailable")
	return parsed


@dataclass(frozen=True, slots=True)
class SpendingPolicy:
	"""Validated monthly spending limit of one company site."""

	limit: Decimal
	currency: str

	def __post_init__(self) -> None:
		checked_limit = _parse_limit_amount(self.limit)
		if not isinstance(self.currency, str) or not CURRENCY_PATTERN.fullmatch(self.currency):
			raise Denied(503, "gateway_unavailable")
		object.__setattr__(self, "limit", checked_limit)

	@classmethod
	def from_mapping(cls, configured: object) -> SpendingPolicy:
		if not isinstance(configured, dict) or set(configured) != {"limit", "currency"}:
			raise Denied(503, "gateway_unavailable")
		return cls(limit=_parse_limit_amount(configured["limit"]), currency=configured["currency"])


def read_site_spending_config() -> object:
	"""Read the current company site's configured spending limit."""
	try:
		return frappe.conf.get(CONFIG_KEY)
	except (AttributeError, RuntimeError):
		return None


class SiteSpendingPolicySource:
	"""Read and validate the company spending policy from an injected config reader."""

	def __init__(self, config_reader) -> None:
		if not callable(config_reader):
			raise TypeError("SiteSpendingPolicySource requires a callable config_reader.")
		self._config_reader = config_reader

	def applies(self) -> bool:
		configured = self._config_reader()
		return configured not in (None, "", {})

	def read(self) -> SpendingPolicy | None:
		configured = self._config_reader()
		if configured in (None, "", {}):
			return None
		return SpendingPolicy.from_mapping(configured)


class SiteUsageCostStore:
	"""Aggregate settled charges and active reservations for one company site."""

	def __init__(self, usage_reader, clock) -> None:
		if not callable(usage_reader):
			raise TypeError("SiteUsageCostStore requires a callable usage_reader.")
		if not callable(clock):
			raise TypeError("SiteUsageCostStore requires a callable clock.")
		self._usage_reader = usage_reader
		self._clock = clock

	def spent(self, currency_code: str) -> Decimal | None:
		month_start = self._clock().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
		attempts = self._usage_reader(
			{
				"attempted_at": [">=", month_start],
				"result": ["in", ledger.POTENTIALLY_BILLED],
			}
		)
		total_spent = Decimal(0)
		for attempt in attempts:
			if attempt.currency != currency_code:
				return None
			if attempt.result not in ledger.UNSETTLED and attempt.cost_known:
				total_spent += Decimal(str(attempt.cost))
			elif attempt.reservation_known:
				total_spent += Decimal(str(attempt.reserved_cost))
			else:
				return None
		return total_spent


class CompanySpendingLimiter:
	"""Enforce a company's spending limit with pre-call reservation and unused refund."""

	def __init__(self, policy_source, cost_store) -> None:
		if (
			policy_source is None
			or not callable(getattr(policy_source, "applies", None))
			or not callable(getattr(policy_source, "read", None))
		):
			raise TypeError("CompanySpendingLimiter requires a policy_source with applies() and read().")
		if cost_store is None or not callable(getattr(cost_store, "spent", None)):
			raise TypeError("CompanySpendingLimiter requires a cost_store with spent().")
		self._policy_source = policy_source
		self._cost_store = cost_store

	def applies(self) -> bool:
		return bool(self._policy_source.applies())

	def policy(self) -> SpendingPolicy | None:
		return self._policy_source.read()

	def available(self) -> Decimal | None:
		active_policy = self.policy()
		if active_policy is None:
			return None
		current_spent = self._cost_store.spent(active_policy.currency)
		if current_spent is None:
			return Decimal(0)
		remaining_amount = active_policy.limit - current_spent
		return Decimal(0) if remaining_amount < 0 else remaining_amount

	def authorize(self, estimated_cost: Decimal | None, model_currency: str | None) -> Decimal | None:
		active_policy = self.policy()
		if active_policy is None:
			return None
		if model_currency != active_policy.currency or estimated_cost is None or estimated_cost < 0:
			raise Denied(429, "quota_exceeded")
		current_spent = self._cost_store.spent(active_policy.currency)
		if current_spent is None:
			raise Denied(429, "quota_exceeded")
		remaining_amount = active_policy.limit - current_spent
		if remaining_amount <= 0 or estimated_cost > remaining_amount:
			raise Denied(429, "quota_exceeded")
		return remaining_amount - estimated_cost


def for_current_site() -> CompanySpendingLimiter:
	"""Build a CompanySpendingLimiter wired to the current Frappe site."""
	return CompanySpendingLimiter(
		SiteSpendingPolicySource(read_site_spending_config),
		SiteUsageCostStore(
			lambda filters: ledger._usage(filters),
			lambda: ledger.now_datetime(),
		),
	)


def available_spending() -> Decimal | None:
	"""Return the remaining monthly spending balance of the current company site, or None."""
	return for_current_site().available()
