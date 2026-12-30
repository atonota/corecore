# SPDX-License-Identifier: MIT
"""HTTP entry points for the billing and shipping addresses of a party (PARTY-05, CC-P593).

Contract: `contracts/platform_core-party-address.openapi.yaml`.
The rules are in `platform_core.party_address`.
"""

from __future__ import annotations

import json

import frappe
from frappe import _

from platform_core import party_address

TRANSLATION_CONTEXT = party_address.TRANSLATION_CONTEXT


def _require_user() -> None:
	if frappe.session.user in (None, "", "Guest"):
		frappe.throw(_("Sign in to continue.", context=TRANSLATION_CONTEXT), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def get_preferred_addresses(link_doctype: str, link_name: str) -> dict[str, str | None]:
	"""Return the party's preferred billing and shipping Address names.

	The caller needs the read permission on the party. Address permissions also apply.
	"""
	_require_user()
	if not frappe.has_permission(link_doctype, "read", doc=link_name):
		frappe.throw(_("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	return party_address.preferred_addresses(link_doctype, link_name)


@frappe.whitelist(methods=["POST"])
def update_shipping_address(link_doctype: str, link_name: str, address: dict | str) -> dict:
	"""Set the party's shipping address. The billing address never changes.

	`address` holds the Address fields, as an object or JSON text. The caller needs the write
	permission on the party and the Address permission that the save needs.
	"""
	_require_user()
	if not frappe.has_permission(link_doctype, "write", doc=link_name):
		frappe.throw(_("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	if isinstance(address, str):
		try:
			address = json.loads(address)
		except ValueError:
			frappe.throw(
				_("Address values are required.", context=TRANSLATION_CONTEXT), frappe.ValidationError
			)
	return party_address.update_shipping_address(link_doctype, link_name, address)
