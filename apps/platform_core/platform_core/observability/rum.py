"""G-149 and CC-P318: first-party real user monitoring (RUM). The collection point keeps no personal data.

The browser sends web-vitals values with a route template, such as `/panel/leave-application/:name`,
and optional `locale` and `market` tags from the open language and open market lists.
A beacon with any other field or an unlisted tag is refused. The server never adds the user,
the IP address or the browser name. Each beacon becomes one JSON line in the `platform_core.rum`
log, which DevOps forwards to Grafana for p75 and p95 views. No third party receives the data.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Iterable
from pathlib import Path

import frappe
from frappe import _

from platform_core import market_gate

# Upper bounds stop broken or hostile values. Durations are milliseconds; CLS has no unit.
METRICS = {"LCP": 120_000, "INP": 120_000, "FCP": 120_000, "TTFB": 120_000, "CLS": 100}
NAVIGATION_TYPES = {"navigate", "reload", "back-forward", "back-forward-cache", "prerender", "restore"}
FIELDS = {"route", "metrics", "sample_rate", "navigation_type", "locale", "market"}
ROUTE_MAX = 200
# A route template has lowercase words or `:parameter` segments. Digits, dots, `@`, `?` and `#` are
# refused, so a record name, an e-mail address or a query cannot pass as a route.
ROUTE = re.compile(r"/(?:(?:[a-z][a-z_-]*|:[a-z][a-z_]*)(?:/(?:[a-z][a-z_-]*|:[a-z][a-z_]*))*)?")
LOCALE_TAG = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
MARKET_CODE = re.compile(r"^[A-Z]{2}$")
LOCALES_FILENAME = "locales.json"
FALLBACK_OPEN_LANGUAGES = ("en", "tr")
LOGGER = "platform_core.rum"


def refuse(message: str):
	frappe.throw(_(message), frappe.ValidationError)


def number(candidate) -> bool:
	return type(candidate) in (int, float) and math.isfinite(candidate)


def open_languages() -> tuple[str, ...]:
	"""Read the open languages from `contracts/locales.json` without duplicating the contract."""
	here = Path(__file__).resolve()
	for ancestor in (here.parents[2], here.parents[3], here.parents[4]):
		candidate = ancestor / "contracts" / LOCALES_FILENAME
		if candidate.is_file():
			contract = json.loads(candidate.read_text(encoding="utf-8"))
			return tuple(contract["open_languages"])
	return FALLBACK_OPEN_LANGUAGES


def open_markets() -> tuple[str, ...]:
	"""Read the open market codes from the shared market gate setting."""
	return tuple(market_gate.open_markets())


class RumBeaconCleaner:
	"""Validate one RUM beacon against the contract and the injected open language/market lists."""

	def __init__(
		self,
		*,
		open_languages: Callable[[], Iterable[str]] = open_languages,
		open_markets: Callable[[], Iterable[str]] = open_markets,
	) -> None:
		if not callable(open_languages) or not callable(open_markets):
			raise TypeError("RumBeaconCleaner requires callable open_languages and open_markets providers.")
		self._open_languages = open_languages
		self._open_markets = open_markets

	def clean(self, beacon) -> dict:
		"""Return the beacon with checked fields. Raise ValidationError for anything else."""
		if not isinstance(beacon, dict):
			refuse("The RUM beacon must be a JSON object.")
		if set(beacon) - FIELDS:
			refuse("The RUM beacon has a field that is not allowed.")
		route = beacon.get("route")
		if not isinstance(route, str) or len(route) > ROUTE_MAX or not ROUTE.fullmatch(route):
			refuse("The route must be a route template, such as /panel/leave-application/:name.")
		metrics = beacon.get("metrics")
		if not isinstance(metrics, dict) or not metrics or set(metrics) - set(METRICS):
			refuse("Send at least one of LCP, INP, CLS, FCP and TTFB.")
		for name, metric_value in metrics.items():
			if not number(metric_value) or not 0 <= metric_value <= METRICS[name]:
				refuse("A metric value is out of range.")
		sample_rate = beacon.get("sample_rate", 1.0)
		if not number(sample_rate) or not 0 < sample_rate <= 1:
			refuse("The sample rate must be above 0 and at most 1.")
		record: dict[str, object] = {
			"route": route,
			"metrics": dict(metrics),
			"sample_rate": float(sample_rate),
		}
		if "navigation_type" in beacon:
			navigation_type = beacon["navigation_type"]
			if not isinstance(navigation_type, str) or navigation_type not in NAVIGATION_TYPES:
				refuse("The navigation type is not known.")
			record["navigation_type"] = navigation_type
		if "locale" in beacon:
			locale = beacon["locale"]
			allowed_languages = set(self._open_languages())
			if (
				not isinstance(locale, str)
				or not LOCALE_TAG.fullmatch(locale)
				or locale.split("-", 1)[0] not in allowed_languages
			):
				refuse("The RUM locale is not open.")
			record["locale"] = locale
		if "market" in beacon:
			market = beacon["market"]
			allowed_markets = set(self._open_markets())
			if not isinstance(market, str) or not MARKET_CODE.fullmatch(market) or market not in allowed_markets:
				refuse("The RUM market is not open.")
			record["market"] = market
		return record


_DEFAULT_CLEANER = RumBeaconCleaner()


def clean_beacon(beacon) -> dict:
	"""Return the beacon with checked values. Raise ValidationError for anything else."""
	return _DEFAULT_CLEANER.clean(beacon)


def store(record: dict) -> None:
	"""Write one JSON line. The line has only the cleaned beacon fields."""
	logger = frappe.logger(LOGGER, allow_site=True)
	# Frappe logs only errors outside the dev server. The RUM log is data, so it keeps INFO lines.
	logger.setLevel(logging.INFO)
	logger.info(json.dumps(record, sort_keys=True))
