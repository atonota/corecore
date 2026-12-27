# SPDX-License-Identifier: MIT
"""CC-P272: guest endpoint for the language and region suggestion strip.

The endpoint returns the suggestion and its reason. It never redirects and never sets a language.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.net.locale_suggestion import (
	EdgeHeaderGeoRegionProvider,
	GeoRegionProvider,
	LocaleSuggester,
	VisitorRequest,
	site_open_languages,
)

PROVIDER_HOOK = "geo_region_provider"


def resolve_provider(path: str):
	return frappe.get_attr(path)


def region_provider(framework=None) -> GeoRegionProvider:
	"""The last `geo_region_provider` hook builds the provider. Without a hook the edge header is read.

	The hook names a callable that takes the site settings and returns a `GeoRegionProvider`.
	"""
	framework = framework or frappe
	settings = framework.conf or {}
	paths = framework.get_hooks(PROVIDER_HOOK) or []
	if paths:
		provider = resolve_provider(paths[-1])(settings)
		if isinstance(provider, GeoRegionProvider):
			return provider
	return EdgeHeaderGeoRegionProvider.from_settings(settings)


# The reply holds no site record and no session data. It only echoes request headers.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=60, seconds=60, methods=["GET"])
def suggest_locale() -> dict:
	"""Suggest a language and region from Accept-Language and the visitor region. Never redirects."""
	frappe.local.response_headers.update(
		{"Cache-Control": "private, no-store", "Vary": "Accept-Language, User-Agent, Cookie"}
	)
	request = frappe.request
	visitor = VisitorRequest(headers=request.headers, remote_addr=request.remote_addr)
	settings = frappe.conf or {}
	suggester = LocaleSuggester(site_open_languages(settings), region_provider())
	return suggester.suggest(visitor).as_payload()
