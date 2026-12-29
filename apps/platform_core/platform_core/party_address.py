# SPDX-License-Identifier: MIT
"""PARTY-05 (CC-P593): billing and shipping addresses of a party stay apart.

Frappe 16 already stores both addresses: an Address links to the party through its Dynamic Link
rows, `is_primary_address` marks the preferred billing address and `is_shipping_address` the
preferred shipping address (frappe/contacts/doctype/address/address.py:50-51). Saving an Address
with one of the marks clears the same mark on the party's other Address
(`validate_preferred_address`, address.py:92-101). This module reads the two marks from there.

The gap is one Address that carries both marks. Frappe has no "update the shipping address"
operation, so a caller edits that shared record and the billing address changes with it.
`update_shipping_address` closes the gap:

- When the party's shipping Address is its own record, only that record changes.
- When it is also the billing Address, or is shared with another party, or is missing, a new
  Address of type Shipping is inserted for the party. Frappe then moves the shipping mark to it.
  The billing Address keeps every field and its billing mark.

Saves run with the caller's permissions. No `ignore_permissions` is used.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe
from frappe import _

ADDRESS = "Address"
BILLING_MARK = "is_primary_address"
SHIPPING_MARK = "is_shipping_address"
SHIPPING_TYPE = "Shipping"
TRANSLATION_CONTEXT = "platform_core.party"

# Address fields a caller may send for a shipping address. The marks, the type and the links stay
# under this module's control, so a shipping update can never touch the billing mark.
ADDRESS_FIELDS = (
	"address_title",
	"address_line1",
	"address_line2",
	"city",
	"county",
	"state",
	"pincode",
	"country",
	"email_id",
	"phone",
	"fax",
)


def preferred_addresses(link_doctype: str, link_name: str) -> dict[str, str | None]:
	"""The party's preferred billing and shipping Address names, read from the two Frappe marks.

	`frappe.get_list` applies the caller's Address permissions. A disabled Address does not count.
	"""
	return {
		"billing": _marked_address(link_doctype, link_name, BILLING_MARK),
		"shipping": _marked_address(link_doctype, link_name, SHIPPING_MARK),
	}


def _marked_address(link_doctype: str, link_name: str, mark: str) -> str | None:
	"""The party's Address with this mark. Frappe keeps one per party (address.py:92-101)."""
	names = frappe.get_list(
		ADDRESS,
		filters=[
			["Dynamic Link", "link_doctype", "=", link_doctype],
			["Dynamic Link", "link_name", "=", link_name],
			["disabled", "=", 0],
			[mark, "=", 1],
		],
		pluck="name",
		order_by="creation asc",
		limit=1,
	)
	return names[0] if names else None


def update_shipping_address(link_doctype: str, link_name: str, values: Mapping[str, object]) -> dict:
	"""Set the party's shipping address to `values` without changing its billing address.

	The caller needs the write permission on the party. Frappe checks the Address permission on
	save. Returns the shipping and billing Address names after the change.
	"""
	_check_values(values)
	if not frappe.has_permission(link_doctype, "write", doc=link_name):
		frappe.throw(_("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	current = preferred_addresses(link_doctype, link_name)
	shipping = frappe.get_doc(ADDRESS, current["shipping"]) if current["shipping"] else None
	if shipping is not None and _owns_alone(shipping, link_doctype, link_name):
		shipping.update(dict(values))
		shipping.save()
	else:
		shipping = frappe.get_doc(
			{
				"doctype": ADDRESS,
				**values,
				"address_type": SHIPPING_TYPE,
				SHIPPING_MARK: 1,
				BILLING_MARK: 0,
				"links": [{"link_doctype": link_doctype, "link_name": link_name}],
			}
		)
		shipping.insert()
	return {"shipping": shipping.name, "billing": current["billing"]}


def _owns_alone(address, link_doctype: str, link_name: str) -> bool:
	"""True when the Address is only the shipping address of this one party."""
	if address.get(BILLING_MARK):
		return False
	links = {(row.get("link_doctype"), row.get("link_name")) for row in address.get("links") or []}
	return links == {(link_doctype, link_name)}


def _check_values(values: object) -> None:
	if not isinstance(values, Mapping) or not values:
		frappe.throw(_("Address values are required.", context=TRANSLATION_CONTEXT), frappe.ValidationError)
	unknown = sorted(str(field) for field in values if field not in ADDRESS_FIELDS)
	if unknown:
		frappe.throw(
			_("These address fields cannot be set here: {0}", context=TRANSLATION_CONTEXT).format(
				", ".join(unknown)
			),
			frappe.ValidationError,
		)
