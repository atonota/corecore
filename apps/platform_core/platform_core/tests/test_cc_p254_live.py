# SPDX-License-Identifier: MIT
"""CC-P254 live bench check: NFC save, unique rejection, Code passthrough and the legacy counter.

The test runs only on a live Frappe site backed by MariaDB utf8mb4 / utf8mb4_unicode_ci.
It creates a temporary custom DocType with synthetic records and removes it afterwards.
The sandboxed CC-P254 behaviour tests stay in `test_cc_p254.py`, which also owns the shared
sample strings and the module loading used here.
"""

import unittest

from platform_core.tests.test_cc_p254 import (
	COMPOSED_CICEK,
	COMPOSED_ISTANBUL,
	DECOMPOSED_CICEK,
	DECOMPOSED_ISTANBUL,
	REAL_FRAPPE,
	meta_api,
)


@unittest.skipUnless(REAL_FRAPPE, "Live Frappe and MariaDB bench integration test.")
class TestCCP254LiveSiteDatabase(unittest.TestCase):
	"""End-to-end check on a live Frappe site backed by MariaDB utf8mb4 / utf8mb4_unicode_ci."""

	LIVE_DOCTYPE = "PLT CCP254 Trial Record"

	def setUp(self):
		import frappe

		self.live_frappe = frappe
		self.previous_user = frappe.session.user
		frappe.set_user("Administrator")
		if not frappe.db.exists("DocType", self.LIVE_DOCTYPE):
			doctype_doc = frappe.get_doc(
				{
					"doctype": "DocType",
					"name": self.LIVE_DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "hash",
					"description": "Temporary CC-P254 Unicode NFC trial record.",
					"fields": [
						{
							"fieldname": "city",
							"fieldtype": "Data",
							"label": "City",
							"description": "City name.",
						},
						{
							"fieldname": "unique_title",
							"fieldtype": "Data",
							"label": "Unique Title",
							"unique": 1,
							"description": "Unique title.",
						},
						{
							"fieldname": "script_code",
							"fieldtype": "Code",
							"label": "Script Code",
							"description": "Raw code text.",
						},
					],
					"permissions": [{"role": "System Manager", "read": 1, "write": 1, "create": 1, "delete": 1}],
				}
			)
			doctype_doc.insert()

	def tearDown(self):
		frappe = self.live_frappe
		try:
			if frappe.db.exists("DocType", self.LIVE_DOCTYPE):
				for existing_name in frappe.get_all(self.LIVE_DOCTYPE, pluck="name", limit=200):
					frappe.delete_doc(self.LIVE_DOCTYPE, existing_name, force=True)
				frappe.delete_doc("DocType", self.LIVE_DOCTYPE, force=True)
		finally:
			frappe.set_user(self.previous_user)

	def test_live_mariadb_nfc_unique_code_and_counter(self):
		frappe = self.live_frappe
		saved = frappe.get_doc(
			{
				"doctype": self.LIVE_DOCTYPE,
				"city": DECOMPOSED_ISTANBUL,
				"unique_title": COMPOSED_CICEK,
				"script_code": DECOMPOSED_ISTANBUL,
			}
		).insert()

		stored_city, stored_code = frappe.db.get_value(
			self.LIVE_DOCTYPE, saved.name, ["city", "script_code"]
		)
		self.assertEqual(stored_city, COMPOSED_ISTANBUL)
		self.assertEqual(stored_code, DECOMPOSED_ISTANBUL)

		duplicate = frappe.get_doc(
			{
				"doctype": self.LIVE_DOCTYPE,
				"city": "Ankara",
				"unique_title": DECOMPOSED_CICEK,
			}
		)
		with self.assertRaises(frappe.UniqueValidationError):
			duplicate.insert()

		# Simulate a legacy row written before NFC normalization existed.
		frappe.db.set_value(
			self.LIVE_DOCTYPE, saved.name, "city", DECOMPOSED_ISTANBUL, update_modified=False
		)
		frappe.local.form_dict = frappe._dict({"doctype": self.LIVE_DOCTYPE})
		report = meta_api.count_unnormalized_text(doctype=self.LIVE_DOCTYPE)
		self.assertEqual(
			report,
			{
				"field_count": 1,
				"record_count": 1,
				"fields": [
					{
						"doctype": self.LIVE_DOCTYPE,
						"fieldname": "city",
						"fieldtype": "Data",
						"record_count": 1,
					}
				],
			},
		)
		# The counter must not rewrite the legacy value.
		self.assertEqual(frappe.db.get_value(self.LIVE_DOCTYPE, saved.name, "city"), DECOMPOSED_ISTANBUL)


if __name__ == "__main__":
	unittest.main()
