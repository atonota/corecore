# SPDX-License-Identifier: MIT
"""CC-42: busy requests are limited per company.

The tests call `platform_core.api.observability.collect_rum`, the product entry point.
Every company is its own site, so each example gets its own invented site name and counter.
The real `company_rate_limit` code runs. Only Frappe's request state and the shared Redis
counter are replaced by test doubles. The site guard is replaced too, but the tests check that
the endpoint calls it before counting. The trial limit is three requests per company.
When Frappe is not installed, small stand-in modules supply only the imported names.
"""

import importlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
TRIAL_LIMIT = 3
FIXED_NOW = 1_798_200_015.0  # 15 seconds into a 60 second window.


class TooManyRequestsError(Exception):
	pass


class DeniedError(Exception):
	pass


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		PermissionError=DeniedError,
		TooManyRequestsError=TooManyRequestsError,
	)
	package = _module("platform_core")
	package.__path__ = [str(PACKAGE)]
	api = _module("platform_core.api")
	api.__path__ = [str(PACKAGE / "api")]
	observability = _module("platform_core.observability")
	observability.__path__ = [str(PACKAGE / "observability")]
	return {
		"frappe": frappe,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core": package,
		"platform_core.api": api,
		"platform_core.observability": observability,
		"platform_core.observability.rum": _module(
			"platform_core.observability.rum", store=None, clean_beacon=lambda beacon: beacon
		),
	}


def _load():
	names = ("platform_core.api.observability", "platform_core.company_rate_limit")
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


endpoint, limiter_module = _load()


class SharedCounter:
	"""One Redis-like counter shared by every company, like the bench cache."""

	def __init__(self):
		self.counts: dict[str, int] = {}
		self.ttls: dict[str, int] = {}

	def increment(self, key: str, ttl_seconds: int) -> int:
		self.counts[key] = self.counts.get(key, 0) + 1
		self.ttls[key] = ttl_seconds
		return self.counts[key]


class CompanyRateLimitCase(unittest.TestCase):
	def setUp(self):
		self.counter = SharedCounter()
		self.stored: list[tuple[str, dict]] = []
		self.guard_calls: list[str] = []
		self.local = SimpleNamespace(site="", response_headers={})

		def throw(message, exception=Exception):
			raise exception(message)

		def guard(*_args, **_kwargs):
			self.guard_calls.append(self.local.site)

		fake_frappe = SimpleNamespace(
			local=self.local,
			conf={"company_request_limit": TRIAL_LIMIT},
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=DeniedError,
			TooManyRequestsError=TooManyRequestsError,
		)
		limiter = limiter_module.CompanyRateLimiter(self.counter, clock=lambda: FIXED_NOW)
		for patcher in (
			patch.object(limiter_module, "frappe", fake_frappe),
			patch.object(limiter_module, "verify_current_request", guard),
			patch.object(limiter_module, "default_limiter", lambda: limiter),
			patch.object(endpoint.rum, "store", lambda beacon: self.stored.append((self.local.site, beacon))),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def send(self, site: str, number: int):
		self.local.site = site
		self.local.response_headers = {}
		beacon = {"route": f"/panel/cc42-page-{number}", "metrics": {"LCP": 1000 + number}, "sample_rate": 1}
		return endpoint.collect_rum(**beacon)

	def test_fourth_request_from_one_company_gets_retry_after(self):
		"""CC-42-A: the first three requests are handled, the fourth gets a waiting time."""
		site = "cc42-a-first.example.test"
		for number in range(1, 4):
			self.assertEqual(self.send(site, number), {"stored": True})
		self.assertEqual(self.local.response_headers, {})

		with self.assertRaises(TooManyRequestsError) as refused:
			self.send(site, 4)

		self.assertEqual(self.local.response_headers.get("Retry-After"), "45")
		self.assertIn("45 seconds", str(refused.exception))
		self.assertEqual(
			[beacon["route"] for _site, beacon in self.stored],
			[
				"/panel/cc42-page-1",
				"/panel/cc42-page-2",
				"/panel/cc42-page-3",
			],
		)
		self.assertEqual(self.guard_calls, [site] * 4)

	def test_second_company_is_not_refused_because_of_first_company(self):
		"""CC-42-B: the second company's first request is handled while the first is over the limit."""
		busy = "cc42-b-busy.example.test"
		quiet = "cc42-b-quiet.example.test"
		for number in range(1, 4):
			self.send(busy, number)
		with self.assertRaises(TooManyRequestsError):
			self.send(busy, 4)

		self.assertEqual(self.send(quiet, 1), {"stored": True})

		self.assertNotIn("Retry-After", self.local.response_headers)
		self.assertEqual(self.stored[-1][0], quiet)
		quiet_keys = [key for key in self.counter.counts if f":{quiet}:" in key]
		self.assertEqual([self.counter.counts[key] for key in quiet_keys], [1])
		self.assertEqual(self.guard_calls[-1], quiet)


if __name__ == "__main__":
	unittest.main()
