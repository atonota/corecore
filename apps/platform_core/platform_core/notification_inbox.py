# SPDX-License-Identifier: MIT
"""Per-member read state of notifications (CC-191).

Frappe keeps one Notification Log row per member. The `for_user` field holds the member.
A notification for two members is therefore two rows, one for each member.

Frappe's own `mark_as_read` marks any row by its name. It does not check the member.
hooks.py replaces it with `mark_as_read` below. That function marks a row only when the row
belongs to the signed-in member. The other member's row and unread count stay as they were.
"""

import frappe

NOTIFICATION_LOG = "Notification Log"
TRANSLATION_CONTEXT = "platform_core.notification"
NOT_YOURS = "You can mark only your own notification as read."
SIGN_IN_REQUIRED = "Sign in to see your notifications."


class FrappeNotificationStore:
	"""Reads and writes Notification Log rows through Frappe."""

	def insert(self, member: str, notification: dict) -> str:
		doc = frappe.get_doc(
			{
				"doctype": NOTIFICATION_LOG,
				"for_user": member,
				"type": notification.get("type") or "Alert",
				"subject": notification["subject"],
				"document_type": notification.get("document_type"),
				"document_name": notification.get("document_name"),
				"from_user": notification.get("from_user"),
			}
		)
		# ignore-permissions: server-side delivery only, never an endpoint; writes one row for the named member.
		doc.insert(ignore_permissions=True)
		return doc.name

	def owner_and_state(self, name: str):
		"""Return the row's member and read flag, or None when the row does not exist."""
		return frappe.db.get_value(NOTIFICATION_LOG, name, ["for_user", "read"], as_dict=True)

	def set_read(self, name: str) -> None:
		frappe.db.set_value(NOTIFICATION_LOG, name, "read", 1, update_modified=False)

	def unread_count(self, member: str) -> int:
		return frappe.db.count(NOTIFICATION_LOG, {"for_user": member, "read": 0})


class NotificationInbox:
	"""Notification read state of each member. The store comes through the constructor."""

	def __init__(self, store):
		self._store = store

	def deliver(self, members, notification: dict) -> dict[str, str]:
		"""Save one row for each member. Return the row name of each member."""
		return {member: self._store.insert(member, notification) for member in dict.fromkeys(members)}

	def unread_count(self, member: str) -> int:
		return self._store.unread_count(member)

	def mark_read(self, member: str, name: str) -> int:
		"""Mark the member's own row as read. Return the member's new unread count.

		A row of another member and a missing row get the same refusal. The refusal does not
		reveal whether the row exists.
		"""
		row = self._store.owner_and_state(str(name or ""))
		if not row or row.for_user != member:
			frappe.throw(frappe._(NOT_YOURS, context=TRANSLATION_CONTEXT), frappe.PermissionError)
		if not row.read:
			self._store.set_read(name)
		return self._store.unread_count(member)


def _inbox() -> NotificationInbox:
	return NotificationInbox(FrappeNotificationStore())


def _signed_in_member() -> str:
	member = frappe.session.user
	if not member or member == "Guest":
		frappe.throw(frappe._(SIGN_IN_REQUIRED, context=TRANSLATION_CONTEXT), frappe.PermissionError)
	return member


def deliver(members, notification: dict) -> dict[str, str]:
	"""Server-side helper: save a notification for each member. It is not an HTTP endpoint."""
	return _inbox().deliver(members, notification)


@frappe.whitelist(methods=["POST"])
def mark_as_read(docname: str):
	"""Replaces frappe.desk.doctype.notification_log.notification_log.mark_as_read."""
	if frappe.flags.read_only:
		return None
	member = _signed_in_member()
	return {"unread": _inbox().mark_read(member, docname)}


@frappe.whitelist(methods=["GET"])
def unread_count() -> int:
	"""Unread notification count of the signed-in member."""
	return _inbox().unread_count(_signed_in_member())
