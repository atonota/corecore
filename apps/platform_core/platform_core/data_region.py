# SPDX-License-Identifier: MIT
"""CC-P270: an organization keeps its data in the one region that `data_region` names.

Each organization has its own site. The site's own `site_config.json` may name a region code:

```json
"data_region": "tr"
```

The bench-wide `common_site_config.json` is not read, so one shared value can never set the region
of every organization. A region code is short lower-case ASCII, for example `eu`, `us` or `tr`.

Three kinds of target report their own region:

- the storage backend that `file_storage` selects (CC-197), through `FileStorage.region`,
- each approved model endpoint in `model_gateway_endpoints` (CC-128), through its `region` entry,
- the backup target that `backup_target` selects, through `BackupTarget.region`.

Without `data_region` every target works as before. With `data_region`, a write to a target whose
region differs, or that reports no region, is refused. A value that is not a region code refuses
every write, so a typing error never opens all regions.

`mismatch_report` lists the targets that do not match. The hand-started command
`bench --site <site> check-data-region` and the endpoint `region_mismatches` show that list. Both
only read: they change no setting. They read `region` of each target, which must not reach it.

Place a new tenant in a data region that may serve its market (CC-P339).

The product owner decided on 26 December 2026: the servers run on Hetzner and Amazon AWS.
The region list is one setting: `config/data_regions.json`. Each region names its provider,
its location, its zone and the markets it may serve. The product owner changes only that file.

A tenant is placed only in a region that lists its market. A region in the tenant's own
country comes first. Otherwise the first listed region wins, so the result does not change
between calls. When no region lists the market, the registration stops with HTTP 422. The
response carries `data_region_error` with the code `DataRegionUnavailableError`.

CC-P345: 152-FZ asks that the personal data of Russian citizens is first written to a database
in Russia. The product owner chose Yandex Cloud on 26 December 2026. The list has one Russian
region for the Russian market. Its entry names a `provider_setting`: the setting
`russia_data_region` gives the provider name and the region ID, for example
`{"provider_name": "Yandex Cloud", "provider_region": "ru-central1"}`. Until that setting is
complete, a Russian tenant's registration stops with `reason` `region_not_set_up`.

No AWS or Yandex Cloud account or server is created here. The module only chooses a region.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frappe
from frappe import _

SETTING = "data_region"
REGION_CODE = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
AUDIT_ROLE = "System Manager"
# What a mismatch entry reports.
MISMATCH, MISSING, INVALID = "region_mismatch", "region_missing", "setting_invalid"


class DataRegionError(frappe.ValidationError):
	"""The `data_region` value is not a region code. Every write to a target is refused."""

	http_status_code = 503


class DataRegionMismatchError(frappe.ValidationError):
	"""The target is outside the organization's data region. Nothing is written to it."""

	http_status_code = 403


def normalize(code) -> str | None:
	"""The region code in lower case, or `None` when `code` is not a region code."""
	if not isinstance(code, str):
		return None
	cleaned = code.strip().lower()
	return cleaned if REGION_CODE.match(cleaned) else None


def own_site_config() -> dict:
	"""The site's own `site_config.json`. The common file of the bench is not read."""
	path = os.path.join(frappe.local.site_path, "site_config.json")
	if not os.path.exists(path):
		return {}
	with open(path, encoding="utf-8") as stream:
		config = json.load(stream)
	return config if isinstance(config, dict) else {}


def configured_value():
	"""The raw `data_region` value of the site's own file, or `None`."""
	setting = own_site_config().get(SETTING)
	return None if setting in (None, "") else setting


def site_region() -> str | None:
	"""The organization's data region, or `None` when it set none."""
	setting = configured_value()
	if setting is None:
		return None
	region = normalize(setting)
	if region is None:
		raise DataRegionError(_("The data region of this organization is not set up correctly."))
	return region


