# SPDX-License-Identifier: MIT
"""The last IP address of a user is above level 0, so only a System Manager reads it.

A support operator can act as the tenant administrator. The operator must not read the IP
addresses of the users (CC-P361, KVKK). The administrator reads sign-in addresses in the audit
records, which are closed to that operator.
"""

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.access import customization, tenant_admin

HOLDER = "ip.yonetici@example.test"
ADDRESS = "203.0.113.9"


class TestUserLastIp(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		tenant_admin.ensure_permissions()
		if not frappe.db.exists("User", HOLDER):
			frappe.get_doc(
				doctype="User",
				email=HOLDER,
				first_name="ip",
				send_welcome_email=0,
				roles=[{"role": tenant_admin.ROLE}],
			).insert(ignore_permissions=True)
		frappe.db.set_value("User", HOLDER, "last_ip", ADDRESS)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		super().tearDown()

	def read(self, **query):
		return frappe.get_list("User", filters={"name": HOLDER}, **query)

	def test_the_tenant_administrator_does_not_read_the_address(self):
		frappe.set_user(HOLDER)
		self.assertEqual(self.read(fields=["name"])[0].name, HOLDER)
		self.assertNotIn("last_ip", self.read(fields=["name", "last_ip"])[0])
		self.assertIsNone(self.read(fields=["*"])[0].get("last_ip"))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list("User", filters={"last_ip": ["like", "203.%"]})
		document = frappe.get_doc("User", HOLDER)
		document.apply_fieldlevel_read_permissions()
		self.assertIsNone(document.get("last_ip"))

	def test_a_system_manager_still_reads_the_address(self):
		self.assertEqual(self.read(fields=["last_ip"])[0].last_ip, ADDRESS)

	def test_the_tenant_cannot_lower_the_level(self):
		self.assertIn(("User", "last_ip", "permlevel"), customization.fixture_keys())
