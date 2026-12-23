# SPDX-License-Identifier: MIT
"""KVKK personal data download request of the signed-in user (G-97, AJA-2493).

Frappe's `Personal Data Download Request` gives the `All` role only read access to its own record,
so a panel account cannot create it. This module creates the record for the session user.
The person never comes from the request. Frappe then builds the file and mails a signed link
to the user's own address. The `All` role reads only its own record (`if_owner`).
"""

import frappe

DOCTYPE = "Personal Data Download Request"


def request_download(user: str) -> dict:
	"""Create a download request for `user`, the session user. Returns only the record name."""
	doc = frappe.get_doc({"doctype": DOCTYPE, "user": user})
	# ignore-permissions: the caller passes only the session user. Frappe grants the `All` role no create right here.
	doc.insert(ignore_permissions=True)
	return {"name": doc.name}
