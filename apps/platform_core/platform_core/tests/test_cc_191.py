# SPDX-License-Identifier: MIT
"""CC-191: a member marks only their own copy of a notification as read.

Expected behaviour comes from task CC-191:

- The notification is saved together with the member it belongs to.
- The unread count of the member changes when the member reads the notification.
- CC-191-A ("shared notification of two members"): the reader's unread count drops by one.
- CC-191-B ("the other member's list"): the other member's unread count does not change.
- Out of scope: no message reaches a real recipient.

The tests call the endpoint that hooks.py puts in place of Frappe's
`frappe.desk.doctype.notification_log.notification_log.mark_as_read`. Frappe itself is a local
stand-in. Each test builds its own cc-191 arena, so the two examples share no rows.
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

FRAPPE_MARK_AS_READ = "frappe.desk.doctype.notification_log.notification_log.mark_as_read"
NOTIFICATION_LOG = "Notification Log"


class _PermissionError(Exception):
	pass


def _expect_notification_log(doctype: str) -> None:
	if doctype != NOTIFICATION_LOG:
		raise AssertionError(f"unexpected doctype {doctype}")


class Cc191Arena:
	"""Isolated cc-191 test arena. It holds Notification Log rows in memory and sends nothing."""

	def __init__(self):
		self.rows: dict[str, dict] = {}
		self.sent_messages: list = []
		self.frappe = self._build_frappe()

	def _build_frappe(self):
		arena = self
		frappe = types.ModuleType("frappe")
		frappe.PermissionError = _PermissionError
		frappe.session = SimpleNamespace(user="Guest")
		frappe.flags = SimpleNamespace(read_only=False)
		frappe._ = lambda text, *args, **kwargs: text

		def whitelist(*args, **kwargs):
			if args and callable(args[0]):
				args[0].whitelisted = True
				return args[0]

			def decorate(function):
				function.whitelisted = True
				return function

			return decorate

		def throw(message, exc=Exception, *args, **kwargs):
			raise exc(message)

		class _Doc(SimpleNamespace):
			def insert(self, ignore_permissions=False):
				self.name = f"cc191-{len(arena.rows) + 1}"
				arena.rows[self.name] = {**vars(self), "read": 0}
				return self

		def get_doc(values):
			if values.get("doctype") != NOTIFICATION_LOG:
				raise AssertionError(f"unexpected doctype {values.get('doctype')}")
			return _Doc(**values)

		def get_value(doctype, name, fields, as_dict=False):
			_expect_notification_log(doctype)
			row = arena.rows.get(name)
			if row is None:
				return None
			return SimpleNamespace(**{field: row.get(field) for field in fields})

		def set_value(doctype, name, field, new_value, update_modified=True):
			_expect_notification_log(doctype)
			arena.rows[name][field] = new_value

		def count(doctype, filters):
			_expect_notification_log(doctype)
			return sum(
				1
				for row in arena.rows.values()
				if all(row.get(key) == expected for key, expected in filters.items())
			)

		def sendmail(*args, **kwargs):
			arena.sent_messages.append(kwargs)

		frappe.whitelist = whitelist
		frappe.throw = throw
		frappe.get_doc = get_doc
		frappe.sendmail = sendmail
		frappe.db = SimpleNamespace(get_value=get_value, set_value=set_value, count=count)
		return frappe

	def activate(self, test_case: unittest.TestCase):
		test_case.enterContext(patch.dict(sys.modules, {"frappe": self.frappe}))
		sys.modules.pop("platform_core.notification_inbox", None)
		sys.modules.pop("platform_core.hooks", None)
		hooks = importlib.import_module("platform_core.hooks")
		target = hooks.override_whitelisted_methods[FRAPPE_MARK_AS_READ]
		module_path, _dot, function_name = target.rpartition(".")
		inbox = importlib.import_module(module_path)
		self.mark_as_read = getattr(inbox, function_name)
		self.unread_count = inbox.unread_count
		self.deliver = inbox.deliver
		return inbox

	def as_member(self, member: str):
		self.frappe.session.user = member


class TestCC191ASharedNotificationOfTwoMembers(unittest.TestCase):
	"""CC-191-A: two members get the same notification. One of them reads it."""

	READER = "cc191a.okuyan@example.test"
	OTHER = "cc191a.diger@example.test"

	def setUp(self):
		self.arena = Cc191Arena()
		self.arena.activate(self)
		self.names = self.arena.deliver(
			[self.READER, self.OTHER],
			{"subject": "CC-191-A shared notification", "document_type": "ToDo", "document_name": "CC191A-1"},
		)

	def test_cc_191_a_reader_count_drops_by_one(self):
		self.assertEqual({row["for_user"] for row in self.arena.rows.values()}, {self.READER, self.OTHER})
		self.arena.as_member(self.READER)
		before = self.arena.unread_count()
		self.assertEqual(before, 1)

		reply = self.arena.mark_as_read(self.names[self.READER])

		self.assertEqual(reply, {"unread": before - 1})
		self.assertEqual(self.arena.unread_count(), before - 1)
		self.assertTrue(getattr(self.arena.mark_as_read, "whitelisted", False))
		self.assertEqual(self.arena.sent_messages, [])

	def test_reading_twice_does_not_count_twice(self):
		self.arena.as_member(self.READER)
		self.arena.mark_as_read(self.names[self.READER])
		self.assertEqual(self.arena.mark_as_read(self.names[self.READER]), {"unread": 0})


class TestCC191BOtherMembersList(unittest.TestCase):
	"""CC-191-B: the other member's list stays as it was."""

	READER = "cc191b.okuyan@example.test"
	OTHER = "cc191b.diger@example.test"

	def setUp(self):
		self.arena = Cc191Arena()
		self.arena.activate(self)
		self.names = self.arena.deliver(
			[self.READER, self.OTHER],
			{"subject": "CC-191-B shared notification", "document_type": "ToDo", "document_name": "CC191B-1"},
		)
		self.arena.deliver([self.OTHER], {"subject": "CC-191-B only the other member"})

	def _other_count(self):
		self.arena.as_member(self.OTHER)
		return self.arena.unread_count()

	def test_cc_191_b_other_member_count_does_not_change(self):
		before = self._other_count()
		self.assertEqual(before, 2)

		self.arena.as_member(self.READER)
		self.arena.mark_as_read(self.names[self.READER])

		self.assertEqual(self._other_count(), before)
		self.assertEqual(self.arena.rows[self.names[self.OTHER]]["read"], 0)

	def test_member_cannot_mark_the_other_members_copy(self):
		before = self._other_count()
		self.arena.as_member(self.READER)
		with self.assertRaises(_PermissionError):
			self.arena.mark_as_read(self.names[self.OTHER])
		with self.assertRaises(_PermissionError):
			self.arena.mark_as_read("cc191-yok")
		self.assertEqual(self._other_count(), before)

	def test_guest_cannot_mark_or_count(self):
		self.arena.as_member("Guest")
		with self.assertRaises(_PermissionError):
			self.arena.mark_as_read(self.names[self.OTHER])
		with self.assertRaises(_PermissionError):
			self.arena.unread_count()


if __name__ == "__main__":
	unittest.main()
