# SPDX-License-Identifier: MIT
"""G-132: the surrogate persistent identity of User, Contact and Employee records (AJA-109).

The tests run on a separate test site through `dev/bin/test`. That site has ERPNext, so the
Employee document type exists there. Every record is synthetic.
The tests were written before the implementation. The read endpoint has its own tests.
The existing identity tests guard `identity.helpers.is_safe_redirect`; this work does not touch it.
"""

import re
import secrets
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase

FIELD = "custom_plt_surrogate_id"
SURROGATE_PATTERN = r"rid_[a-p]{32}"
DOCTYPES = ("User", "Contact", "Employee")
COMPANY = "G132 Synthetic Company"
ABSENT_DOCTYPE = "G132 Absent Document Type"
# Shapes of personal data that must never appear in a surrogate ID.
PERSONAL_PATTERNS = {
	"email": r"[^\s/@]+@[^\s/@]+\.[^\s/@]+",
	"telephone": r"\+?\d[\d ().-]{8,}\d",
	"national_id": r"(?<!\d)[1-9]\d{10}(?!\d)",
	"tax_id": r"(?<!\d)\d{10}(?!\d)",
}


class TestRecordIdentity(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.previous_user = frappe.session.user
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user(self.previous_user)
		super().tearDown()

	def new_contact(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "Synthetic " + secrets.token_hex(8),
				"last_name": "Example",
				**fields,
			}
		).insert()

	def new_user(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "User",
				"email": f"g132-{secrets.token_hex(8)}@example.test",
				"first_name": "Synthetic",
				"last_name": "Example",
				"send_welcome_email": 0,
				"user_type": "Website User",
				"language": "en",
				**fields,
			}
		).insert()

	def new_employee(self, **fields):
		if not frappe.db.exists("DocType", "Employee"):
			self.skipTest("This site has no Employee document type.")
		if not frappe.db.exists("Gender", "Other"):
			frappe.get_doc(doctype="Gender", gender="Other").insert()
		if not frappe.db.exists("Company", COMPANY):
			# Written directly: the company setup of ERPNext is not the subject of this test.
			company = frappe.get_doc(
				doctype="Company",
				company_name=COMPANY,
				abbr="G132",
				default_currency="TRY",
				country="Türkiye",
			)
			company.name = COMPANY
			company.db_insert()
		return frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "Synthetic " + secrets.token_hex(8),
				"last_name": "Example",
				"company": COMPANY,
				"status": "Active",
				"gender": "Other",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"create_user_permission": 0,
				**fields,
			}
		).insert()

	def new_record(self, doctype, **fields):
		return {"User": self.new_user, "Contact": self.new_contact, "Employee": self.new_employee}[doctype](
			**fields
		)

	def new_name(self, doctype):
		if doctype == "User":
			return f"g132-renamed-{secrets.token_hex(8)}@example.test"
		return "Synthetic renamed " + secrets.token_hex(8)

	def assert_surrogate(self, doc):
		surrogate_id = doc.get(FIELD)
		self.assertIsInstance(surrogate_id, str, f"A {doc.doctype} record must have a surrogate ID.")
		self.assertRegex(surrogate_id, rf"\A{SURROGATE_PATTERN}\Z")
		self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, FIELD), surrogate_id)
		for kind, pattern in PERSONAL_PATTERNS.items():
			with self.subTest(doctype=doc.doctype, pattern=kind):
				self.assertEqual(len(re.findall(pattern, surrogate_id)), 0)
		# The record's own name and name parts are not in the value either.
		for part in (doc.name, doc.get("first_name"), doc.get("last_name"), doc.get("email")):
			if part:
				with self.subTest(doctype=doc.doctype, part="own name"):
					self.assertNotIn(part.lower(), surrogate_id.lower())
		return surrogate_id

	def stored_identities(self):
		return {
			doctype: dict(frappe.get_all(doctype, fields=["name", FIELD], as_list=True))
			for doctype in DOCTYPES
			if frappe.db.exists("DocType", doctype)
		}

	# Acceptance 1 and 6: a new record gets a surrogate ID with no personal data shape.
	def test_new_user_receives_persisted_surrogate(self):
		self.assert_surrogate(self.new_user())

	def test_new_contact_receives_persisted_surrogate(self):
		self.assert_surrogate(self.new_contact())

	def test_new_employee_receives_persisted_surrogate(self):
		self.assert_surrogate(self.new_employee())

	def test_field_is_described_read_only_and_not_copied(self):
		for doctype in DOCTYPES:
			if not frappe.db.exists("DocType", doctype):
				continue
			with self.subTest(doctype=doctype):
				field = frappe.get_meta(doctype).get_field(FIELD)
				self.assertIsNotNone(field, f"{doctype} has no {FIELD} field.")
				self.assertEqual(field.fieldtype, "Data")
				self.assertEqual((field.read_only, field.no_copy, field.unique), (1, 1, 1))
				self.assertTrue(field.description)

	# Acceptance 4: the values differ and the database holds a unique index.
	def test_different_records_have_different_surrogates(self):
		values = [self.assert_surrogate(self.new_contact()) for _index in range(12)]
		values.append(self.assert_surrogate(self.new_user()))
		values.append(self.assert_surrogate(self.new_employee()))
		self.assertEqual(len(values), len(set(values)))

	def test_database_has_unique_index(self):
		for doctype in DOCTYPES:
			if not frappe.db.exists("DocType", doctype):
				continue
			with self.subTest(doctype=doctype):
				self.assertTrue(
					frappe.db.get_column_index(f"tab{doctype}", FIELD, unique=True),
					f"tab{doctype} has no unique index on {FIELD}.",
				)

	def test_database_rejects_duplicate_identity(self):
		first_id = self.assert_surrogate(self.new_contact())
		second = self.new_contact()
		second_id = self.assert_surrogate(second)
		# Document validation is bypassed only here, to prove that the database itself refuses a collision.
		with self.assertRaises(Exception) as refused:
			frappe.db.set_value("Contact", second.name, FIELD, first_id)
		self.assertTrue(frappe.db.is_unique_key_violation(refused.exception), repr(refused.exception))
		self.assertEqual(frappe.db.get_value("Contact", second.name, FIELD), second_id)

	# Acceptance 5: the value comes from the `secrets` module.
	def test_identity_comes_from_the_secure_random_source(self):
		from platform_core import record_identity

		with mock.patch.object(
			record_identity.secrets, "token_bytes", return_value=bytes(range(16))
		) as source:
			surrogate_id = record_identity.new_id()
		source.assert_called_once_with(16)
		# Each half byte becomes one letter: 0 is "a" and 15 is "p".
		self.assertEqual(surrogate_id, "rid_" + "aaabacadaeafagahaiajakalamanaoap")

	def test_incoming_personal_value_is_not_used_as_surrogate(self):
		for doctype in DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assert_surrogate(self.new_record(doctype, **{FIELD: "synthetic@example.test"}))

	# Acceptance 7: a rename keeps the surrogate ID, for each document type.
	def test_rename_preserves_user_identity(self):
		self.assert_rename_preserves_identity("User")

	def test_rename_preserves_contact_identity(self):
		self.assert_rename_preserves_identity("Contact")

	def test_rename_preserves_employee_identity(self):
		self.assert_rename_preserves_identity("Employee")

	def assert_rename_preserves_identity(self, doctype):
		doc = self.new_record(doctype)
		original_id = self.assert_surrogate(doc)
		new_name = self.new_name(doctype)
		frappe.rename_doc(doctype, doc.name, new_name, force=True, rebuild_search=False, show_alert=False)
		self.assertFalse(frappe.db.exists(doctype, doc.name))
		self.assertEqual(self.assert_surrogate(frappe.get_doc(doctype, new_name)), original_id)

	def test_regular_update_preserves_identity(self):
		for doctype in DOCTYPES:
			with self.subTest(doctype=doctype):
				doc = self.new_record(doctype)
				original_id = self.assert_surrogate(doc)
				doc.last_name = "Updated example"
				doc.save()
				self.assertEqual(self.assert_surrogate(doc.reload()), original_id)

	# Acceptance 8: a copy gets a new surrogate ID.
	def test_copy_gets_new_identity(self):
		for doctype in ("Contact", "Employee"):
			with self.subTest(doctype=doctype):
				original = self.new_record(doctype)
				original_id = self.assert_surrogate(original)
				copy = frappe.copy_doc(original)
				self.assertEqual(copy.get(FIELD), original_id, "Frappe copies the value into the draft.")
				copy.first_name = "Synthetic copy " + secrets.token_hex(8)
				copy.insert()
				self.assertNotEqual(self.assert_surrogate(copy), original_id)
				self.assertEqual(self.assert_surrogate(original.reload()), original_id)

	# Acceptance 9: a user cannot change the surrogate ID through the API write functions.
	def test_identity_cannot_be_replaced_through_document_save(self):
		for doctype in DOCTYPES:
			with self.subTest(doctype=doctype):
				doc = self.new_record(doctype)
				original_id = self.assert_surrogate(doc)
				doc.set(FIELD, "rid_" + "a" * 32)
				with self.assertRaises(frappe.ValidationError):
					doc.save()
				self.assertEqual(frappe.db.get_value(doctype, doc.name, FIELD), original_id)

	def test_identity_cannot_be_replaced_through_api_set_value(self):
		from frappe.client import set_value

		for doctype in DOCTYPES:
			with self.subTest(doctype=doctype):
				doc = self.new_record(doctype)
				original_id = self.assert_surrogate(doc)
				with self.assertRaises(frappe.ValidationError):
					set_value(doctype, doc.name, FIELD, "rid_" + "b" * 32)
				self.assertEqual(frappe.db.get_value(doctype, doc.name, FIELD), original_id)

	def test_identity_cannot_be_replaced_through_api_save(self):
		from frappe.client import save

		doc = self.new_contact()
		original_id = self.assert_surrogate(doc)
		payload = doc.as_dict()
		payload[FIELD] = "rid_" + "c" * 32
		with self.assertRaises(frappe.ValidationError):
			save(payload)
		self.assertEqual(frappe.db.get_value("Contact", doc.name, FIELD), original_id)

	def test_identity_cannot_be_chosen_through_api_insert(self):
		from frappe.client import insert

		chosen = "rid_" + "d" * 32
		created = insert(
			{
				"doctype": "Contact",
				"first_name": "Synthetic " + secrets.token_hex(8),
				"last_name": "Example",
				FIELD: chosen,
			}
		)
		self.assertNotEqual(self.assert_surrogate(frappe.get_doc("Contact", created["name"])), chosen)

	def test_save_without_the_value_keeps_identity(self):
		# A client that sends a document without the field does not clear the value.
		doc = self.new_contact()
		original_id = self.assert_surrogate(doc)
		doc.set(FIELD, None)
		doc.last_name = "Updated example"
		doc.save()
		self.assertEqual(self.assert_surrogate(doc.reload()), original_id)

	# Acceptance 2 and 3: the patch fills in missing values and a second run changes nothing.
	def test_patch_is_registered(self):
		patches = frappe.get_file_items(frappe.get_app_path("platform_core", "patches.txt"))
		self.assertEqual(patches.count("platform_core.patches.backfill_record_identity"), 1)

	def test_patch_backfills_once_without_rotating_existing_identity(self):
		from platform_core.patches.backfill_record_identity import execute

		legacy = {doctype: self.new_record(doctype) for doctype in DOCTYPES}
		for doctype, doc in legacy.items():
			self.assert_surrogate(doc)
			# Model a record that existed before the field was installed.
			frappe.db.set_value(doctype, doc.name, FIELD, None, update_modified=False)
		modified = {
			doctype: frappe.db.get_value(doctype, doc.name, "modified") for doctype, doc in legacy.items()
		}
		before = self.stored_identities()

		execute()

		first_run = self.stored_identities()
		for doctype, doc in legacy.items():
			with self.subTest(doctype=doctype):
				self.assert_surrogate(doc.reload())
				self.assertEqual(frappe.db.get_value(doctype, doc.name, "modified"), modified[doctype])
				self.assertEqual(
					frappe.db.count(doctype, {FIELD: ("is", "not set")}), 0, "Every record has a value."
				)
				# Only the missing values changed.
				changed = {
					name for name in before[doctype] if before[doctype][name] != first_run[doctype][name]
				}
				self.assertEqual(
					changed, {name for name, surrogate_id in before[doctype].items() if not surrogate_id}
				)

		execute()

		self.assertEqual(self.stored_identities(), first_run, "A second run changes no surrogate ID.")

	def test_patch_does_not_overwrite_an_identity_set_by_a_concurrent_run(self):
		from platform_core import record_identity

		doc = self.new_contact()
		frappe.db.set_value("Contact", doc.name, FIELD, None, update_modified=False)
		# A concurrent run reads the same empty record, then the first run gives it an ID.
		stale_names = [doc.name]
		first_id = record_identity.new_id()
		frappe.db.set_value("Contact", doc.name, FIELD, first_id, update_modified=False)

		with mock.patch.object(record_identity.frappe, "get_all", return_value=stale_names):
			record_identity.backfill("Contact")

		self.assertEqual(frappe.db.get_value("Contact", doc.name, FIELD), first_id)

	def test_save_gives_an_old_record_its_missing_identity(self):
		doc = self.new_contact()
		self.assert_surrogate(doc)
		frappe.db.set_value("Contact", doc.name, FIELD, None, update_modified=False)
		doc.reload()
		doc.set(FIELD, "synthetic@example.test")
		doc.save()
		self.assert_surrogate(doc.reload())

	def test_save_keeps_an_identity_that_a_concurrent_patch_gave_after_the_read(self):
		from platform_core import record_identity

		doc = self.new_contact()
		frappe.db.set_value("Contact", doc.name, FIELD, None, update_modified=False)
		doc.reload()
		patch_id = record_identity.new_id()
		real_get_value = frappe.db.get_value
		calls = []

		def read_then_patch(doctype, filters=None, fieldname="name", *args, **kwargs):
			# The save reads an empty value. Then the patch gives the record an ID in another
			# connection, before the save writes the record.
			if doctype == "Contact" and fieldname == FIELD and not calls:
				calls.append(doctype)
				stored = real_get_value(doctype, filters, fieldname, *args, **kwargs)
				frappe.db.set_value("Contact", doc.name, FIELD, patch_id, update_modified=False)
				return stored
			return real_get_value(doctype, filters, fieldname, *args, **kwargs)

		with mock.patch.object(record_identity.frappe.db, "get_value", side_effect=read_then_patch):
			doc.save()

		self.assertEqual(calls, ["Contact"])
		self.assertEqual(frappe.db.get_value("Contact", doc.name, FIELD), patch_id)
		self.assertEqual(doc.get(FIELD), patch_id)

	# Acceptance 10: a site without one of the document types does not fail.
	def test_absent_document_type_is_skipped(self):
		from platform_core import record_identity
		from platform_core.patches.backfill_record_identity import execute

		self.assertFalse(frappe.db.exists("DocType", ABSENT_DOCTYPE))
		before = self.stored_identities()
		with mock.patch.object(record_identity, "DOCTYPES", ("User", "Contact", ABSENT_DOCTYPE)):
			record_identity.ensure()
			execute()
		self.assertFalse(frappe.db.exists("Custom Field", {"dt": ABSENT_DOCTYPE}))
		self.assertEqual(self.stored_identities(), before)

	def test_hooks_skip_a_document_type_without_the_field(self):
		from platform_core import record_identity

		# ToDo has no surrogate field. It stands in for a document type whose field is not installed yet.
		doc = frappe.new_doc("ToDo")
		doc.description = "Synthetic task"
		record_identity.assign(doc)
		record_identity.protect(doc)
		self.assertIsNone(doc.get(FIELD))

	def test_hooks_are_registered_for_each_document_type(self):
		events = frappe.get_doc_hooks()
		for doctype in DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assertEqual(
					events[doctype]["before_insert"].count("platform_core.record_identity.assign"), 1
				)
				self.assertEqual(
					events[doctype]["before_validate"].count("platform_core.record_identity.protect"), 1
				)
		for hook in ("after_install", "after_migrate"):
			with self.subTest(hook=hook):
				self.assertEqual(frappe.get_hooks(hook).count("platform_core.record_identity.ensure"), 1)
