# SPDX-License-Identifier: MIT
"""CC-42: busy requests are limited per company.

Every company has its own Frappe site. The site guard checks the request first, so the
counter key uses only the verified site. A client field or header cannot pick the counter.
One company's busy traffic never uses up the counter of another company.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Protocol

import frappe

from platform_core.site_guard import normalize_site_name, verify_current_request

# A site may set one limit for every limited endpoint in site_config,
# for example {"company_request_limit": 3}.
LIMIT_CONFIG_KEY = "company_request_limit"
# A site may also set the limit of one endpoint. The endpoint key wins over the general key,
# for example {"company_request_limits": {"platform_core.api.collection.export_list": 30}}.
ENDPOINT_LIMITS_CONFIG_KEY = "company_request_limits"
KEY_PREFIX = "company-rate"
TRANSLATION_CONTEXT = "platform_core.company_rate_limit"


class CounterStore(Protocol):
	"""Shared counter storage. Every application worker must see the same counter."""

	def increment(self, key: str, ttl_seconds: int) -> int:
		"""Add one to `key`, keep it for `ttl_seconds` and return the new count."""


class FrappeCacheCounterStore:
	"""Counter storage on the bench Redis cache."""

	def increment(self, key: str, ttl_seconds: int) -> int:
		cache_key = frappe.cache.make_key(key)
		with frappe.cache.pipeline() as pipe:
			pipe.incr(cache_key)
			pipe.expire(cache_key, ttl_seconds)
			count, _unused = pipe.execute()
		return int(count)


@dataclass(frozen=True)
class Decision:
	allowed: bool
	retry_after: int
	count: int


class CompanyRateLimiter:
	"""Fixed window counter with one key per company, endpoint and window."""

	def __init__(self, store: CounterStore, clock: Callable[[], float] = time.time) -> None:
		self._store = store
		self._clock = clock

	def hit(self, company: str, scope: str, limit: int, seconds: int) -> Decision:
		if not company:
			raise ValueError("company is required")
		if limit < 1 or seconds < 1:
			raise ValueError("limit and seconds must be positive")
		now = self._clock()
		window = int(now // seconds)
		key = f"{KEY_PREFIX}:{company}:{scope}:{window}"
		# The key lives one extra window so a slow clock on one worker still finds it.
		count = self._store.increment(key, seconds * 2)
		window_end = (window + 1) * seconds
		retry_after = max(1, math.ceil(window_end - now))
		return Decision(allowed=count <= limit, retry_after=retry_after, count=count)


def default_limiter() -> CompanyRateLimiter:
	return CompanyRateLimiter(FrappeCacheCounterStore())


def _positive_count(configured: object) -> int | None:
	if isinstance(configured, bool):
		return None
	try:
		configured_count = int(configured)
	except (TypeError, ValueError):
		return None
	return configured_count if configured_count > 0 else None


def configured_limit(default: int, scope: str | None = None) -> int:
	"""Return the limit for `scope`. A positive whole number in site_config wins.

	The endpoint key in `company_request_limits` comes first, then `company_request_limit`.
	"""
	endpoint_limits = frappe.conf.get(ENDPOINT_LIMITS_CONFIG_KEY)
	if scope and isinstance(endpoint_limits, dict):
		endpoint_count = _positive_count(endpoint_limits.get(scope))
		if endpoint_count is not None:
			return endpoint_count
	general_count = _positive_count(frappe.conf.get(LIMIT_CONFIG_KEY))
	return default if general_count is None else general_count


def verified_company() -> str:
	"""Return the company site after the site guard accepted the request."""
	verify_current_request()
	company = normalize_site_name(getattr(frappe.local, "site", None))
	if not company:
		frappe.throw(
			frappe._("This request is not valid for this site.", context="platform_core.site_guard"),
			frappe.PermissionError,
		)
	return company


def enforce(scope: str, limit: int, seconds: int, limiter: CompanyRateLimiter | None = None) -> None:
	"""Count one request for the verified company. Refuse it with 429 once the limit is passed."""
	company = verified_company()
	decision = (limiter or default_limiter()).hit(company, scope, configured_limit(limit, scope), seconds)
	if decision.allowed:
		return
	frappe.local.response_headers["Retry-After"] = str(decision.retry_after)
	frappe.throw(
		frappe._(
			"Too many requests for this company. Try again in {0} seconds.",
			context=TRANSLATION_CONTEXT,
		).format(decision.retry_after),
		frappe.TooManyRequestsError,
	)


def company_rate_limit(*, limit: int, seconds: int) -> Callable:
	"""Endpoint decorator. Place it below `frappe.whitelist` so it runs on every call."""

	def decorator(function: Callable) -> Callable:
		scope = f"{function.__module__}.{function.__qualname__}"

		@wraps(function)
		def wrapper(*args, **kwargs):
			enforce(scope, limit, seconds)
			return function(*args, **kwargs)

		# The default limit and window, so a contract test can compare them with the contract.
		wrapper.company_limit = (limit, seconds)
		return wrapper

	return decorator
