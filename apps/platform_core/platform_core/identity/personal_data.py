# SPDX-License-Identifier: MIT
"""Only the document constructed for this session may request its own download."""

from contextvars import ContextVar

import frappe

from platform_core.identity import parental_consent

DOCTYPE = "Personal Data Download Request"
_pending = ContextVar("personal_download", default=None)


class OwnDownload:
	def has_permission(self, permtype="read", *, debug=False, user=None):
		if permtype == "create" and _pending.get() is self:
			current = frappe.session.user
			return bool(
				current and current != "Guest" and current == self.user == self.owner
				and (user is None or user == current) and self.is_new()
				and frappe.has_permission("User", "read", doc=current, user=current)
			)
		return super().has_permission(permtype, debug=debug, user=user)


def request_download(user: str) -> dict:
	if not user or user == "Guest" or user != frappe.session.user:
		raise frappe.PermissionError
	parental_consent.require_personal_data_consent(user)
	doc = frappe.get_doc({"doctype": DOCTYPE, "user": user})
	token = _pending.set(doc)
	try:
		doc.insert()
	finally:
		_pending.reset(token)
	return {"name": doc.name}
