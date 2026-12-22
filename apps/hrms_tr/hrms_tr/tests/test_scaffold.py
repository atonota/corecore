"""G-102 and G-107: install, export, sidebar, notification and translation (AJA-7178).

Written before the code. The source checks are in `dev/tests/test_hrms_tr_scaffold.py`.
Run this file on a Frappe test site with HRMS TR installed:
`dev/bin/test hrms_tr --module hrms_tr.tests.test_scaffold`.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
	import frappe
	from frappe.tests import IntegrationTestCase
except ImportError:  # Outside a bench the test is skipped.
	frappe = None
	IntegrationTestCase = unittest.TestCase

MODULE = "HRMS TR"
SIDEBAR = "HRMS TR"
NOTIFICATION = "HRT Leave Decision"
SENDER = "frappe.email.doctype.notification.notification.enqueue_create_notification"
SHIPPED = Path(__file__).resolve().parents[1] / "fixtures"
TENANT_ROLE = "Tenant Field Officer"
TENANT_SETTER = "Leave Application-description-hidden"


def declared_fixtures():
	# Imported here: a missing hook must fail the test, not skip it.
	from hrms_tr import hooks

	return hooks.fixtures


def shipped_names(entry):
	path = SHIPPED / f"{entry['prefix']}_{frappe.scrub(entry['dt'])}.json"
	return {row["name"] for row in json.loads(path.read_text(encoding="utf-8"))}


def owned_records():
	"""Every record the app brings to a site, without the time stamps of its last write."""
	state = {}
	for entry in declared_fixtures():
		names = frappe.get_all(
			entry["dt"],
			filters=entry.get("filters"),
			or_filters=entry.get("or_filters"),
			pluck="name",
			order_by="name asc",
			limit_page_length=0,
		)
		# A fixture import writes the record again. The content must stay the same.
		state[entry["dt"]] = {
			name: frappe.get_doc(entry["dt"], name).as_dict(no_default_fields=True) for name in names
		}
	for doctype, filters in (
		("Sidebar", {"module": MODULE}),
		("Notification", {"module": MODULE}),
		("Module Def", {"app_name": "hrms_tr"}),
		("Role Profile", {"name": ["like", "HRT %"]}),
	):
		state[doctype] = sorted(frappe.get_all(doctype, filters=filters, pluck="name", limit_page_length=0))
	state["installed"] = frappe.get_installed_apps().count("hrms_tr")
	return state


@unittest.skipIf(frappe is None, "Needs a Frappe test site with HRMS TR installed.")
class ScaffoldSiteTest(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.lang = frappe.local.lang

	def tearDown(self):
		frappe.db.rollback()
		frappe.local.lang = self.lang
		super().tearDown()

	def test_second_install_and_second_sync_change_nothing(self):
		from frappe.installer import install_app
		from frappe.model.sync import sync_for
		from frappe.utils.fixtures import sync_fixtures

		from hrms_tr import role_profiles

		before = owned_records()
		self.assertEqual(before["installed"], 1)
		self.assertEqual(before["Sidebar"], [SIDEBAR])
		self.assertEqual(before["Notification"], [NOTIFICATION])

		install_app("hrms_tr")
		sync_for("hrms_tr")
		sync_fixtures("hrms_tr")
		role_profiles.ensure()

		self.assertEqual(owned_records(), before)

	def test_filtered_export_holds_the_app_records_and_no_tenant_record(self):
		from frappe.core.doctype.data_import.data_import import export_json

		frappe.get_doc({"doctype": "Role", "role_name": TENANT_ROLE, "desk_access": 0}).insert()
		frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocField",
				"doc_type": "Leave Application",
				"field_name": "description",
				"property": "hidden",
				"property_type": "Check",
				"value": "1",
			}
		).insert()
		self.assertTrue(frappe.db.exists("Property Setter", TENANT_SETTER))

		with tempfile.TemporaryDirectory() as folder:
			for entry in declared_fixtures():
				with self.subTest(doctype=entry["dt"]):
					path = Path(folder) / f"{frappe.scrub(entry['dt'])}.json"
					export_json(
						entry["dt"],
						str(path),
						filters=entry.get("filters"),
						or_filters=entry.get("or_filters"),
						order_by="idx asc, creation asc",
					)
					exported = {row["name"] for row in json.loads(path.read_text(encoding="utf-8"))}
					self.assertEqual(exported, shipped_names(entry))
					self.assertFalse(exported & {TENANT_ROLE, TENANT_SETTER})

	def test_sidebar_and_notification_are_standard_records_of_the_module(self):
		sidebar = frappe.get_doc("Sidebar", SIDEBAR)
		self.assertEqual((sidebar.standard, sidebar.app, sidebar.module), (1, "hrms_tr", MODULE))
		self.assertTrue(sidebar.is_exported())
		for link in sidebar.items:
			if link.type == "Link":
				with self.subTest(link=link.label):
					self.assertTrue(frappe.db.exists(link.link_type, link.link_to))

		alert = frappe.get_doc("Notification", NOTIFICATION)
		self.assertEqual((alert.is_standard, alert.enabled, alert.module), (1, 1, MODULE))
		self.assertEqual(alert.channel, "System Notification")
		self.assertEqual(alert.document_type, "Leave Application")

	def test_po_catalogue_translates_through_frappe(self):
		from frappe.gettext.translate import compile_translations, get_translations_from_mo
		from frappe.translate import clear_cache

		compile_translations("hrms_tr", "tr", force=True)
		compiled = get_translations_from_mo("tr", "hrms_tr")
		self.assertEqual(
			compiled.get("Your leave request was approved.:hrms_tr"),
			"İzin talebiniz onaylandı.",  # noqa: RUF001 - Turkish text is tested on purpose
		)

		clear_cache()
		frappe.local.lang = "tr"
		self.assertEqual(
			frappe._("Your leave request was rejected.", context="hrms_tr"), "İzin talebiniz reddedildi."
		)

	def test_notification_reaches_the_applicant_in_turkish(self):
		from frappe.email.doctype.notification.notification import get_context
		from frappe.translate import clear_cache

		alert = frappe.get_doc("Notification", NOTIFICATION)
		leave = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"name": "HR-LAP-TEST-0001",
				"owner": "applicant@example.test",
				"modified_by": "Administrator",
				"status": "Approved",
				"docstatus": 1,
			}
		)
		open_leave = frappe.get_doc({"doctype": "Leave Application", "status": "Open", "docstatus": 1})
		self.assertTrue(frappe.safe_eval(alert.condition, None, get_context(leave)))
		self.assertFalse(frappe.safe_eval(alert.condition, None, get_context(open_leave)))

		clear_cache()
		frappe.local.lang = "tr"
		sent = {}
		for status, subject in (
			("Approved", "İzin talebiniz onaylandı."),  # noqa: RUF001 - Turkish text is tested on purpose
			("Rejected", "İzin talebiniz reddedildi."),
		):
			leave.status = status
			with patch(SENDER) as sender:
				alert.send(leave)
			users, log = sender.call_args.args
			sent[status] = (users, log["subject"], log["document_type"], log["document_name"])
			self.assertEqual(
				sent[status], (["applicant@example.test"], subject, "Leave Application", "HR-LAP-TEST-0001")
			)
			self.assertNotIn("{{", log["email_content"] or "")
