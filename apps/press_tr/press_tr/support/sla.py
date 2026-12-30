# SPDX-License-Identifier: AGPL-3.0
"""CC-P330: contract-bound support response time and service credit, per language and region.

Each customer contract commits to one support window per language. A window is a local wall-clock
range on chosen weekdays in one IANA time zone, or ``"always"`` for every hour. Response time counts
only the elapsed minutes that fall inside the window. Window bounds are resolved on each local date,
so a daylight saving change moves them with the local clock.

The service credit is a pure function of the outage minutes and the contract. The contract sets the
monthly fee, the credit tiers and the credit cap. The credit never exceeds the cap. Amounts are
``Decimal``. Public holidays are out of scope (CC-P330).

This module has no Frappe import. ``SupportSlaService`` receives its contract source through its
constructor. The Press adapter lives in ``press_tr.api.support``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ALWAYS = "always"
CENT = Decimal("0.01")
HUNDRED = Decimal(100)
# A single ticket or outage longer than this is a data error, and it would make the loop unbounded.
MAX_SPAN = timedelta(days=366)
MAX_OUTAGE_MINUTES = 366 * 24 * 60
_CLOCK_TEXT = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")


class SlaContractError(ValueError):
	"""The contract or the request does not describe a valid calculation."""


def _zone(raw: object) -> ZoneInfo:
	if not isinstance(raw, str) or not raw.strip():
		raise SlaContractError("timezone must be an IANA time zone name")
	try:
		return ZoneInfo(raw.strip())
	except (ZoneInfoNotFoundError, ValueError) as error:
		raise SlaContractError("timezone must be an IANA time zone name") from error


def _clock(raw: object, field: str) -> time:
	match = _CLOCK_TEXT.match(raw) if isinstance(raw, str) else None
	if not match:
		raise SlaContractError(f"{field} must be HH:MM")
	return time(int(match.group(1)), int(match.group(2)))


def _money(raw: object, field: str) -> Decimal:
	# Floats are refused: a binary fraction must never become a contract amount.
	if isinstance(raw, bool) or not isinstance(raw, (str, int, Decimal)):
		raise SlaContractError(f"{field} must be a decimal string")
	try:
		amount = Decimal(raw)
	except InvalidOperation as error:
		raise SlaContractError(f"{field} must be a decimal string") from error
	if not amount.is_finite() or amount < 0:
		raise SlaContractError(f"{field} must be a non-negative decimal")
	return amount


def normalize_language(raw: object) -> str:
	if not isinstance(raw, str) or not _LANGUAGE.match(raw.strip().lower().replace("_", "-")):
		raise SlaContractError("language must be a language code such as en or de")
	return raw.strip().lower().replace("_", "-")


def aware(raw: object, field: str) -> datetime:
	"""Read an ISO 8601 instant. A value without an offset is refused, never guessed."""
	if isinstance(raw, str):
		try:
			raw = datetime.fromisoformat(raw.strip())
		except ValueError as error:
			raise SlaContractError(f"{field} must be an ISO 8601 date and time with offset") from error
	if not isinstance(raw, datetime) or raw.utcoffset() is None:
		raise SlaContractError(f"{field} must be an ISO 8601 date and time with offset")
	return raw.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SupportWindow:
	"""Committed support hours of one language: local ``[start, end)`` on ``weekdays`` (Monday is 0)."""

	zone: ZoneInfo
	weekdays: frozenset[int] = frozenset(range(7))
	start: time = time(0)
	end: time | None = None

	def __post_init__(self) -> None:
		if not self.weekdays or not self.weekdays <= frozenset(range(7)):
			raise SlaContractError("days must hold weekday numbers from 0 (Monday) to 6 (Sunday)")
		if self.end is not None and self.end <= self.start:
			raise SlaContractError("end must be later than start")

	@property
	def always_open(self) -> bool:
		return self.end is None and self.start == time(0) and len(self.weekdays) == 7

	@classmethod
	def parse(cls, raw: object) -> SupportWindow:
		if not isinstance(raw, Mapping):
			raise SlaContractError("a language window must be an object")
		zone = _zone(raw.get("timezone"))
		if raw.get("hours") == ALWAYS:
			return cls(zone=zone)
		days = raw.get("days")
		if (
			not isinstance(days, Sequence)
			or isinstance(days, str)
			or any(type(day) is not int for day in days)
		):
			raise SlaContractError("days must be a list of weekday numbers")
		return cls(
			zone=zone,
			weekdays=frozenset(days),
			start=_clock(raw.get("start"), "start"),
			end=_clock(raw.get("end"), "end"),
		)

	def _local_bounds(self, day: date) -> tuple[datetime, datetime]:
		start = datetime.combine(day, self.start, tzinfo=self.zone)
		if self.end is None:
			end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=self.zone)
		else:
			end = datetime.combine(day, self.end, tzinfo=self.zone)
		# Aware datetimes in one zone subtract as wall-clock values. UTC gives the real elapsed time.
		return start.astimezone(UTC), end.astimezone(UTC)

	def open_minutes(self, opened_at: datetime, answered_at: datetime) -> int:
		"""Whole minutes of ``[opened_at, answered_at)`` that fall inside this window."""
		opened_at = aware(opened_at, "opened_at")
		answered_at = aware(answered_at, "answered_at")
		if answered_at < opened_at:
			raise SlaContractError("answered_at cannot be earlier than opened_at")
		if answered_at - opened_at > MAX_SPAN:
			raise SlaContractError("the period cannot be longer than 366 days")
		if self.always_open:
			return int((answered_at - opened_at).total_seconds()) // 60
		day = opened_at.astimezone(self.zone).date()
		last_day = answered_at.astimezone(self.zone).date()
		seconds = 0
		while day <= last_day:
			if day.weekday() in self.weekdays:
				start, end = self._local_bounds(day)
				overlap = (min(end, answered_at) - max(start, opened_at)).total_seconds()
				seconds += max(0, int(overlap))
			day += timedelta(days=1)
		return seconds // 60


@dataclass(frozen=True, slots=True)
class CreditTier:
	"""From ``min_outage_minutes`` on, the credit is ``percent`` of the monthly fee."""

	min_outage_minutes: int
	percent: Decimal


@dataclass(frozen=True, slots=True)
class CreditTerms:
	monthly_fee: Decimal
	cap: Decimal
	tiers: tuple[CreditTier, ...]
	currency: str = "TRY"

	@classmethod
	def parse(cls, raw: object) -> CreditTerms:
		if not isinstance(raw, Mapping):
			raise SlaContractError("credit must be an object")
		raw_tiers = raw.get("tiers")
		if not isinstance(raw_tiers, Sequence) or isinstance(raw_tiers, str):
			raise SlaContractError("credit.tiers must be a list")
		tiers = []
		for raw_tier in raw_tiers:
			if not isinstance(raw_tier, Mapping):
				raise SlaContractError("each credit tier must be an object")
			threshold = raw_tier.get("min_outage_minutes")
			if type(threshold) is not int or threshold < 0:
				raise SlaContractError("min_outage_minutes must be a non-negative integer")
			percent = _money(raw_tier.get("percent"), "percent")
			if percent > HUNDRED:
				raise SlaContractError("percent cannot exceed 100")
			tiers.append(CreditTier(threshold, percent))
		currency = raw.get("currency", "TRY")
		if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
			raise SlaContractError("currency must be a three-letter code")
		return cls(
			monthly_fee=_money(raw.get("monthly_fee"), "monthly_fee"),
			cap=_money(raw.get("cap"), "cap"),
			tiers=tuple(sorted(tiers, key=lambda tier: tier.min_outage_minutes)),
			currency=currency,
		)


def _uncapped_credit(outage_minutes: int, terms: CreditTerms) -> Decimal:
	if type(outage_minutes) is not int or not 0 <= outage_minutes <= MAX_OUTAGE_MINUTES:
		raise SlaContractError("outage_minutes must be a whole number of minutes from 0 to 527040")
	percent = Decimal(0)
	for tier in terms.tiers:
		if outage_minutes >= tier.min_outage_minutes:
			percent = tier.percent
	return (terms.monthly_fee * percent / HUNDRED).quantize(CENT, rounding=ROUND_HALF_UP)


def service_credit(outage_minutes: int, terms: CreditTerms) -> Decimal:
	"""Credit for one outage: the highest reached tier's share of the fee, never above the cap."""
	return min(_uncapped_credit(outage_minutes, terms), terms.cap.quantize(CENT, rounding=ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class SupportContract:
	windows: Mapping[str, SupportWindow]
	credit: CreditTerms

	@classmethod
	def parse(cls, raw: object) -> SupportContract:
		if not isinstance(raw, Mapping):
			raise SlaContractError("the support contract must be an object")
		raw_languages = raw.get("languages")
		if not isinstance(raw_languages, Mapping) or not raw_languages:
			raise SlaContractError("languages must name at least one language window")
		windows = {
			normalize_language(code): SupportWindow.parse(window) for code, window in raw_languages.items()
		}
		return cls(windows=windows, credit=CreditTerms.parse(raw.get("credit")))

	def window(self, language: object) -> SupportWindow:
		code = normalize_language(language)
		if code not in self.windows:
			raise SlaContractError("the contract has no support commitment for this language")
		return self.windows[code]


class SupportContractSource(Protocol):
	def contract(self, team: str) -> Mapping | None:
		"""Return the raw support contract of ``team``, or ``None`` when it has none."""


class MissingSupportContract(LookupError):
	"""The team has no support contract."""


class SupportSlaService:
	"""Calculates response time and service credit against one team's own contract."""

	def __init__(self, source: SupportContractSource) -> None:
		self._source = source

	def _contract(self, team: str) -> SupportContract:
		raw = self._source.contract(team)
		if raw is None:
			raise MissingSupportContract(team)
		return SupportContract.parse(raw)

	def response_time(self, team: str, language: object, opened_at: object, answered_at: object) -> dict:
		contract = self._contract(team)
		code = normalize_language(language)
		minutes = contract.window(code).open_minutes(
			aware(opened_at, "opened_at"), aware(answered_at, "answered_at")
		)
		return {"language": code, "response_minutes": minutes}

	def service_credit(self, team: str, outage_minutes: object) -> dict:
		terms = self._contract(team).credit
		if isinstance(outage_minutes, str) and outage_minutes.isascii() and outage_minutes.isdigit():
			outage_minutes = int(outage_minutes)
		uncapped = _uncapped_credit(outage_minutes, terms)
		credit = service_credit(outage_minutes, terms)
		return {
			"outage_minutes": outage_minutes,
			"credit": str(credit),
			"cap": str(terms.cap.quantize(CENT, rounding=ROUND_HALF_UP)),
			"currency": terms.currency,
			"capped": credit < uncapped,
		}
