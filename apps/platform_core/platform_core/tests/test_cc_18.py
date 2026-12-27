# SPDX-License-Identifier: MIT
"""Exercise the membership controller with two concurrent invitation acceptances."""

import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock, local
from types import SimpleNamespace
from unittest.mock import Mock, patch

MEMBERSHIP = "PLT Organization Membership"


class MembershipLimitTest(unittest.TestCase):
	def setUp(self):
		self.plan = {"member_limit": 2, "price": 0}
		self.members = ["owner"]
		self.lock = Lock()
		self.transaction = local()
		self.start = Barrier(2, timeout=5)
		self.press = Mock()
		frappe = SimpleNamespace(
			conf={
				"keycloak_organization_id": "company",
				"platform_membership_app": "core",
				"platform_subscriptions": {
					"core": {"enabled": True, "trial_plan": "trial", "plans": {"trial": self.plan}}
				},
			},
			db=SimpleNamespace(
				exists=lambda *args: False, get_value=self.get_value, get_values=self.get_values
			),
			cache=SimpleNamespace(
				get_value=lambda key, **kw: ("trial", True, False) if kw.get("expires") else "1"
			),
			get_installed_apps=lambda **kw: ["core"],
			whitelist=lambda **kw: lambda fn: fn,
			_=lambda message, **kw: message,
			ValidationError=ValueError,
			# CC-170: the payment notice error of the subscription module extends this class.
			PermissionError=PermissionError,
			throw=self.throw,
		)
		self.config = frappe.conf
		modules = {
			"frappe": frappe,
			"frappe.utils": Mock(),
			"frappe.model.document": SimpleNamespace(Document=SimpleNamespace),
			# CC-170: the payment notice endpoint is rate limited.
			"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **options: lambda function: function),
			"atonota_login": Mock(),
			"requests": self.press,
		}
		self.enterContext(patch.dict(sys.modules, modules))
		# Load the actual controller and its dependencies against this site's Frappe boundary.
		for name in tuple(sys.modules):
			if name == "platform_core" or name.startswith("platform_core."):
				del sys.modules[name]
		from platform_core.identity import enterprise_membership
		from platform_core.identity.doctype.plt_organization_membership.plt_organization_membership import (
			PLTOrganizationMembership,
		)

		self.controller = PLTOrganizationMembership
		self.enterprise_membership = enterprise_membership

	def throw(self, message, exc):
		raise exc(message)

	def get_value(self, doctype, name, field, *, for_update):
		self.assertEqual((doctype, name, field, for_update), ("DocType", MEMBERSHIP, "name", True))
		self.assertTrue(self.lock.acquire(timeout=5))
		self.transaction.locked = True
		return name

	def get_values(self, doctype, filters, fields, *, for_update):
		self.assertTrue(self.transaction.locked)
		self.assertTrue(for_update)
		self.assertEqual(doctype, MEMBERSHIP)
		self.assertEqual(filters, {"organization": "company", "status": "active"})
		return [(member,) for member in self.members]

	def accept(self, user):
		doc = self.controller(
			name=user, user=user, organization="company", status="active", is_new=lambda: True
		)
		self.start.wait()
		try:
			with self.enterprise_membership.identity_sync_write():
				doc.validate()
			self.members.append(user)
			return "accepted"
		except ValueError as error:
			return str(error)
		finally:
			# Frappe releases row locks only when the insert commits or rolls back.
			if getattr(self.transaction, "locked", False):
				self.transaction.locked = False
				self.lock.release()

	def race(self):
		with ThreadPoolExecutor(max_workers=2) as pool:
			return list(pool.map(self.accept, ("invite-a", "invite-b")))

	def test_only_one_invitation_takes_last_place(self):
		self.assertEqual(self.race().count("accepted"), 1)
		self.assertEqual(self.plan["member_limit"] - len(self.members), 0)

	def test_second_invitation_refused_without_price_change(self):
		self.assertCountEqual(self.race(), ["accepted", "The membership limit has been reached."])
		self.assertEqual(len(self.members), 2)
		self.assertEqual(self.plan["price"], 0)
		self.assertEqual(self.press.mock_calls, [])

	def test_empty_app_keeps_unmanaged_site_open(self):
		self.config["platform_membership_app"] = ""
		self.assertEqual(self.race(), ["accepted", "accepted"])
