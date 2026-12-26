# SPDX-License-Identifier: MIT
"""Refusal tests of the notification_inbox endpoints (CC-191).

The security gate asks for a guest test and a foreign data test for each endpoint.
mark_as_read is reached through the override that hooks.py registers for Frappe's own method.
Frappe is the local stand-in of the CC-191 arena. No message reaches a real recipient.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_191 import Cc191Arena, _PermissionError
from platform_core.tests.test_cc_p244 import CcP244Arena, FakePress


class NotificationInboxRefusalTests(unittest.TestCase):
	OWNER = "inbox.sahip@example.test"
	STRANGER = "inbox.yabanci@example.test"

	def setUp(self):
		self.arena = Cc191Arena()
		self.arena.activate(self)
		self.names = self.arena.deliver([self.OWNER], {"subject": "Inbox refusal sample"})
		self.owner_row = self.names[self.OWNER]

	def test_mark_as_read_guest_denied(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.mark_as_read(self.owner_row)
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)

	def test_mark_as_read_foreign_data_denied(self):
		self.arena.as_member(self.STRANGER)
		with self.assertRaises(_PermissionError):
			self.arena.mark_as_read(self.owner_row)
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)

	def test_unread_count_guest_denied(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.unread_count()

	def test_unread_count_foreign_data_denied(self):
		self.arena.as_member(self.STRANGER)
		self.assertEqual(self.arena.unread_count(), 0)
		self.arena.as_member(self.OWNER)
		self.assertEqual(self.arena.unread_count(), 1)


class NotificationInboxListRefusalTests(unittest.TestCase):
	"""CC-P244 endpoints: list_notifications and mark_all_as_read."""

	OWNER = "inbox.liste.sahip@example.test"
	STRANGER = "inbox.liste.yabanci@example.test"

	def setUp(self):
		self.press = FakePress()
		self.arena = CcP244Arena(press=self.press)
		self.arena.activate(self)
		self.owner_row = self.arena.add_row(self.OWNER, "Inbox list refusal sample", "2026-12-20 09:00:00")

	def test_list_notifications_guest_denied(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.list_notifications()
		self.assertEqual(self.press.calls, [])

	def test_list_notifications_foreign_data_denied(self):
		self.arena.as_member(self.STRANGER)
		self.assertEqual(self.arena.list_notifications()["notifications"], [])
		self.assertEqual(self.press.calls[0]["params"]["for_user"], self.STRANGER)

	def test_mark_all_as_read_guest_denied(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.mark_all_as_read()
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)

	def test_mark_all_as_read_foreign_data_denied(self):
		self.arena.as_member(self.STRANGER)
		self.assertEqual(self.arena.mark_all_as_read(), {"unread": 0})
		self.assertEqual(self.arena.rows[self.owner_row]["read"], 0)


if __name__ == "__main__":
	unittest.main()
