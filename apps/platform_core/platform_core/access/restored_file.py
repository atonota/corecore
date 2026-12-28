# SPDX-License-Identifier: MIT
"""A private file requested by its direct address, as one member (CC-15).

The restore drill (`deploy/restore_drill.py`) calls this with `bench execute` on the source
site and on the restored site. Both answers are compared, so a restore that loses a file or
its sharing is seen.

The request takes the same gate as the address `/private/files/...`. Frappe serves that address
with `frappe.utils.response.download_private_file`. It asks `find_file_by_url`, which keeps only
the files that the session user may download (`File.is_downloadable`). A guest is refused before
that. `bench execute` runs as Administrator, so the user is switched for the request and switched
back after it.

The function is not whitelisted. No web request can reach it.
"""

import hashlib

import frappe
from frappe import _
from frappe.core.doctype.file.utils import find_file_by_url

PRIVATE_PREFIX = "/private/files/"


def request_private_file(file_url: str, user: str) -> dict:
	"""Return whether `user` may download the file, and the SHA-256 of what they would get."""
	if not isinstance(file_url, str) or not file_url.startswith(PRIVATE_PREFIX):
		frappe.throw(_("Only a private file address can be requested.", context="platform_core.access"))
	if not isinstance(user, str) or user == "Administrator":
		frappe.throw(_("The request must name a member, not Administrator.", context="platform_core.access"))
	if user == "Guest":
		return {"allowed": False}
	if not frappe.db.exists("User", user):
		frappe.throw(_("The user {0} does not exist.", context="platform_core.access").format(user))
	previous = frappe.session.user
	frappe.set_user(user)
	try:
		file = find_file_by_url(file_url)
		if not file:
			return {"allowed": False}
		# The bytes on disk are what the address sends. get_content() may decode text.
		with open(file.get_full_path(), "rb") as handle:
			digest = hashlib.sha256(handle.read()).hexdigest()
	finally:
		frappe.set_user(previous)
	return {"allowed": True, "sha256": digest}
