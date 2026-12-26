# SPDX-License-Identifier: MIT
"""HTTP entry point for reading billing address form formats by billing country (CC-P265).

Contract: `contracts/platform_core-invoices.openapi.yaml` and `contracts/billing_identity.schema.json`.
No external address validation service is called.
"""

from __future__ import annotations

from typing import Any

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.billing_identity import (
	AddressFormatReadService,
	AddressFormatRepository,
	CONTEXT,
)
from platform_core.identity import site_membership
from platform_core.sdk.genui import ComponentCatalog

ALLOWED_QUERY_KEYS = frozenset({"billing_country", "cmd", "_lang"})


def address_format_read_service(
	*,
	format_repository: AddressFormatRepository | None = None,
	component_catalog: ComponentCatalog | None = None,
) -> AddressFormatReadService:
	"""Compose the billing address format read service with server-side collaborators."""
	return AddressFormatReadService(
		format_repository=format_repository,
		component_catalog=component_catalog,
	)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True, ip_based=False, methods=["GET"])
def get_address_format(billing_country: str = "") -> dict[str, Any]:
	"""Return the ordered fields, required fields, postal code rule and base GenUI components (CC-P265)."""
	caller = getattr(getattr(frappe, "session", None), "user", None)
	if not isinstance(caller, str) or not caller.strip() or caller == "Guest":
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	if not frappe.has_permission("User", "read", doc=caller, user=caller):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	if not site_membership.may_open_session(caller):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)

	query_map = getattr(frappe, "form_dict", None) or {}
	unexpected_keys = set(query_map) - ALLOWED_QUERY_KEYS
	if unexpected_keys:
		frappe.throw(
			frappe._("Unsupported request parameters.", context=CONTEXT),
			frappe.ValidationError,
		)

	return address_format_read_service().read_format(billing_country)
