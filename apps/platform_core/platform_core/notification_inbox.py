# SPDX-License-Identifier: MIT
"""Per-member read state of notifications (CC-191).

Frappe keeps one Notification Log row per member. The `for_user` field holds the member.
A notification for two members is therefore two rows, one for each member.

Frappe's own `mark_as_read` marks any row by its name. It does not check the member.
hooks.py replaces it with `mark_as_read` below. That function marks a row only when the row
belongs to the signed-in member. The other member's row and unread count stay as they were.

CC-P244 adds two things. `list_notifications` merges the member's rows with the notifications
that Press keeps for this site. Press is read with the service token in the site configuration.
When Press does not answer, the list holds only this site's rows. `mark_all_as_read` marks every
row of the signed-in member as read. hooks.py puts it in place of Frappe's own method too.
"""

from datetime import datetime
from urllib.parse import urlsplit

import frappe

NOTIFICATION_LOG = "Notification Log"
TRANSLATION_CONTEXT = "platform_core.notification"
NOT_YOURS = "You can mark only your own notification as read."
SIGN_IN_REQUIRED = "Sign in to see your notifications."
INVALID_LIMIT = "The notification limit must be a whole number."
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
TENANT_FIELDS = ["name", "subject", "type", "document_type", "document_name", "from_user", "read", "creation"]
PRESS_METHOD = "/api/method/press.api.notifications.get_notifications"
PRESS_TIMEOUT_SECONDS = 3
# Tests replace this with a fake Press. None means the real HTTP client (requests.get).
PRESS_HTTP_GET = None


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

	def rows_of(self, member: str, limit: int) -> list[dict]:
		"""Return the member's newest rows. Rows of other members are never read."""
		return frappe.get_all(
			NOTIFICATION_LOG,
			filters={"for_user": member},
			fields=TENANT_FIELDS,
			order_by="creation desc",
			limit=limit,
		)

	def set_all_read(self, member: str) -> None:
		"""Mark every unread row of the member as read, like Frappe's mark_all_as_read."""
		# list-limit: every unread row of this one member, or "mark all" would leave some unread.
		names = frappe.get_all(NOTIFICATION_LOG, filters={"for_user": member, "read": 0}, pluck="name")
		if names:
			frappe.db.set_value(NOTIFICATION_LOG, {"name": ["in", names]}, "read", 1, update_modified=False)


def _press_http_get(url, *, params, headers, timeout, allow_redirects):
	if PRESS_HTTP_GET is not None:
		return PRESS_HTTP_GET(
			url, params=params, headers=headers, timeout=timeout, allow_redirects=allow_redirects
		)
	import requests

	return requests.get(url, params=params, headers=headers, timeout=timeout, allow_redirects=allow_redirects)


class PressNotificationSource:
	"""Reads the notifications that Press keeps for this site (CC-P244).

	The Press address is the server-owned `press_subscription_url`. The service token is the
	server-owned `press_notification_token`. Both come from the site configuration, never from
	the request. Any failure returns None, so the inbox falls back to this site's rows.
	"""

	def __init__(self, conf_reader=None, site_reader=None, http_get=None):
		self._conf_reader = conf_reader or (lambda: frappe.conf)
		self._site_reader = site_reader or (lambda: getattr(frappe.local, "site", "") or "")
		self._http_get = http_get or _press_http_get

	@staticmethod
	def _base_url(base) -> str | None:
		if not isinstance(base, str) or not base.strip():
			return None
		parts = urlsplit(base)
		if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
			return None
		if parts.query or parts.fragment or parts.path not in {"", "/"}:
			return None
		return base.rstrip("/")

	def fetch(self, member: str, limit: int) -> list[dict] | None:
		conf = self._conf_reader() or {}
		base = self._base_url(conf.get("press_subscription_url"))
		token = conf.get("press_notification_token")
		site = self._site_reader()
		if not base or not isinstance(token, str) or not token.strip() or not site:
			return None
		try:
			response = self._http_get(
				base + PRESS_METHOD,
				params={"for_user": member, "limit": limit},
				headers={
					"Authorization": f"Bearer {token.strip()}",
					"X-Press-Site": site,
					"Accept": "application/json",
				},
				timeout=PRESS_TIMEOUT_SECONDS,
				allow_redirects=False,
			)
			if response.status_code != 200:
				return None
			payload = response.json()
		except Exception:
			# Press is optional for the inbox. The reason stays out of the reply.
			return None
		records = payload.get("message") if isinstance(payload, dict) else None
		if not isinstance(records, list):
			return None
		notifications = []
		for record in records[:limit]:
			notification = _press_notification(record, member)
			if notification is not None:
				notifications.append(notification)
		return notifications


