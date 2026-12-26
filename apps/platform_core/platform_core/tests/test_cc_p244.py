# SPDX-License-Identifier: MIT
"""CC-P244: Press notifications in the notification inbox and "mark all as read".

Expected behaviour comes from task CC-P244 (requirement G-100):

- CC-P244-A: a member has two unread notifications. After "mark all as read" the count is zero.
- CC-P244-B: a fake Press returns one notification. It appears in the list in date order.
- CC-P244-C: the fake Press does not answer. The list returns the tenant notifications.

The tests call the endpoints that hooks.py registers. `mark_all_as_read` is reached through the
override of Frappe's own `notification_log.mark_all_as_read`. Frappe is a local stand-in and Press is
a fake HTTP callable. Each test builds its own cc-p244 arena with made-up data. Nothing leaves the
process.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_191 import Cc191Arena, _expect_notification_log, _PermissionError

FRAPPE_MARK_ALL_AS_READ = "frappe.desk.doctype.notification_log.notification_log.mark_all_as_read"
PRESS_BASE = "https://press.cc-p244.example.test"
PRESS_METHOD = "/api/method/press.api.notifications.get_notifications"
PRESS_BEARER = "cc-p244-sample-bearer"
SITE = "cc-p244.example.test"


def _matches(row: dict, filters: dict) -> bool:
	for key, expected in filters.items():
		if isinstance(expected, list) and expected and expected[0] == "in":
			if row.get(key) not in expected[1]:
				return False
		elif row.get(key) != expected:
			return False
	return True


class FakeResponse:
	def __init__(self, status_code: int, payload):
		self.status_code = status_code
		self._payload = payload

	def json(self):
		if isinstance(self._payload, Exception):
			raise self._payload
		return self._payload


class FakePress:
	"""Fake Press notification method. It records every call and answers from memory."""

	def __init__(self, notifications=None, *, fail: Exception | None = None, status_code: int = 200):
		self.notifications = notifications or []
		self.fail = fail
		self.status_code = status_code
		self.calls: list[dict] = []

	def __call__(self, url, **kwargs):
		self.calls.append({"url": url, **kwargs})
		if self.fail is not None:
			raise self.fail
		return FakeResponse(self.status_code, {"message": self.notifications})


class CcP244Arena(Cc191Arena):
	"""cc-p244 test arena: the cc-191 stand-in plus list reads, bulk writes and site config."""

	def __init__(self, press=None):
		super().__init__()
		self.press = press
		self.clock = 0
		frappe = self.frappe
		frappe.conf = {"press_subscription_url": PRESS_BASE, "press_notification_token": PRESS_BEARER}
		frappe.local = SimpleNamespace(site=SITE)
		frappe.ValidationError = type("ValidationError", (Exception,), {})
		arena = self
		original_set_value = frappe.db.set_value

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None):
			_expect_notification_log(doctype)
			rows = [{"name": name, **row} for name, row in arena.rows.items() if _matches(row, filters or {})]
			if order_by == "creation desc":
				rows.sort(key=lambda row: row["creation"], reverse=True)
			if limit:
				rows = rows[:limit]
			if pluck:
				return [row[pluck] for row in rows]
			return [{field: row.get(field) for field in fields} for row in rows]

		def set_value(doctype, name, field, new_value=None, update_modified=True):
			if isinstance(name, dict):
				_expect_notification_log(doctype)
				for row_name, row in arena.rows.items():
					if _matches({**row, "name": row_name}, name):
						row[field] = new_value
				return
			original_set_value(doctype, name, field, new_value, update_modified)

		frappe.get_all = get_all
		frappe.db.get_all = get_all
		frappe.db.set_value = set_value

	def activate(self, test_case: unittest.TestCase):
		inbox = super().activate(test_case)
		hooks = sys.modules["platform_core.hooks"]
		target = hooks.override_whitelisted_methods[FRAPPE_MARK_ALL_AS_READ]
		self.mark_all_as_read = getattr(inbox, target.rpartition(".")[2])
		self.list_notifications = inbox.list_notifications
		if self.press is not None:
			inbox.PRESS_HTTP_GET = self.press
		self.inbox = inbox
		return inbox

	def add_row(self, member: str, subject: str, creation: str, read: int = 0) -> str:
		name = self.deliver([member], {"subject": subject})[member]
		self.rows[name]["creation"] = creation
		self.rows[name]["read"] = read
		return name


class TestCCP244AMarkAllAsRead(unittest.TestCase):
	"""CC-P244-A: two unread notifications. "Mark all as read" brings the count to zero."""

	MEMBER = "ccp244a.uye@example.test"
	OTHER = "ccp244a.diger@example.test"

	def setUp(self):
		self.arena = CcP244Arena(press=FakePress())
		self.arena.activate(self)
		self.arena.add_row(self.MEMBER, "CC-P244-A first", "2026-12-20 09:00:00")
		self.arena.add_row(self.MEMBER, "CC-P244-A second", "2026-12-21 09:00:00")
		self.other_row = self.arena.add_row(self.OTHER, "CC-P244-A other member", "2026-12-21 10:00:00")

	def test_cc_p244_a_mark_all_as_read_sets_count_to_zero(self):
		self.arena.as_member(self.MEMBER)
		self.assertEqual(self.arena.unread_count(), 2)

		reply = self.arena.mark_all_as_read()

		self.assertEqual(reply, {"unread": 0})
		self.assertEqual(self.arena.unread_count(), 0)
		self.assertTrue(getattr(self.arena.mark_all_as_read, "whitelisted", False))
		self.assertEqual(self.arena.rows[self.other_row]["read"], 0)
		self.arena.as_member(self.OTHER)
		self.assertEqual(self.arena.unread_count(), 1)

	def test_mark_all_as_read_changes_nothing_while_site_is_read_only(self):
		self.arena.as_member(self.MEMBER)
		self.arena.frappe.flags.read_only = True
		self.assertIsNone(self.arena.mark_all_as_read())
		self.arena.frappe.flags.read_only = False
		self.assertEqual(self.arena.unread_count(), 2)


class TestCCP244BPressNotificationInDateOrder(unittest.TestCase):
	"""CC-P244-B: a fake Press returns one notification. The list shows it in date order."""

	MEMBER = "ccp244b.uye@example.test"

	def setUp(self):
		self.press = FakePress(
			[
				{
					"name": "PN-0001",
					"title": "CC-P244-B Press notice",
					"message": "Sample Press message",
					"type": "Site Update",
					"read": 0,
					"creation": "2026-12-21 12:00:00.000000",
				}
			]
		)
		self.arena = CcP244Arena(press=self.press)
		self.arena.activate(self)
		self.arena.add_row(self.MEMBER, "CC-P244-B older tenant", "2026-12-20 09:00:00")
		self.arena.add_row(self.MEMBER, "CC-P244-B newer tenant", "2026-12-22 09:00:00")

	def test_cc_p244_b_press_notification_in_date_order(self):
		self.arena.as_member(self.MEMBER)

		reply = self.arena.list_notifications()

		self.assertTrue(reply["press_available"])
		subjects = [notification["subject"] for notification in reply["notifications"]]
		self.assertEqual(
			subjects, ["CC-P244-B newer tenant", "CC-P244-B Press notice", "CC-P244-B older tenant"]
		)
		press_item = reply["notifications"][1]
		self.assertEqual(press_item["source"], "press")
		self.assertEqual(press_item["name"], "press:PN-0001")
		self.assertEqual(press_item["read"], 0)
		self.assertEqual(
			{notification["source"] for notification in reply["notifications"]}, {"press", "tenant"}
		)

	def test_press_is_read_with_the_service_token(self):
		self.arena.as_member(self.MEMBER)
		self.arena.list_notifications()

		self.assertEqual(len(self.press.calls), 1)
		call = self.press.calls[0]
		self.assertEqual(call["url"], PRESS_BASE + PRESS_METHOD)
		self.assertEqual(call["headers"]["Authorization"], f"Bearer {PRESS_BEARER}")
		self.assertEqual(call["headers"]["X-Press-Site"], SITE)
		self.assertEqual(call["params"]["for_user"], self.MEMBER)
		self.assertFalse(call["allow_redirects"])
		self.assertLessEqual(call["timeout"], 3)

	def test_press_item_for_another_member_is_dropped(self):
		self.press.notifications.append(
			{
				"name": "PN-0002",
				"title": "Other member",
				"read": 0,
				"creation": "2026-12-23 00:00:00",
				"for_user": "x@example.test",
			}
		)
		self.arena.as_member(self.MEMBER)
		subjects = [
			notification["subject"] for notification in self.arena.list_notifications()["notifications"]
		]
		self.assertNotIn("Other member", subjects)

	def test_without_token_press_is_not_called(self):
		self.arena.frappe.conf.pop("press_notification_token")
		self.arena.as_member(self.MEMBER)
		reply = self.arena.list_notifications()
		self.assertEqual(self.press.calls, [])
		self.assertFalse(reply["press_available"])
		self.assertEqual(len(reply["notifications"]), 2)


class TestCCP244CPressDoesNotAnswer(unittest.TestCase):
	"""CC-P244-C: the fake Press does not answer. The list returns the tenant notifications."""

	MEMBER = "ccp244c.uye@example.test"

	def _arena(self, press):
		arena = CcP244Arena(press=press)
		arena.activate(self)
		arena.add_row(self.MEMBER, "CC-P244-C first tenant", "2026-12-20 09:00:00")
		arena.add_row(self.MEMBER, "CC-P244-C second tenant", "2026-12-21 09:00:00")
		arena.as_member(self.MEMBER)
		return arena

	def test_cc_p244_c_press_timeout_returns_tenant_notifications(self):
		arena = self._arena(FakePress(fail=TimeoutError("cc-p244 press timeout")))

		reply = arena.list_notifications()

		self.assertFalse(reply["press_available"])
		self.assertEqual(
			[notification["subject"] for notification in reply["notifications"]],
			["CC-P244-C second tenant", "CC-P244-C first tenant"],
		)
		self.assertEqual({notification["source"] for notification in reply["notifications"]}, {"tenant"})

	def test_press_error_status_and_bad_body_return_tenant_notifications(self):
		for press in (FakePress(status_code=503), FakePress(status_code=200), FakePress()):
			if press.status_code == 200 and not press.notifications:
				press.notifications = "not a list"
			arena = self._arena(press)
			reply = arena.list_notifications()
			self.assertEqual(len(reply["notifications"]), 2)
			self.assertFalse(reply["press_available"])


class TestCCP244Refusals(unittest.TestCase):
	"""A guest gets nothing. A member never sees another member's tenant rows."""

	OWNER = "ccp244.sahip@example.test"
	STRANGER = "ccp244.yabanci@example.test"

	def setUp(self):
		self.press = FakePress()
		self.arena = CcP244Arena(press=self.press)
		self.arena.activate(self)
		self.owner_row = self.arena.add_row(self.OWNER, "CC-P244 owner only", "2026-12-20 09:00:00")

	def test_guest_cannot_list_or_mark_all(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.list_notifications()
		with self.assertRaises(_PermissionError):
			self.arena.mark_all_as_read()
		self.assertEqual(self.press.calls, [])
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)

	def test_stranger_sees_and_marks_only_own_rows(self):
		self.arena.as_member(self.STRANGER)
		self.assertEqual(self.arena.list_notifications()["notifications"], [])
		self.assertEqual(self.arena.mark_all_as_read(), {"unread": 0})
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)

	def test_limit_is_capped(self):
		self.arena.as_member(self.OWNER)
		self.arena.list_notifications(limit=10_000)
		self.assertLessEqual(self.press.calls[0]["params"]["limit"], 100)
		with self.assertRaises(self.arena.frappe.ValidationError):
			self.arena.list_notifications(limit="many")


if __name__ == "__main__":
	unittest.main()
