# SPDX-License-Identifier: MIT
"""Exercise notification delivery with a separate in-memory site for each example."""

import sys
import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

import platform_core.identity

FIRST = "first@example.invalid"
SECOND = "second@example.invalid"


class NotificationRecipientsTest(unittest.TestCase):
	def setUp(self):
		self.members = {(FIRST, "cc-190"), (SECOND, "cc-190")}
		self.readers = {FIRST, SECOND}
		self.mail = []
		self.site = SimpleNamespace(
			get_hooks=lambda key: [],
			conf={"keycloak_organization_id": "cc-190"},
			local=SimpleNamespace(site="cc-190.local"),
			db=SimpleNamespace(
				exists=self.exists,
				get_value=lambda dt, user, field: 1 if field == "enabled" else "tr",
				get_single_value=lambda doctype, field: "en",
			),
			has_permission=Mock(side_effect=lambda dt, action, doc, user: user in self.readers),
			sendmail=lambda **mail: self.mail.append(mail),
			utils=SimpleNamespace(escape_html=str),
			_=lambda text, **kwargs: text,
			# CC-P278: notification_email defines its SMTPUTF8 error on Frappe's ValidationError.
			ValidationError=type("ValidationError", (Exception,), {}),
		)
		# Restore both the module cache and the parent package attributes after each example.
		self.enterContext(patch.dict(sys.modules, frappe=self.site))
		self.enterContext(patch.object(platform_core, "notification_email", None, create=True))
		self.enterContext(patch.object(platform_core.identity, "site_membership", None, create=True))
		memberships = import_module("platform_core.identity.site_membership")
		platform_core.identity.site_membership = memberships
		self.email = import_module("platform_core.notification_email")
		for module in (self.email, memberships):
			self.enterContext(patch.object(module, "frappe", self.site))

	def exists(self, doctype, filters):
		if doctype == "Email Queue":
			return False
		self.assertEqual(doctype, "PLT Organization Membership")
		self.assertEqual(filters["status"], "active")
		return (filters["user"], filters["organization"]) in self.members

	def deliver(self, candidates):
		return self.email.send_event_notifications(
			candidates=candidates,
			doctype="ToDo",
			name="cc-190-record",
			event_key="cc-190-event",
			notification=self.email.TASK_ASSIGNED,
			args={"title": "Private", "due_date": "today"},
		)

	def test_two_active_recipients(self):
		self.assertEqual(self.deliver([FIRST, SECOND, FIRST]), 2)
		self.assertEqual([m["recipients"] for m in self.mail], [[FIRST], [SECOND]])
		self.site.has_permission.assert_any_call("ToDo", "read", doc="cc-190-record", user=SECOND)

	def test_former_member_receives_no_content(self):
		candidates = [FIRST]
		self.members.remove((FIRST, "cc-190"))
		self.members.add((FIRST, "another-company"))
		self.assertEqual(self.deliver(candidates), 0)
		self.assertEqual(self.mail, [])

	def test_revoked_record_permission(self):
		self.readers.remove(SECOND)
		self.assertEqual(self.deliver([SECOND]), 0)
		self.assertEqual(self.mail, [])

	def test_event_without_site_company_is_denied(self):
		self.site.conf.clear()
		self.assertEqual(self.deliver([FIRST]), 0)
		self.assertEqual(self.mail, [])

	def test_disabled_account_is_denied(self):
		self.site.db.get_value = Mock(return_value=0)
		self.assertEqual(self.deliver([FIRST]), 0)
		self.assertEqual(self.mail, [])

	def test_direct_send_cannot_skip_company_record_check(self):
		self.assertFalse(
			self.email.send_notification(
				recipient=FIRST, event_key="cc-190-direct", notification=self.email.TASK_ASSIGNED, args={}
			)
		)
		self.assertEqual(self.mail, [])
