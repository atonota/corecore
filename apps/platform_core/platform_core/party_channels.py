# SPDX-License-Identifier: MIT
"""PARTY-04 (CC-P592): a party keeps several contact channels on its Frappe Contact.

Frappe 16 already stores the channels in the Contact child tables: `email_ids` (Contact Email) and
`phone_nos` (Contact Phone). On save `set_primary_email` and `set_primary` copy the marked row to
`email_id`, `phone` and `mobile_no` and refuse two marked rows (frappe/contacts/doctype/contact/
contact.py). No new channel table is made here.

The gap is the change of the primary channel. Frappe's `add_email(..., is_primary=1)` keeps the old
mark, so the save fails, and setting `email_id` alone is overwritten by the child table. A caller who
clears the table to start again loses the second channel. `add_channel` closes the gap: it adds the
row when it is new, moves the mark to it and keeps every other row. A value is checked before the
save: an email follows the SDK address rules, a phone holds 7 to 15 digits.

The save runs with the caller's permissions. No `ignore_permissions` is used.
"""

from __future__ import annotations

import re

import frappe
from frappe import _

from platform_core.sdk.idn import InvalidEmailError, parse_email

TRANSLATION_CONTEXT = "platform_core.party"
# kind: (child table, value field, primary mark, Contact field that Frappe fills from the mark)
CHANNELS = {
	"email": ("email_ids", "email_id", "is_primary", "email_id"),
	"phone": ("phone_nos", "phone", "is_primary_phone", "phone"),
	"mobile": ("phone_nos", "phone", "is_primary_mobile_no", "mobile_no"),
}
_PHONE = re.compile(r"\+?[0-9 ()\-.]+")


def add_channel(contact: str, kind: str, channel_value: object, primary: bool = False) -> dict:
	"""Add a channel to the Contact, or find the same one, and optionally make it the primary one.

	Returns the primary email, phone and mobile number of the Contact after the save.
	"""
	if kind not in CHANNELS:
		_refuse(_("Unknown contact channel: {0}", context=TRANSLATION_CONTEXT).format(kind))
	text = _checked_value(kind, channel_value)
	if not frappe.has_permission("Contact", "write", doc=contact):
		frappe.throw(_("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	table, field, mark, _target = CHANNELS[kind]
	doc = frappe.get_doc("Contact", contact)
	rows = doc.get(table) or []
	row = next((row for row in rows if _same(kind, row.get(field), text)), None)
	if row is None:
		row = doc.append(table, {field: text, mark: 0})
	if primary:
		for other in doc.get(table):
			other.set(mark, 0)
		row.set(mark, 1)
	doc.save()
	return {target: doc.get(target) for _t, _f, _m, target in CHANNELS.values()}


def _checked_value(kind: str, channel_value: object) -> str:
	text = channel_value.strip() if isinstance(channel_value, str) else ""
	if kind == "email":
		try:
			parse_email(text)
		except InvalidEmailError:
			_refuse(_("Enter a valid email address.", context=TRANSLATION_CONTEXT))
	elif not _PHONE.fullmatch(text) or not 7 <= sum(char.isdigit() for char in text) <= 15:
		_refuse(_("Enter a valid phone number.", context=TRANSLATION_CONTEXT))
	return text


def _same(kind: str, stored: object, text: str) -> bool:
	stored = (stored or "").strip()
	return stored.lower() == text.lower() if kind == "email" else stored == text


def _refuse(message: str) -> None:
	frappe.throw(message, frappe.ValidationError)
