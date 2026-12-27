# SPDX-License-Identifier: MIT
"""Country and region catalogue and the boundary policy interface (CC-P282).

The catalogue table is `contracts/region_catalogue.json`. The app reads its copy in
`config/region_catalogue.json`. It carries three code systems:

- ISO 3166-1 country codes: alpha-2, alpha-3 and numeric.
- ISO 3166-2 subdivision codes, for example TR-34 for Istanbul.
- UN M.49 region codes. A country's macro region is its smallest M.49 region, for example 145
  Western Asia for TR. `parent` links lead up to 001 World.

A map shows disputed borders differently in different countries. The core ships no map data and
calls no map service. A site picks a `BoundaryPolicy`. The policy chooses the boundary view from
the reader's own country. An installed app lists its policy in the `boundary_policies` hook. The
site picks one with the `boundary_policy` setting. A site without a policy shows the neutral view.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Protocol

CATALOGUE_FILE = Path(__file__).resolve().parents[1] / "config" / "region_catalogue.json"
COUNTRY_STANDARD = "ISO 3166-1"
# D-20: ISO has no code for the country. The code comes from the range that ISO leaves to users.
USER_ASSIGNED_STANDARD = "ISO 3166-1 user-assigned"
SUBDIVISION_STANDARD = "ISO 3166-2"
REGION_STANDARD = "UN M.49"
POLICY_HOOK = "boundary_policies"
POLICY_SETTING = "boundary_policy"
NEUTRAL_VIEW = "neutral"
DEFAULT_POLICY = "default"

COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")
SUBDIVISION_CODE = re.compile(r"^[A-Z]{2}-[A-Z0-9]{1,3}$")
REGION_CODE = re.compile(r"^[0-9]{3}$")
VIEW_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class RegionCatalogueError(ValueError):
	"""A code is badly formed, or the boundary policy is missing or broken."""


class UnknownRegionCodeError(LookupError):
	"""A well formed code is not in the catalogue."""


@dataclass(frozen=True, slots=True)
class BoundaryView:
	reader_country: str | None
	view: str
	policy: str

	def as_dict(self) -> dict:
		return {"reader_country": self.reader_country, "view": self.view, "policy": self.policy}


class BoundaryPolicy(Protocol):
	"""Chooses the boundary view a reader sees. `reader_country` is ISO 3166-1 alpha-2 or None."""

	def view_for(self, reader_country: str | None) -> str: ...


class NeutralBoundaryPolicy:
	"""The default: every reader sees the same neutral view."""

	def view_for(self, reader_country: str | None) -> str:
		return NEUTRAL_VIEW


class RegionCatalogue:
	"""Read-only lookups over one catalogue table."""

	def __init__(self, table: Mapping):
		self._countries = dict(table["countries"])
		self._subdivisions = dict(table["subdivisions"])
		self._regions = dict(table["regions"])

	@classmethod
	def from_file(cls, path: Path = CATALOGUE_FILE) -> "RegionCatalogue":
		return cls(json.loads(path.read_text(encoding="utf-8")))

	def region(self, code: str) -> dict:
		record = self._regions.get(code)
		if record is None:
			raise UnknownRegionCodeError(code)
		return {"kind": "region", "code": code, "name": record["name"], "parent": record["parent"], "standard": REGION_STANDARD}

	def region_chain(self, code: str) -> list[dict]:
		"""The region and its parents, smallest first, up to 001 World."""
		chain = []
		while code is not None and len(chain) <= len(self._regions):
			region = self.region(code)
			chain.append(region)
			code = region["parent"]
		return chain

	def country(self, code: str) -> dict:
		record = self._countries.get(code)
		if record is None:
			raise UnknownRegionCodeError(code)
		regions = self.region_chain(record["region"])
		return {
			"kind": "country",
			"code": code,
			"alpha3": record["alpha3"],
			"numeric": record["numeric"],
			"name": record["name"],
			"standard": USER_ASSIGNED_STANDARD if record.get("user_assigned") else COUNTRY_STANDARD,
			"macro_region": regions[0],
			"regions": regions,
		}

	def subdivision(self, code: str) -> dict:
		record = self._subdivisions.get(code)
		if record is None:
			raise UnknownRegionCodeError(code)
		return {
			"kind": "subdivision",
			"code": code,
			"name": record["name"],
			"type": record["type"],
			"standard": SUBDIVISION_STANDARD,
			"country": self.country(record["country"]),
		}

	def lookup(self, raw_code: object) -> dict:
		"""Find a country, subdivision or region code. The code is not case sensitive."""
		code = raw_code.strip().upper() if isinstance(raw_code, str) else ""
		if COUNTRY_CODE.match(code):
			return self.country(code)
		if SUBDIVISION_CODE.match(code):
			return self.subdivision(code)
		if REGION_CODE.match(code):
			return self.region(code)
		raise RegionCatalogueError("Enter an ISO 3166-1, ISO 3166-2 or UN M.49 code.")

	def listing(self) -> dict:
		"""The whole catalogue as flat lists, sorted by code."""
		return {
			"countries": [
				{
					"code": code,
					**{key: record[key] for key in ("alpha3", "numeric", "name", "region")},
					"user_assigned": bool(record.get("user_assigned")),
				}
				for code, record in sorted(self._countries.items())
			],
			"subdivisions": [
				{"code": code, **{key: record[key] for key in ("name", "type", "country")}}
				for code, record in sorted(self._subdivisions.items())
			],
			"regions": [
				{"code": code, "name": record["name"], "parent": record["parent"]}
				for code, record in sorted(self._regions.items())
			],
		}


@cache
def site_catalogue() -> RegionCatalogue:
	"""The catalogue shipped with the app. The file never changes while the app runs."""
	return RegionCatalogue.from_file()


def site_boundary_policy() -> tuple[str, BoundaryPolicy]:
	"""The policy the site chose, with its path. It must be listed by an installed app in the hook."""
	import frappe

	path = (getattr(frappe, "conf", None) or {}).get(POLICY_SETTING)
	if path is None or path == "":
		return DEFAULT_POLICY, NeutralBoundaryPolicy()
	if not isinstance(path, str) or path not in (frappe.get_hooks(POLICY_HOOK) or []):
		raise RegionCatalogueError("The site's boundary policy is not listed by an installed app.")
	factory = frappe.get_attr(path)
	policy = factory() if isinstance(factory, type) else factory
	if not callable(getattr(policy, "view_for", None)):
		raise RegionCatalogueError("The site's boundary policy has no view_for method.")
	return path, policy


def boundary_view(
	reader_country: str | None, policy: BoundaryPolicy, policy_name: str = DEFAULT_POLICY
) -> BoundaryView:
	"""Ask the policy for the reader's view. A view name outside the allowed form is an error."""
	reader = reader_country if isinstance(reader_country, str) and COUNTRY_CODE.match(reader_country) else None
	view = policy.view_for(reader)
	if not isinstance(view, str) or not VIEW_NAME.match(view):
		raise RegionCatalogueError("The boundary policy returned a view name that is not allowed.")
	return BoundaryView(reader_country=reader, view=view, policy=policy_name)