def require_region(name: str, region) -> None:
	"""Refuse a write to target `name` unless its reported `region` is the organization's data region."""
	expected = site_region()
	if expected is None or normalize(region) == expected:
		return
	frappe.throw(
		_("The target {0} is outside the data region {1} of this organization. Nothing was written.").format(
			name, expected
		),
		exc=DataRegionMismatchError,
	)


def _entry(target, name, region, problem) -> dict:
	return {"target": target, "name": name, "region": region, "problem": problem}


def _compare(target, name, region, expected) -> list[dict]:
	reported = normalize(region)
	if reported is None:
		return [_entry(target, name, None, MISSING)]
	if reported != expected:
		return [_entry(target, name, reported, MISMATCH)]
	return []


def _backend_entries(target, setting, build, expected) -> list[dict]:
	if setting is None:
		return []
	name = setting.get("backend") if isinstance(setting, dict) else None
	try:
		backend = build()
		region = backend.region if backend else None
	except Exception:
		# The audit reports a broken setting or backend class. It never stops on one.
		return [_entry(target, name if isinstance(name, str) else None, None, INVALID)]
	return _compare(target, name, region, expected) if backend else []


def _model_entries(config, expected) -> list[dict]:
	# The model gateway reads `ai_data_regions` with its own rule, so the audit uses that rule too.
	from platform_core.model_gateway.residency import _region

	entries = []
	policy = config.get("ai_data_regions")
	if policy is not None:
		if not isinstance(policy, list | tuple) or not policy:
			entries.append(_entry("ai_data_regions", None, None, INVALID))
		else:
			for region in policy:
				code = _region(region)
				if code is None:
					entries.append(_entry("ai_data_regions", None, None, INVALID))
				elif code != expected:
					entries.append(_entry("ai_data_regions", code, code, MISMATCH))
	endpoints = config.get("model_gateway_endpoints")
	if isinstance(endpoints, dict):
		for url in sorted(endpoints):
			setting = endpoints[url]
			region = setting.get("region") if isinstance(setting, dict) else None
			entries += _compare("model_endpoint", url, region, expected)
	return entries


def mismatch_report() -> dict:
	"""The targets whose region differs from `data_region`. Reads only, writes nothing."""
	from platform_core import backup_target, file_storage

	raw = configured_value()
	if raw is None:
		return {"data_region": None, "mismatches": []}
	expected = normalize(raw)
	if expected is None:
		return {"data_region": None, "mismatches": [_entry(SETTING, SETTING, None, INVALID)]}
	# `frappe.conf` holds the model settings, the way the model gateway reads them.
	config = frappe.conf
	entries = _model_entries(config, expected)
	entries += _backend_entries(
		"file_storage", own_site_config().get(file_storage.SETTING), file_storage.configured_storage, expected
	)
	entries += _backend_entries(
		"backup_target",
		own_site_config().get(backup_target.SETTING),
		backup_target.configured_target,
		expected,
	)
	return {"data_region": expected, "mismatches": entries}


@frappe.whitelist(methods=["GET"])
def region_mismatches() -> dict:
	"""Targets outside the organization's data region. `System Manager` only. Read only."""
	frappe.only_for(AUDIT_ROLE)
	if not frappe.has_permission("System Settings", "read"):
		frappe.throw(_("You cannot read the settings of this site."), frappe.PermissionError)
	return mismatch_report()


SETTING_FILE = Path(__file__).parent / "config" / "data_regions.json"


class DataRegionUnavailableError(frappe.ValidationError):
	"""No region of the list may serve the tenant's market."""

	http_status_code = 422


class DataRegionSettingError(frappe.ValidationError):
	"""The region list is not valid. Nothing is placed until it is fixed."""

	http_status_code = 503


def read_setting() -> dict[str, Any]:
	return json.loads(SETTING_FILE.read_text(encoding="utf-8"))


RUSSIA_SETTING = "russia_data_region"
MAX_PROVIDER_NAME = 64


