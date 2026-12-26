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
"""

from __future__ import annotations

import json
import os
import re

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
