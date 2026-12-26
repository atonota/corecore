# SPDX-License-Identifier: MIT
"""Place a new tenant in a data region that may serve its market (CC-P339).

The product owner decided on 26 December 2026: the servers run on Hetzner and Amazon AWS.
The region list is one setting: `config/data_regions.json`. Each region names its provider,
its location, its zone and the markets it may serve. The product owner changes only that file.

A tenant is placed only in a region that lists its market. A region in the tenant's own
country comes first. Otherwise the first listed region wins, so the result does not change
between calls. When no region lists the market, the registration stops with HTTP 422. The
response carries `data_region_error` with the code `DataRegionUnavailableError`. Russia has no
region on either provider, so a Russian tenant is refused this way.

No AWS account or server is created here. The module only chooses a region from the list.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frappe
from frappe import _

SETTING_FILE = Path(__file__).parent / "config" / "data_regions.json"


class DataRegionUnavailableError(frappe.ValidationError):
	"""No region of the list may serve the tenant's market."""

	http_status_code = 422


class DataRegionSettingError(frappe.ValidationError):
	"""The region list is not valid. Nothing is placed until it is fixed."""

	http_status_code = 503


def read_setting() -> dict[str, Any]:
	return json.loads(SETTING_FILE.read_text(encoding="utf-8"))


def _country(code: object) -> str | None:
	"""Return an upper case two letter country code, or None."""
	if not isinstance(code, str):
		return None
	cleaned = code.strip().upper()
	if len(cleaned) != 2 or not cleaned.isascii() or not cleaned.isalpha():
		return None
	return cleaned


def _invalid(reason: str):
	frappe.throw(
		_("The data region list is not valid: {0}", context="platform_core.data_region").format(reason),
		DataRegionSettingError,
	)


class DataRegionCatalog:
	"""The regions of the setting, checked once when they are read."""

	def __init__(self, setting_reader: Callable[[], dict[str, Any]] | None = None):
		if setting_reader is not None and not callable(setting_reader):
			raise TypeError("DataRegionCatalog setting_reader must be callable.")
		self._read = setting_reader or read_setting

	def regions(self) -> list[dict[str, Any]]:
		setting = self._read()
		if not isinstance(setting, dict):
			_invalid("the setting is not an object")
		providers = setting.get("providers")
		entries = setting.get("regions")
		if not isinstance(providers, dict) or not providers:
			_invalid("no provider")
		if not isinstance(entries, list) or not entries:
			_invalid("no region")
		seen = set()
		regions = []
		for entry in entries:
			if not isinstance(entry, dict):
				_invalid("a region is not an object")
			code = entry.get("code")
			if not isinstance(code, str) or not code.strip():
				_invalid("a region has no code")
			if code in seen:
				_invalid(f"region {code} is listed twice")
			seen.add(code)
			if entry.get("provider") not in providers:
				_invalid(f"region {code} has an unknown provider")
			country = _country(entry.get("country"))
			markets = entry.get("markets")
			if country is None or not isinstance(markets, list):
				_invalid(f"region {code} has no country or no market list")
			market_codes = [_country(market) for market in markets]
			if any(market is None for market in market_codes):
				_invalid(f"region {code} lists a market that is not a country code")
			regions.append(
				{
					"code": code,
					"provider": entry["provider"],
					"provider_name": providers[entry["provider"]],
					"provider_region": entry.get("provider_region"),
					"location": entry.get("location"),
					"country": country,
					"zone": entry.get("zone"),
					"markets": tuple(market_codes),
				}
			)
		return regions


class TenantPlacement:
	"""Choose the data region of a new tenant from its market."""

	def __init__(self, catalog: DataRegionCatalog | None = None):
		self._catalog = catalog or DataRegionCatalog()

	def candidates(self, market: str) -> list[dict[str, Any]]:
		"""All regions that may serve the market. The market's own country comes first."""
		code = _country(market)
		if code is None:
			return []
		allowed = [region for region in self._catalog.regions() if code in region["markets"]]
		return sorted(allowed, key=lambda region: region["country"] != code)

	def place(self, market: str) -> dict[str, Any]:
		"""Return the region of the tenant. Stop the registration when no region may serve it."""
		allowed = self.candidates(market)
		if not allowed:
			code = _country(market) or (market.strip() if isinstance(market, str) else None)
			message = _(
				"There is no data region for market {0}. The registration was stopped. "
				"The tenant's data may not be stored outside the allowed regions.",
				context="platform_core.data_region",
			).format(code or "?")
			frappe.local.response["data_region_error"] = {
				"code": DataRegionUnavailableError.__name__,
				"market": code,
				"message": message,
			}
			frappe.throw(message, DataRegionUnavailableError)
		region = allowed[0]
		return {
			"market": _country(market),
			"data_region": region["code"],
			"provider": region["provider"],
			"location": region["location"],
			"zone": region["zone"],
		}