def read_provider_setting(key: str) -> object:
	# Each key is read by its literal name, so the deployment settings scan can list it.
	if key == RUSSIA_SETTING:
		return frappe.conf.get("russia_data_region")
	return None


def _provider_setting(provider: object) -> tuple[str, str] | None:
	"""Return the provider name and region ID of a complete setting, or None."""
	if not isinstance(provider, dict):
		return None
	name = provider.get("provider_name")
	region = normalize(provider.get("provider_region"))
	if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_PROVIDER_NAME:
		return None
	return (name.strip(), region) if region else None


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

	def __init__(
		self,
		setting_reader: Callable[[], dict[str, Any]] | None = None,
		provider_reader: Callable[[str], object] | None = None,
	):
		for reader in (setting_reader, provider_reader):
			if reader is not None and not callable(reader):
				raise TypeError("DataRegionCatalog readers must be callable.")
		self._read = setting_reader or read_setting
		self._read_provider = provider_reader or read_provider_setting

	def _from_setting(self, entry: dict[str, Any]) -> dict[str, Any]:
		"""Fill the provider name, region ID and code of a region whose provider is set up later."""
		key = entry.get("provider_setting")
		if key is None:
			return entry
		if key != RUSSIA_SETTING:
			_invalid(f"a region names the unknown setting {key}")
		configured = _provider_setting(self._read_provider(key))
		if configured is None:
			return {**entry, "code": f"{entry.get('provider')}:{key}", "ready": False}
		name, region = configured
		code = f"{entry.get('provider')}:{region}"
		return {**entry, "code": code, "provider_name": name, "provider_region": region}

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
			entry = self._from_setting(entry)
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
					"provider_name": entry.get("provider_name") or providers[entry["provider"]],
					"provider_region": entry.get("provider_region"),
					"setting": entry.get("provider_setting"),
					"ready": entry.get("ready", True),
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
		"""All set-up regions that may serve the market. The market's own country comes first."""
		code = _country(market)
		if code is None:
			return []
		return [region for region in self._serving(code, self._catalog.regions()) if region["ready"]]

	@staticmethod
	def _serving(code: str, regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
		allowed = [region for region in regions if code in region["markets"]]
		return sorted(allowed, key=lambda region: region["country"] != code)

	def place(self, market: str) -> dict[str, Any]:
		"""Return the region of the tenant. Stop the registration when no region may serve it.

		A region in the market's own country that is not set up yet stops the registration too,
		so the data is never written first to a region in another country (CC-P345).
		"""
		code = _country(market)
		serving = self._serving(code, self._catalog.regions()) if code else []
		own = [region for region in serving if region["country"] == code]
		if own and not any(region["ready"] for region in own):
			self._stop(
				code,
				_(
					"The data region for market {0} is not set up. The registration was stopped. "
					"Set {1} with the provider name and the region ID.",
					context="platform_core.data_region",
				).format(code, own[0]["setting"]),
				reason="region_not_set_up",
				setting=own[0]["setting"],
			)
		allowed = [region for region in serving if region["ready"]]
		if not allowed:
			shown = code or (market.strip() if isinstance(market, str) else None)
			self._stop(
				shown,
				_(
					"There is no data region for market {0}. The registration was stopped. "
					"The tenant's data may not be stored outside the allowed regions.",
					context="platform_core.data_region",
				).format(shown or "?"),
				reason="no_region",
			)
		region = allowed[0]
		return {
			"market": code,
			"data_region": region["code"],
			"provider": region["provider"],
			"provider_name": region["provider_name"],
			"provider_region": region["provider_region"],
			"country": region["country"],
			"location": region["location"],
			"zone": region["zone"],
		}

	@staticmethod
	def _stop(market: str | None, message: str, **detail: str) -> None:
		frappe.local.response["data_region_error"] = {
			"code": DataRegionUnavailableError.__name__,
			"market": market,
			"message": message,
			**detail,
		}
		frappe.throw(message, DataRegionUnavailableError)
