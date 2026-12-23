# SPDX-License-Identifier: MIT
"""G-153: the limits of a tenant's customizations (AJA-7050). Written before the code (D-2).

G-97 already keeps a tenant field on a business type and names it with the `custom_` prefix
(`test_customization.py`). This file checks the same two rules through a direct call, and the
three new rules of G-153:

1. A type gets at most `CUSTOM_FIELD_LIMIT` tenant fields.
2. The tenant's fields and settings are exported and imported again (round trip).
3. Before an upgrade a report lists the tenant's fields and their problems (X-21).
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import update_password

from platform_core.access import customization, tenant_admin, tenant_customizations
from platform_core.access.tests.base import PASSWORD

HOLDER = "g153.yonetici@example.test"
OUTSIDER = "g153.disari@example.test"
# A business type of ERPNext (the same type as in `test_customization.py`).
TARGET = "Sales Partner Type"
CLOSED = "User"
PREFIX = "custom_g153_"


def _user(email: str, roles: list[str]) -> None:
	if frappe.db.exists("User", email):
		doc = frappe.get_doc("User", email)
		doc.set("roles", [{"role": role} for role in roles])
		doc.save(ignore_permissions=True)
	else:
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name=email.split("@")[0],
			send_welcome_email=0,
			roles=[{"role": role} for role in roles],
		).insert(ignore_permissions=True)
	update_password(email, PASSWORD)


class TestTenantCustomizations(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.clean()
		tenant_admin.ensure_permissions()
		_user(HOLDER, [tenant_admin.ROLE])
		_user(OUTSIDER, [])
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDownClass()

	@staticmethod
	def clean():
		frappe.set_user("Administrator")
		frappe.db.delete(
			"Property Setter",
			{"doc_type": TARGET, "field_name": ("like", PREFIX + "%")},
		)
		for doctype in (TARGET, CLOSED):
			for name in frappe.get_all(
				"Custom Field",
				filters={"dt": doctype, "fieldname": ("like", PREFIX + "%")},
				pluck="name",
			):
				frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)
		frappe.clear_cache()

	def setUp(self):
		super().setUp()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def tearDown(self):
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDown()

	def add_field(self, fieldname: str, doctype: str = TARGET, **values):
		"""Adds a field as the current user, through the normal permission check."""
		return frappe.get_doc(
			{
				"doctype": "Custom Field",
				"dt": doctype,
				"fieldname": fieldname,
				"label": fieldname.replace("_", " ").title(),
				"fieldtype": "Data",
				**values,
			}
		).insert()

	def tenant_fields(self) -> list[str]:
		return sorted(
			frappe.get_all(
				"Custom Field",
				filters={"dt": TARGET, "fieldname": ("like", PREFIX + "%")},
				pluck="fieldname",
			)
		)

	# --- acceptance 1: only allowed types ---

	def test_field_on_a_closed_type_is_refused(self):
		frappe.set_user(HOLDER)
		with self.assertRaises(frappe.PermissionError):
			self.add_field(PREFIX + "kapali", doctype=CLOSED)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Custom Field", {"dt": CLOSED, "fieldname": PREFIX + "kapali"}))

	def test_field_on_an_allowed_type_is_added(self):
		frappe.set_user(HOLDER)
		self.add_field(PREFIX + "acik")
		self.assertEqual(self.tenant_fields(), [PREFIX + "acik"])

	# --- acceptance 2: the prefix ---

	def test_field_without_the_prefix_is_refused(self):
		frappe.set_user(HOLDER)
		with self.assertRaises(frappe.PermissionError):
			self.add_field("g153_oneksiz")
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Custom Field", {"dt": TARGET, "fieldname": "g153_oneksiz"}))

	# --- acceptance 3: the limit ---

	def test_limit_is_a_positive_number(self):
		self.assertIsInstance(tenant_admin.CUSTOM_FIELD_LIMIT, int)
		self.assertGreater(tenant_admin.CUSTOM_FIELD_LIMIT, 0)

	def test_field_over_the_limit_is_refused(self):
		existing = frappe.db.count("Custom Field", {"dt": TARGET, "is_system_generated": 0})
		with patch.object(tenant_admin, "CUSTOM_FIELD_LIMIT", existing + 2):
			frappe.set_user(HOLDER)
			self.add_field(PREFIX + "bir")
			self.add_field(PREFIX + "iki")
			with self.assertRaises(frappe.PermissionError):
				self.add_field(PREFIX + "uc")
		self.assertEqual(self.tenant_fields(), [PREFIX + "bir", PREFIX + "iki"])

	def test_changing_a_field_under_the_limit_is_allowed(self):
		existing = frappe.db.count("Custom Field", {"dt": TARGET, "is_system_generated": 0})
		with patch.object(tenant_admin, "CUSTOM_FIELD_LIMIT", existing + 1):
			frappe.set_user(HOLDER)
			doc = self.add_field(PREFIX + "tek")
			# The field already counts. A change of its label is not a new field.
			doc.label = "G153 Yeni Ad"
			doc.save()
		self.assertEqual(frappe.db.get_value("Custom Field", doc.name, "label"), "G153 Yeni Ad")

	def test_system_manager_is_not_limited(self):
		existing = frappe.db.count("Custom Field", {"dt": TARGET, "is_system_generated": 0})
		with patch.object(tenant_admin, "CUSTOM_FIELD_LIMIT", existing):
			frappe.set_user("Administrator")
			self.add_field(PREFIX + "yonetim")
		self.assertEqual(self.tenant_fields(), [PREFIX + "yonetim"])

	# --- acceptance 4: export and import ---

	def test_export_and_import_round_trip(self):
		frappe.set_user(HOLDER)
		self.add_field(PREFIX + "not", description="G153 aciklama")
		self.add_field(PREFIX + "tarih", fieldtype="Date", insert_after=PREFIX + "not")
		customization.set_field_property(TARGET, PREFIX + "not", "label", "G153 Etiket")
		customization.set_field_property(TARGET, PREFIX + "tarih", "hidden", 1)
		exported = tenant_customizations.export_customizations(TARGET)

		self.assertEqual(exported["format"], tenant_customizations.FORMAT)
		self.assertEqual(exported["version"], tenant_customizations.VERSION)
		fields = {row["fieldname"]: row for row in exported["fields"]}
		self.assertEqual(set(fields), {PREFIX + "not", PREFIX + "tarih"})
		self.assertEqual(fields[PREFIX + "tarih"]["fieldtype"], "Date")
		self.assertEqual(fields[PREFIX + "not"]["description"], "G153 aciklama")
		self.assertEqual(len(exported["properties"]), 2)

		# The tenant loses its fields, then loads the file again.
		frappe.set_user("Administrator")
		self.clean()
		self.assertEqual(self.tenant_fields(), [])
		frappe.set_user(HOLDER)
		written = tenant_customizations.import_customizations(exported)
		self.assertEqual(written, {"fields": 2, "properties": 2})
		self.assertEqual(tenant_customizations.export_customizations(TARGET), exported)

	def test_import_runs_twice_without_a_copy(self):
		frappe.set_user(HOLDER)
		self.add_field(PREFIX + "bir")
		exported = tenant_customizations.export_customizations(TARGET)
		tenant_customizations.import_customizations(exported)
		self.assertEqual(self.tenant_fields(), [PREFIX + "bir"])

	def test_export_leaves_out_application_fields(self):
		frappe.set_user("Administrator")
		frappe.get_doc(
			doctype="Custom Field",
			dt=TARGET,
			fieldname=PREFIX + "uygulama",
			label="G153 Uygulama",
			fieldtype="Data",
			is_system_generated=1,
		).insert(ignore_permissions=True)
		frappe.set_user(HOLDER)
		exported = tenant_customizations.export_customizations(TARGET)
		self.assertNotIn(PREFIX + "uygulama", {row["fieldname"] for row in exported["fields"]})

	def test_import_refuses_a_closed_type_and_writes_nothing(self):
		frappe.set_user(HOLDER)
		export_file = {
			"format": tenant_customizations.FORMAT,
			"version": tenant_customizations.VERSION,
			"fields": [
				{"dt": TARGET, "fieldname": PREFIX + "iyi", "label": "Iyi", "fieldtype": "Data"},
				{"dt": CLOSED, "fieldname": PREFIX + "kotu", "label": "Kotu", "fieldtype": "Data"},
			],
			"properties": [],
		}
		with self.assertRaises(frappe.PermissionError):
			tenant_customizations.import_customizations(export_file)
		self.assertEqual(self.tenant_fields(), [])

	def test_import_refuses_unknown_keys_and_formats(self):
		frappe.set_user(HOLDER)
		base = {"format": tenant_customizations.FORMAT, "version": tenant_customizations.VERSION}
		field = {"dt": TARGET, "fieldname": PREFIX + "a", "label": "A", "fieldtype": "Data"}
		cases = {
			"format": {**base, "format": "baska", "fields": [], "properties": []},
			"version": {**base, "version": 99, "fields": [], "properties": []},
			"fetch_from": {**base, "fields": [{**field, "fetch_from": "x.y"}], "properties": []},
			"prefix": {**base, "fields": [{**field, "fieldname": "g153_a"}], "properties": []},
			"property": {
				**base,
				"fields": [],
				"properties": [
					{"doctype": TARGET, "fieldname": PREFIX + "a", "property": "permlevel", "value": "0"}
				],
			},
			"not a list": {**base, "fields": "x", "properties": []},
		}
		for case, export_file in cases.items():
			with self.subTest(case=case):
				with self.assertRaises(frappe.ValidationError):
					tenant_customizations.import_customizations(export_file)
		self.assertEqual(self.tenant_fields(), [])

	def test_export_and_import_need_a_manager(self):
		frappe.set_user(OUTSIDER)
		with self.assertRaises(frappe.PermissionError):
			tenant_customizations.export_customizations(TARGET)
		with self.assertRaises(frappe.PermissionError):
			tenant_customizations.import_customizations(
				{"format": tenant_customizations.FORMAT, "version": 1, "fields": [], "properties": []}
			)

	# --- acceptance 5: the report before an upgrade ---

	def test_upgrade_report_lists_the_tenant_fields(self):
		frappe.set_user(HOLDER)
		self.add_field(PREFIX + "rapor")
		customization.set_field_property(TARGET, PREFIX + "rapor", "label", "G153 Rapor")
		frappe.set_user("Administrator")
		report = tenant_customizations.upgrade_report()
		rows = {(row["doctype"], row["fieldname"]): row for row in report["fields"]}
		row = rows[(TARGET, PREFIX + "rapor")]
		self.assertEqual(row["fieldtype"], "Data")
		self.assertEqual(row["problems"], [])
		self.assertIn(
			(TARGET, PREFIX + "rapor", "label"),
			{(p["doctype"], p["fieldname"], p["property"]) for p in report["properties"]},
		)
		self.assertEqual(report["limit"], tenant_admin.CUSTOM_FIELD_LIMIT)
		self.assertGreaterEqual(report["counts"][TARGET], 1)

	def test_upgrade_report_names_the_problems(self):
		frappe.set_user("Administrator")
		self.add_field(PREFIX + "yetim", insert_after="g153_olmayan_alan")
		report = tenant_customizations.upgrade_report()
		row = next(r for r in report["fields"] if r["fieldname"] == PREFIX + "yetim")
		self.assertIn("insert_after_missing", row["problems"])
		existing = report["counts"][TARGET]
		with patch.object(tenant_admin, "CUSTOM_FIELD_LIMIT", existing - 1):
			report = tenant_customizations.upgrade_report()
		row = next(r for r in report["fields"] if r["fieldname"] == PREFIX + "yetim")
		self.assertIn("over_limit", row["problems"])

	def test_upgrade_report_needs_a_system_manager(self):
		frappe.set_user(HOLDER)
		with self.assertRaises(frappe.PermissionError):
			tenant_customizations.upgrade_report()
