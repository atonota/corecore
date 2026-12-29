# SPDX-License-Identifier: MIT
"""Step, time and cost limit of one conductor request (CC-P365).

One conductor request may call several specialists. The model gateway only limits the
monthly spending of the whole site. This budget adds a shared ceiling for one request:

- `max_steps`: the number of specialist calls, retries and fallbacks included.
- `max_seconds`: the wall time since the request started.
- `max_cost`: the sum of the `_cost` values the specialists report, in the same unit as
  the `max_cost` of a specialist declaration.

The values come from the `ai_conductor_limits` site setting. A missing setting or field
uses the default below. An invalid value fails closed: the conductor answers
`unavailable` and calls neither the model nor a specialist.

The budget is a stopping rule. It is checked before every specialist call. A call that has
started is not interrupted, so the last call may pass the limit. Read calls of one wave start
together only while their declared `max_cost` values still fit in the remaining budget.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Any

LIMITS_CONFIG_KEY = "ai_conductor_limits"
# Proposed first values. The project owner approves them for every site.
DEFAULT_MAX_STEPS = 12
DEFAULT_MAX_SECONDS = 60.0
DEFAULT_MAX_COST = Decimal("1.00")
MAX_STEPS_CEILING = 100
MAX_SECONDS_CEILING = 600.0
MAX_COST_CEILING = Decimal("1000")

STOP_STEPS = "step_limit"
STOP_TIME = "time_limit"
STOP_COST = "cost_limit"
STOP_CODES = (STOP_STEPS, STOP_TIME, STOP_COST)


class InvalidLimitsError(ValueError):
	"""The `ai_conductor_limits` site setting cannot be used."""


@dataclass(frozen=True, slots=True)
class RequestLimits:
	"""Validated limits of one conductor request."""

	max_steps: int = DEFAULT_MAX_STEPS
	max_seconds: float = DEFAULT_MAX_SECONDS
	max_cost: Decimal = DEFAULT_MAX_COST

	@classmethod
	def from_setting(cls, configured: object) -> RequestLimits:
		if configured is None or configured == "":
			return cls()
		if not isinstance(configured, Mapping) or set(configured) - {"max_steps", "max_seconds", "max_cost"}:
			raise InvalidLimitsError("shape")
		return cls(
			max_steps=_steps(configured.get("max_steps", DEFAULT_MAX_STEPS)),
			max_seconds=_seconds(configured.get("max_seconds", DEFAULT_MAX_SECONDS)),
			max_cost=_cost(configured.get("max_cost", DEFAULT_MAX_COST)),
		)

	def public(self) -> dict[str, Any]:
		return {
			"max_steps": self.max_steps,
			"max_seconds": self.max_seconds,
			"max_cost": format(self.max_cost, "f"),
		}


def _steps(raw: object) -> int:
	if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= MAX_STEPS_CEILING:
		raise InvalidLimitsError("max_steps")
	return raw


def _seconds(raw: object) -> float:
	if isinstance(raw, bool) or not isinstance(raw, (int, float)):
		raise InvalidLimitsError("max_seconds")
	seconds = float(raw)
	if not math.isfinite(seconds) or not 0 < seconds <= MAX_SECONDS_CEILING:
		raise InvalidLimitsError("max_seconds")
	return seconds


def _cost(raw: object) -> Decimal:
	if isinstance(raw, (bool, float)) or not isinstance(raw, (int, str, Decimal)):
		raise InvalidLimitsError("max_cost")
	try:
		cost = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
	except InvalidOperation:
		raise InvalidLimitsError("max_cost") from None
	if not cost.is_finite() or not Decimal(0) < cost <= MAX_COST_CEILING:
		raise InvalidLimitsError("max_cost")
	return cost


def read_site_limits(config_reader: Callable[[], Any]) -> RequestLimits:
	"""Read and validate the limits from the site configuration."""
	conf = config_reader()
	configured = conf.get(LIMITS_CONFIG_KEY) if hasattr(conf, "get") else None
	return RequestLimits.from_setting(configured)


class RequestBudget:
	"""Shared, thread-safe step, time and cost counter of one conductor request."""

	def __init__(self, limits: RequestLimits, clock: Callable[[], float] | None = None) -> None:
		self.limits = limits
		self._clock = clock if clock is not None else monotonic
		self._started_at = self._clock()
		self._lock = threading.Lock()
		self._steps = 0
		self._cost = Decimal(0)
		self._stop_code: str | None = None

	@property
	def stop_code(self) -> str | None:
		return self._stop_code

	def check(self) -> str | None:
		"""Return the stop code once a limit is reached. The first reason found stays."""
		with self._lock:
			return self._check_locked()

	def _check_locked(self) -> str | None:
		if self._stop_code is None:
			if self._cost >= self.limits.max_cost:
				self._stop_code = STOP_COST
			elif self._elapsed() >= self.limits.max_seconds:
				self._stop_code = STOP_TIME
			elif self._steps >= self.limits.max_steps:
				self._stop_code = STOP_STEPS
		return self._stop_code

	def begin_call(self) -> str | None:
		"""Count one specialist call. Return the stop code instead when no call may start."""
		with self._lock:
			code = self._check_locked()
			if code is None:
				self._steps += 1
			return code

	def add_cost(self, cost: Decimal) -> None:
		"""Record the cost a specialist reported. It is called from worker threads too."""
		with self._lock:
			self._cost += cost

	def admit(self, declared_costs: Sequence[Decimal]) -> int:
		"""Return how many of the waiting calls may start together. Zero means stop.

		The first call starts when no limit is reached. Each further call starts only when the
		declared maximum costs of the calls started together still fit in the remaining budget
		and a step is left for it.
		"""
		with self._lock:
			if self._check_locked() is not None or not declared_costs:
				return 0
			reserved = self._cost + declared_costs[0]
			admitted = 1
			steps_left = self.limits.max_steps - self._steps
			for declared in declared_costs[1:]:
				if admitted >= steps_left or reserved + declared > self.limits.max_cost:
					break
				reserved += declared
				admitted += 1
			return admitted

	def _elapsed(self) -> float:
		return max(0.0, self._clock() - self._started_at)

	def public(self, reported_cost: Decimal | None = None) -> dict[str, Any]:
		"""Return the limits and the usage. `reported_cost` replaces the counted cost for the user."""
		with self._lock:
			return {
				"limits": self.limits.public(),
				"used": {
					"steps": self._steps,
					"seconds": round(self._elapsed(), 3),
					"cost": format(self._cost if reported_cost is None else reported_cost, "f"),
				},
			}


__all__ = [
	"LIMITS_CONFIG_KEY",
	"STOP_CODES",
	"STOP_COST",
	"STOP_STEPS",
	"STOP_TIME",
	"InvalidLimitsError",
	"RequestBudget",
	"RequestLimits",
	"read_site_limits",
]
