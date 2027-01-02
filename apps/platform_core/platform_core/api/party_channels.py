# SPDX-License-Identifier: MIT
"""HTTP entry point for the contact channels of a party (PARTY-04, CC-P592).

Contract: `contracts/platform_core-party-channels.openapi.yaml`.
The rules are in `platform_core.party_channels`.
"""

from __future__ import annotations

import frappe
from frappe import _

from platform_core import party_channels

TRANSLATION_CONTEXT = party_channels.TRANSLATION_CONTEXT


@frappe.whitelist(methods=["POST"])
def add_contact_channel(contact: str, kind: str, channel_value: str, primary: int | str | bool = 0) -> dict:
	"""Add an email, phone or mobile number to a Contact. The other channels of the Contact stay.

	With `primary` set the channel becomes the primary one of its kind. The caller needs the write
	permission on the Contact.
	"""
	if frappe.session.user in (None, "", "Guest"):
		frappe.throw(_("Sign in to continue.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	if not frappe.has_permission("Contact", "write", doc=contact):
		frappe.throw(_("Not permitted.", context=TRANSLATION_CONTEXT), frappe.PermissionError)
	flag = str(primary).strip().lower() in ("1", "true")
	return party_channels.add_channel(contact, kind, channel_value, primary=flag)
