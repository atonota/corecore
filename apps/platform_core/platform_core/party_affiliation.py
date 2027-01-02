# SPDX-License-Identifier: MIT
"""PARTY-03 (CC-P591): a person's dated link to an organization.

Frappe 16 already links a Contact to organizations through its `links` table of Dynamic Link rows
(frappe/contacts/doctype/contact/contact.json, field `links`). A row has no role and no dates.
Three custom fields on Dynamic Link add them. The Contact `validate` hook joins overlapping copies
of the same link, so the same relation is never stored twice. Saves use the caller's permissions.
"""

from __future__ import annotations

import frappe
from frappe import _

from platform_core.sdk.person_affiliation import PersonAffiliation, merge_affiliations

CONTEXT = "platform_core.party"
ROLE, VALID_FROM, VALID_TO = "custom_plt_role", "custom_plt_valid_from", "custom_plt_valid_to"
FIELDS = [
	{
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"insert_after": after,
		"in_list_view": 1,
		"depends_on": "eval:doc.parenttype=='Contact'",
		"description": description,
	}
	for fieldname, label, fieldtype, after, description in (
		(ROLE, "Role", "Data", "link_title", "Role of the person at the organization, e.g. Buyer."),
		(VALID_FROM, "Valid From", "Date", ROLE, "First day of the link. Empty: start unknown."),
		(VALID_TO, "Valid To", "Date", VALID_FROM, "Last day of the link. Empty: still active."),
	)
]


def ensure() -> None:
	"""Create the missing role and date fields on Dynamic Link. A second run changes nothing."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields({"Dynamic Link": FIELDS})


def _affiliation(row) -> PersonAffiliation:
	try:
		return PersonAffiliation(
			row.get("link_doctype"),
			row.get("link_name"),
			row.get(ROLE),
			row.get(VALID_FROM),
			row.get(VALID_TO),
		)
	except ValueError:
		frappe.throw(
			_("Check the organization and the dates of each link.", context=CONTEXT), frappe.ValidationError
		)


def merge_contact_links(doc, method=None) -> None:
	"""`validate` of Contact: one row per relation and overlapping period, with valid dates."""
	rows = list(doc.get("links") or [])
	kept = []
	for index, merged in merge_affiliations([_affiliation(row) for row in rows]):
		rows[index].set(VALID_FROM, merged.valid_from)
		rows[index].set(VALID_TO, merged.valid_to)
		kept.append(rows[index])
	if len(kept) != len(rows):
		doc.set("links", kept)


def _require(doctype: str, right: str, name: str) -> None:
	if not frappe.has_permission(doctype, right, doc=name):
		frappe.throw(_("Not permitted.", context=CONTEXT), frappe.PermissionError)


def record_affiliation(
	contact: str, link_doctype: str, link_name: str, role: str, valid_from, valid_to=None
) -> list[PersonAffiliation]:
	"""Add a dated link to the Contact. The caller may write the Contact and read the organization."""
	_require("Contact", "write", contact)
	_require(link_doctype, "read", link_name)
	doc = frappe.get_doc("Contact", contact)
	row = {"link_doctype": link_doctype, "link_name": link_name, ROLE: role}
	doc.append("links", {**row, VALID_FROM: valid_from, VALID_TO: valid_to})
	doc.save()
	return person_affiliations(contact)


def person_affiliations(contact: str) -> list[PersonAffiliation]:
	"""The Contact's links in row order, each with its role and date range."""
	_require("Contact", "read", contact)
	return [_affiliation(row) for row in frappe.get_doc("Contact", contact).get("links") or []]