def _parse_time(moment) -> datetime | None:
	if isinstance(moment, datetime):
		return moment.replace(tzinfo=None)
	if not isinstance(moment, str) or not moment.strip():
		return None
	try:
		return datetime.fromisoformat(moment.strip()).replace(tzinfo=None)
	except ValueError:
		return None


def _press_notification(record, member: str) -> dict | None:
	"""Turn one Press record into an inbox item. A malformed record or another member's record is dropped."""
	if not isinstance(record, dict):
		return None
	name = record.get("name")
	subject = record.get("title") or record.get("message")
	created = _parse_time(record.get("creation"))
	if not isinstance(name, str) or not name or not isinstance(subject, str) or created is None:
		return None
	if record.get("for_user") not in (None, "", member):
		return None
	return {
		"name": f"press:{name}",
		"source": "press",
		"subject": subject,
		"type": record.get("type") if isinstance(record.get("type"), str) else None,
		"document_type": None,
		"document_name": None,
		"from_user": None,
		"read": 1 if record.get("read") in (1, True) else 0,
		"creation": created.isoformat(sep=" "),
	}


def _tenant_notification(row) -> dict:
	row = dict(row)
	created = _parse_time(row.get("creation"))
	return {
		"name": row.get("name"),
		"source": "tenant",
		"subject": row.get("subject"),
		"type": row.get("type"),
		"document_type": row.get("document_type"),
		"document_name": row.get("document_name"),
		"from_user": row.get("from_user"),
		"read": 1 if row.get("read") else 0,
		"creation": created.isoformat(sep=" ") if created else None,
	}


def _limit(requested) -> int:
	if requested is None or requested == "":
		return DEFAULT_LIMIT
	if isinstance(requested, bool):
		requested = None
	try:
		number = int(requested)
	except (TypeError, ValueError):
		frappe.throw(frappe._(INVALID_LIMIT, context=TRANSLATION_CONTEXT), frappe.ValidationError)
	return max(1, min(number, MAX_LIMIT))


class NotificationInbox:
	"""Notification read state of each member. The store comes through the constructor."""

	def __init__(self, store, press=None):
		self._store = store
		self._press = press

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

	def mark_all_read(self, member: str) -> int:
		"""Mark every row of the member as read. Return the member's new unread count."""
		self._store.set_all_read(member)
		return self._store.unread_count(member)

	def list_for(self, member: str, limit: int) -> dict:
		"""Merge the member's rows with the Press notifications, newest first."""
		items = [_tenant_notification(row) for row in self._store.rows_of(member, limit)]
		press_items = self._press.fetch(member, limit) if self._press is not None else None
		if press_items:
			items.extend(press_items)
		items.sort(
			key=lambda notification: _parse_time(notification["creation"]) or datetime.min, reverse=True
		)
		return {"notifications": items[:limit], "press_available": press_items is not None}


def _inbox() -> NotificationInbox:
	return NotificationInbox(FrappeNotificationStore(), PressNotificationSource())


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


@frappe.whitelist(methods=["GET"])
def list_notifications(limit=None) -> dict:
	"""Notifications of the signed-in member and the Press notifications of this site, newest first."""
	member = _signed_in_member()
	return _inbox().list_for(member, _limit(limit))


@frappe.whitelist(methods=["POST"])
def mark_all_as_read():
	"""Replaces frappe.desk.doctype.notification_log.notification_log.mark_all_as_read."""
	if frappe.flags.read_only:
		return None
	member = _signed_in_member()
	return {"unread": _inbox().mark_all_read(member)}
