"""Read the tenant brand of the current site for the shell bootstrap (G-63)."""

import re

import frappe

DOCTYPE = "PLT Tenant Branding"
# Null means the tenant has not defined the value. The panel then keeps the product default.
DEFAULT_BRANDING = {"logo_url": None, "primary_color": None}
# Only a public file of this site. No host, query, fragment, backslash or control character.
# No percent sign either: the browser decodes %2e%2e to a parent folder before it resolves the path.
_LOGO = re.compile(r"/files/[^\x00-\x1f\x7f\\?#%]+")
_COLOR = re.compile(r"#[0-9a-f]{6}")


def safe_logo(address) -> str | None:
	"""Return the address when it is a public file path of this site, otherwise None."""
	if not isinstance(address, str) or not _LOGO.fullmatch(address):
		return None
	if address != address.strip() or ".." in address or "//" in address:
		return None
	return address


def safe_color(color_text) -> str | None:
	"""Return the color as lower-case #rrggbb, otherwise None."""
	if not isinstance(color_text, str):
		return None
	color = color_text.lower()
	return color if _COLOR.fullmatch(color) else None


def read_branding() -> dict:
	"""Brand of the site that serves this request. A site has one record and no other site reads it."""
	stored = frappe.db.get_singles_dict(DOCTYPE)
	return {
		"logo_url": safe_logo(stored.get("logo")),
		"primary_color": safe_color(stored.get("primary_color")),
	}


def site_branding() -> dict:
	"""Brand of the current site through the site cache (CC-196).

	A brand change on this site raises its cache version, so the next request reads the new brand.
	A change on another site leaves this copy alone. The caller gets its own copy.
	"""
	# Imported here: the brand record controllers import this module without the cache.
	from platform_core.shell.cache import site_cache

	return dict(site_cache.get(DOCTYPE, read_branding))
