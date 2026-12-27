# SPDX-License-Identifier: MIT
"""Database and bench command coverage for active organisation memberships."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import frappe
from click.testing import CliRunner
from frappe.tests import IntegrationTestCase

from platform_core import commands
from platform_core.patches import ensure_active_membership_unique

INSERT = """INSERT INTO `tabPLT Organization Membership` (name, organization, user, status)
	VALUES (%s, %s, 'Administrator', %s)"""


class TestActiveMembership(IntegrationTestCase):
	def test_concurrent_active_inserts_allow_only_one(self):
		# Bypass validate: both writers have already passed the application check.
		org = uuid4().hex
		start = Barrier(2, timeout=10)
		is_duplicate = frappe.db.is_unique_key_violation
		connections = [frappe.db.get_connection() for _writer in range(2)]

		def insert(connection):
			with connection.cursor() as cursor:
				start.wait()
				try:
					cursor.execute(INSERT, (uuid4().hex, org, "active"))
					connection.commit()
					return True
				except Exception as error:
					connection.rollback()
					if not is_duplicate(error):
						raise
					return False

		try:
			with ThreadPoolExecutor(max_workers=2) as pool:
				self.assertCountEqual(pool.map(insert, connections), [True, False])
			with connections[0].cursor() as cursor:
				for status in ("ended", "ended", "suspended", "suspended"):
					cursor.execute(INSERT, (uuid4().hex, org, status))
				cursor.execute(INSERT, (uuid4().hex, uuid4().hex, "active"))
		finally:
			for connection in connections:
				connection.rollback()
				with connection.cursor() as cursor:
					cursor.execute(
						"DELETE FROM `tabPLT Organization Membership` WHERE organization=%s", (org,)
					)
				connection.commit()
				connection.close()

	def test_command_reports_existing_duplicates_without_changing_rows(self):
		# A connection-local table models a site before the index was installed.
		frappe.db.sql("""CREATE TEMPORARY TABLE `tabPLT Organization Membership`
			(name varchar(140), organization varchar(140), user varchar(140), status varchar(140))""")
		try:
			for row in (
				("a", "org", "active"),
				("b", "org", "active"),
				("c", "org", "ended"),
				("d", "other", "active"),
			):
				frappe.db.sql(INSERT, row)
			with self.assertRaisesRegex(frappe.ValidationError, "report-duplicate-memberships"):
				ensure_active_membership_unique.execute()
			command = next(c for c in commands.commands if c.name == "report-duplicate-memberships")
			with (
				patch.object(frappe, "init"),
				patch.object(frappe, "connect"),
				patch.object(frappe, "destroy"),
			):
				command_result = CliRunner().invoke(
					command, obj=frappe._dict(sites=[frappe.local.site]), catch_exceptions=False
				)
			self.assertEqual(command_result.exit_code, 0)
			self.assertEqual(
				json.loads(command_result.output),
				[{"organization": "org", "user": "Administrator", "active_count": 2}],
			)
			self.assertEqual(frappe.db.sql("SELECT COUNT(*) FROM `tabPLT Organization Membership`")[0][0], 4)
		finally:
			frappe.db.rollback()
			frappe.db.sql("DROP TEMPORARY TABLE `tabPLT Organization Membership`")
