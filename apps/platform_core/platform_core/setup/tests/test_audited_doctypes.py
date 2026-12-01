"""G-64: change tracking on the types an installed app lists (AJA-3164). Written before the code.

An app lists document types in the `audited_doctypes` hook. After migrate the step turns on
"track_changes" through a Property Setter of the listing app's module. The app's uninstall
step removes only those setters. The test uses the Frappe type "Calendar View" and a made-up hook
value, so Platform Core names no sold app.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

DOCTYPE = "Calendar View"
APP = "frappe"
SETTER = {"doc_type": DOCTYPE, "doctype_or_field": "DocType", "property": "track_changes"}


class TestAuditedDoctypes(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		from platform_core.setup import audited_doctypes

		self.step = audited_doctypes
		frappe.db.delete("Property Setter", SETTER)
		frappe.clear_cache(doctype=DOCTYPE)
		self.module = frappe.get_module_list(APP)[0]

	def tearDown(self):
		frappe.db.rollback()
		frappe.clear_cache(doctype=DOCTYPE)
		super().tearDown()

	def listed(self, doctype_apps):
		return patch.object(self.step, "listed_doctypes", return_value=doctype_apps)

	def test_step_turns_tracking_on_with_the_listing_app_module(self):
		self.assertFalse(frappe.get_meta(DOCTYPE).track_changes)
		with self.listed({DOCTYPE: APP}):
			self.step.ensure()
		self.assertEqual(frappe.get_meta(DOCTYPE).track_changes, 1)
		row = frappe.get_all("Property Setter", filters=SETTER, fields=["value", "module"])
		self.assertEqual([(r.value, r.module) for r in row], [("1", self.module)])

	def test_second_run_writes_nothing(self):
		with self.listed({DOCTYPE: APP}):
			self.step.ensure()
			self.step.ensure()
		self.assertEqual(frappe.db.count("Property Setter", SETTER), 1)

	def test_type_already_tracked_gets_no_setter(self):
		with self.listed({"User": APP}):
			before = frappe.db.count("Property Setter", {"doc_type": "User", "property": "track_changes"})
			self.step.ensure()
			after = frappe.db.count("Property Setter", {"doc_type": "User", "property": "track_changes"})
		self.assertTrue(frappe.get_meta("User").track_changes)
		self.assertEqual(before, after)

	def test_missing_type_is_skipped(self):
		with self.listed({"PLT Deneme Yok 3164": APP}):
			self.step.ensure()
		self.assertFalse(frappe.db.exists("Property Setter", {"doc_type": "PLT Deneme Yok 3164"}))

	def test_remove_deletes_only_the_app_setters(self):
		with self.listed({DOCTYPE: APP}):
			self.step.ensure()
		other = frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocType",
				"doc_type": "ToDo",
				"property": "track_changes",
				"property_type": "Check",
				"value": "1",
				"is_system_generated": 0,
			}
		).insert(ignore_permissions=True)
		self.step.remove(APP)
		self.assertFalse(frappe.db.exists("Property Setter", SETTER))
		self.assertFalse(frappe.get_meta(DOCTYPE).track_changes)
		self.assertTrue(frappe.db.exists("Property Setter", other.name))

	def test_hook_values_come_from_installed_apps(self):
		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "one", "two"]),
			patch.object(
				frappe,
				"get_hooks",
				side_effect=lambda hook, app_name: {"one": ["A", "B"], "two": ["B", "C"]}.get(app_name, []),
			),
		):
			self.assertEqual(self.step.listed_doctypes(), {"A": "one", "B": "one", "C": "two"})
