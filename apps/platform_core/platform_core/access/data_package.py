# SPDX-License-Identifier: MIT
"""A data package is opened only for the admin who asked for it (CC-46).

A data package is the private file of a `Personal Data Download Request`. Frappe builds the file
outside the request, attaches it to the request and writes the requester as the owner of both
(`frappe/website/doctype/personal_data_download_request/personal_data_download_request.py`,
`generate_file_and_send_mail`). The mail carries a signed link to
`frappe.utils.file_manager.download_file`. That link and the address `/private/files/...` both ask
`File.is_downloadable` (`frappe/core/doctype/file/utils.py`, `find_file_by_url`).

Frappe lets a "System Manager" read every request record, and it lets anyone the file is shared
with read the file. So another admin of the same company could open the package. This check runs
first, on every download and on every read of the file document. The package opens only when all
of these hold for the session user:

1. The user signed in. Guest gets nothing.
2. The user is an active member of the site's company (`identity.api.is_site_member`, CC-10).
3. The user holds an admin role of the site.
4. The request names the user, and the user owns the request and the file.

An admin role never opens the package of another person. Administrator is not a requester, so
Administrator is refused too. The background job that builds the file does not download it.
"""

import frappe

from platform_core.identity import api as identity

REQUEST_DOCTYPE = "Personal Data Download Request"
ADMIN_ROLES = frozenset({"Tenant Admin", "System Manager"})


def is_package(file) -> bool:
	return file.get("attached_to_doctype") == REQUEST_DOCTYPE


def requester_allows_read(file, user: str | None = None) -> bool:
	"""May `user` open the data package `file`? `True` for every other file."""
	if not is_package(file):
		return True
	user = user or frappe.session.user
	if not user or user in {"Guest", "Administrator"}:
		return False
	if not identity.is_site_member(user):
		return False
	if not ADMIN_ROLES.intersection(frappe.get_roles(user)):
		return False
	# The engine's own read of the request. A permission read would ask this hook again.
	request = frappe.db.get_value(
		REQUEST_DOCTYPE, file.get("attached_to_name"), ["user", "owner"], as_dict=True
	)
	if not request:
		return False
	return request.user == request.owner == file.get("owner") == user
