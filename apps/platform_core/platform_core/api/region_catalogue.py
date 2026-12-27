# SPDX-License-Identifier: MIT
"""Country / Region catalogue endpoints (CC-P282). Contract: `contracts/platform_core-region-catalogue.openapi.yaml`.

The catalogue rules and the `BoundaryPolicy` interface are in `platform_core.sdk.region_catalogue`.
Both endpoints only read. Frappe lets only signed in users call them.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from platform_core.sdk import region_catalogue
from platform_core.shell.session_locale import user_country


def _label() -> str:
	return _("Country / Region")


def _translated(entry: dict) -> dict:
	"""Translate country and region names. Subdivision names are proper names in the local language."""
	translated = dict(entry)
	if entry["kind"] in ("country", "region"):
		translated["name"] = _(entry["name"])
	if entry["kind"] == "country":
		translated["macro_region"] = _translated(entry["macro_region"])
		translated["regions"] = [_translated(region) for region in entry["regions"]]
	if entry["kind"] == "subdivision":
		translated["country"] = _translated(entry["country"])
	return translated


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_region_catalogue(code: object = None) -> dict:
	"""Read the Country / Region catalogue, or one country, subdivision or region code.

	Without `code` the answer lists every country, subdivision and region. With `code` the answer
	holds one entry. A country entry carries its UN M.49 macro region.
	"""
	catalogue = region_catalogue.site_catalogue()
	if code is None or code == "":
		listing = catalogue.listing()
		for country in listing["countries"]:
			country["name"] = _(country["name"])
		for region in listing["regions"]:
			region["name"] = _(region["name"])
		return {"label": _label(), **listing}
	try:
		entry = catalogue.lookup(code)
	except region_catalogue.RegionCatalogueError:
		frappe.throw(_("Enter an ISO 3166-1, ISO 3166-2 or UN M.49 code."))
	except region_catalogue.UnknownRegionCodeError:
		frappe.throw(_("The Country / Region catalogue has no such code."), frappe.DoesNotExistError)
	return {"label": _label(), "entry": _translated(entry)}


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_boundary_view() -> dict:
	"""Read the boundary view the site's policy chooses for the current user's own country."""
	try:
		policy_name, policy = region_catalogue.site_boundary_policy()
		view = region_catalogue.boundary_view(user_country(frappe.session.user), policy, policy_name)
	except region_catalogue.RegionCatalogueError:
		frappe.throw(_("The site's boundary policy is not set up correctly."))
	return {"label": _label(), **view.as_dict()}
