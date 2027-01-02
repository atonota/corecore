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

- When the party's shipping Address is its own record of type Shipping, only that record changes.
- Otherwise a new Address of type Shipping is inserted for the party. This covers an Address of
  another type, one with the billing mark, the party's own primary address field (for example
  Customer.customer_primary_address), one shared with another party, or no shipping Address.
  Frappe then moves the shipping mark to the new record. The billing Address keeps every field.
- A new Address needs the fields that Frappe 16 makes mandatory: `NEW_ADDRESS_FIELDS`.

Saves run with the caller's permissions. No `ignore_permissions` is used.

PARTY-14 (CC-P602): each update appends one `party.address_changed` event for the party to the
shared activity feed (`platform_core.audit_history`). The event holds the party name only, so no
Address field value can be read from the history. Frappe Version keeps its own field history.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe
from frappe import _

from platform_core.audit_history import AuditEvent, append_audit_event

ADDRESS = "Address"
BILLING_MARK = "is_primary_address"
SHIPPING_MARK = "is_shipping_address"
SHIPPING_TYPE = "Shipping"
TRANSLATION_CONTEXT = "platform_core.party"
# Party fields that point at the party's billing address outside the Address marks (ERPNext).
PRIMARY_ADDRESS_FIELDS = {"Customer": "customer_primary_address", "Supplier": "supplier_primary_address"}
# Fields that Frappe 16 makes mandatory on a new Address, besides address_type.
NEW_ADDRESS_FIELDS = ("address_line1", "city", "country")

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
		_check_new_values(values)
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
	event = AuditEvent.activity("party.address_changed", link_doctype, link_name)
	append_audit_event(event, runtime=frappe)
	return {"shipping": shipping.name, "billing": current["billing"]}


def _owns_alone(address, link_doctype: str, link_name: str) -> bool:
	"""True when the Address is only the shipping address of this one party."""
	if address.get("address_type") != SHIPPING_TYPE or address.get(BILLING_MARK):
		return False
	primary_field = PRIMARY_ADDRESS_FIELDS.get(link_doctype)
	if primary_field and frappe.db.get_value(link_doctype, link_name, primary_field) == address.name:
		return False
	links = {(row.get("link_doctype"), row.get("link_name")) for row in address.get("links") or []}
	return links == {(link_doctype, link_name)}


def _check_new_values(values: Mapping[str, object]) -> None:
	missing = [field for field in NEW_ADDRESS_FIELDS if not str(values.get(field) or "").strip()]
	if missing:
		frappe.throw(
			_("These address fields are required: {0}", context=TRANSLATION_CONTEXT).format(
				", ".join(missing)
			),
			frappe.ValidationError,
		)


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
