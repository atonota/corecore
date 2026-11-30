"""G-64: the sold HRMS TR types keep a change history (AJA-3164). Written before the code.

The test reads the meta of the running test site after migrate, because the ERPNext version
of the tenant image was not verified. Run it on a Frappe test site with HRMS TR installed:
`backend/dev/bin/test hrms_tr --module hrms_tr.tests.test_audited_doctypes`.
"""

import unittest
from unittest.mock import patch

try:
	import frappe
	from frappe.tests import IntegrationTestCase

	from hrms_tr import hooks, setup
except ImportError:  # Outside a bench the test is skipped.
	frappe = None
	IntegrationTestCase = unittest.TestCase

LEAVE = "Leave Application"


@unittest.skipIf(frappe is None, "Needs a Frappe test site with HRMS TR installed.")
class AuditedDoctypesTest(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.db.rollback()
		for doctype in hooks.audited_doctypes:
			frappe.clear_cache(doctype=doctype)
		super().tearDown()

	def owned(self):
		return frappe.get_all(
			"Property Setter",
			filters={"property": "track_changes", "module": "HRMS TR", "is_system_generated": 1},
			fields=["doc_type", "value"],
		)

	def test_every_listed_type_tracks_changes_after_migrate(self):
		for doctype in hooks.audited_doctypes:
			with self.subTest(doctype=doctype):
				self.assertEqual(frappe.get_meta(doctype).track_changes, 1)

	def test_leave_application_tracking_comes_from_this_setter(self):
		# The HRMS type ships with tracking off. The setter of HRMS TR turns it on.
		self.assertIn(frappe._dict(doc_type=LEAVE, value="1"), self.owned())

	def test_uninstall_removes_the_owned_setters(self):
		self.assertTrue(self.owned())
		installed = [app for app in frappe.get_installed_apps() if app != "hrms_tr"]
		with (
			patch.object(frappe, "get_installed_apps", return_value=installed),
			patch.object(frappe.db, "commit"),
		):
			setup.remove_audited_setters()
		self.assertEqual(self.owned(), [])
		frappe.clear_cache(doctype=LEAVE)
		self.assertFalse(frappe.get_meta(LEAVE).track_changes)
