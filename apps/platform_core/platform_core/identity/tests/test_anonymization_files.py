# SPDX-License-Identifier: MIT
"""Tests of the files and configured data fields that `anonymize_user` clears (O-27)."""

from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_field

from platform_core.identity.tests import anonymization_cases as cases
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.anonymization_cases import DELETED, NAMESAKE


class TestAnonymizeUserFiles(cases.AnonymizationTestCase):
	def test_shared_business_file_stays_and_personal_file_goes(self):
		# Merge review E3: a file bound to the User record is personal. A file on a business record is a
		# business record, even when the person uploaded it privately.
		personal = self._file("profil.txt", "User", DELETED)
		business = self._file("ortak-is.txt", "ToDo", self.todo.name)
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertFalse(frappe.db.exists("File", personal))
		self.assertTrue(frappe.db.exists("File", business))

	def test_personal_file_is_removed_from_disk_and_business_path_survives(self):
		business_doc = frappe.rename_doc("ToDo", self.todo.name, DELETED, force=True)
		self.addCleanup(frappe.delete_doc, "ToDo", business_doc, force=True, ignore_missing=True)
		personal = self._file("personal-audit.txt", "User", DELETED)
		business = self._file("business-audit.txt", "ToDo", business_doc)
		path = Path(frappe.get_doc("File", personal).get_full_path())
		url = frappe.db.get_value("File", business, "file_url")
		self.assertTrue(path.is_file())
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertFalse(path.exists())
		self.assertEqual(frappe.db.get_value("File", business, "file_url"), url)
		self.assertFalse(
			frappe.db.exists("Deleted Document", {"deleted_doctype": "File", "deleted_name": personal})
		)

	def _custom_todo_field(self, name: str, fieldtype: str, **properties):
		field = create_custom_field(
			"ToDo", {"fieldname": name, "label": name, "fieldtype": fieldtype, **properties}
		)
		self.addCleanup(frappe.delete_doc, "Custom Field", field.name, force=True, delete_permanently=True)

	def _with_todo_data_fields(self, **configuration):
		get_hooks = frappe.get_hooks

		def hooks(hook=None, *args, **kwargs):
			configured = get_hooks(hook, *args, **kwargs)
			if hook == "user_data_fields":
				return [*configured, {"doctype": "ToDo", **configuration}]
			return configured

		return patch.object(frappe, "get_hooks", side_effect=hooks)

	def test_clear_fields_clears_an_optional_unique_data_field(self):
		field = "custom_test_privacy_unique"
		self._custom_todo_field(field, "Data", unique=1)
		frappe.db.set_value("ToDo", self.todo.name, field, "TEST-ONLY-UNIQUE-DATA")
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=[field], clear_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		self.assertTrue(frappe.db.exists("ToDo", self.todo.name))
		self.assertIsNone(frappe.db.get_value("ToDo", self.todo.name, field))

	def test_clear_fields_rejects_a_required_field_without_changing_the_row(self):
		field = "description"
		original = frappe.db.get_value("ToDo", self.todo.name, field)
		self.addCleanup(frappe.db.delete, "ToDo", {"name": self.todo.name})

		with self._with_todo_data_fields(redact_fields=[field], clear_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 417, response.data[:300])
		self.assertEqual(response.json["exc_type"], "ValidationError")
		self.assertIn(b"clear_fields", response.data)
		self.assertIn(b"ToDo.description", response.data)
		h.refresh()
		self.assertEqual(frappe.db.get_value("ToDo", self.todo.name, field), original)

	def test_redacted_attach_fields_delete_files_and_keep_unrelated_attachments(self):
		fields = {"custom_test_privacy_file": "Attach", "custom_test_privacy_image": "Attach Image"}
		personal = []
		for field, fieldtype in fields.items():
			self._custom_todo_field(field, fieldtype)
			file = self._file(f"{field}.txt", "ToDo", self.todo.name, field=field)
			doc = frappe.get_doc("File", file)
			path = Path(doc.get_full_path())
			self.assertTrue(path.is_file())
			frappe.db.set_value("ToDo", self.todo.name, field, doc.file_url)
			personal.append((file, path))
		unrelated = self._file("test-only-business-attachment.txt", "ToDo", self.todo.name)
		unrelated_path = Path(frappe.get_doc("File", unrelated).get_full_path())
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=list(fields)):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		for field in fields:
			self.assertFalse(frappe.db.get_value("ToDo", self.todo.name, field))
		for file, path in personal:
			self.assertFalse(frappe.db.exists("File", file))
			self.assertFalse(path.exists())
			self.assertFalse(
				frappe.db.exists("Deleted Document", {"deleted_doctype": "File", "deleted_name": file})
			)
			self.assertFalse(
				frappe.db.exists(
					"Comment",
					{
						"reference_doctype": "ToDo",
						"reference_name": self.todo.name,
						"comment_type": ("in", ["Attachment", "Attachment Removed"]),
						"content": ("like", f"%{path.name}%"),
					},
				)
			)
		self.assertTrue(frappe.db.exists("File", unrelated))
		self.assertTrue(unrelated_path.is_file())

	def test_redacted_attach_field_deletes_matching_unbound_attachment(self):
		field = "custom_test_privacy_unbound"
		self._custom_todo_field(field, "Attach")
		file = self._file("test-only-unbound.txt", "ToDo", self.todo.name)
		doc = frappe.get_doc("File", file)
		path = Path(doc.get_full_path())
		self.assertTrue(path.is_file())
		frappe.db.set_value("ToDo", self.todo.name, field, doc.file_url)
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		self.assertFalse(frappe.db.get_value("ToDo", self.todo.name, field))
		self.assertFalse(frappe.db.exists("File", file))
		self.assertFalse(path.exists())

	def test_redacted_attach_field_keeps_unbound_attachment_used_by_another_field(self):
		field = "custom_test_privacy_unbound"
		business_field = "custom_test_business_attachment"
		self._custom_todo_field(field, "Attach")
		self._custom_todo_field(business_field, "Attach")
		file = self._file("test-only-unbound-shared.txt", "ToDo", self.todo.name)
		doc = frappe.get_doc("File", file)
		path = Path(doc.get_full_path())
		frappe.db.set_value("ToDo", self.todo.name, {field: doc.file_url, business_field: doc.file_url})
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		self.assertFalse(frappe.db.get_value("ToDo", self.todo.name, field))
		self.assertEqual(frappe.db.get_value("ToDo", self.todo.name, business_field), doc.file_url)
		self.assertTrue(frappe.db.exists("File", file))
		self.assertTrue(path.is_file())

	def test_redacted_attach_field_keeps_file_and_thumbnail_shared_by_another_record(self):
		field = "custom_test_privacy_shared_file"
		self._custom_todo_field(field, "Attach")
		personal = self._file("test-only-shared-attachment.txt", "ToDo", self.todo.name, field=field)
		file = frappe.get_doc("File", personal)
		path = Path(file.get_full_path())
		another_todo = frappe.get_doc(
			{"doctype": "ToDo", "description": "TEST-ONLY-SHARED-FILE-RECORD", "allocated_to": NAMESAKE}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "ToDo", {"name": another_todo.name})
		shared = file.create_attachment_copy("ToDo", another_todo.name, ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "File", shared.name, force=True, ignore_missing=True)
		self.assertEqual(shared.file_url, file.file_url)
		self.assertTrue(path.is_file())
		thumbnail_content = b"TEST-ONLY-SHARED-THUMBNAIL"
		thumbnail = path.with_name(f"thumbnail-{path.name}")
		thumbnail.write_bytes(thumbnail_content)
		self.addCleanup(thumbnail.unlink, missing_ok=True)
		thumbnail_url = f"/private/files/{thumbnail.name}"
		for name in (personal, shared.name):
			frappe.db.set_value("File", name, "thumbnail_url", thumbnail_url)
		frappe.db.set_value("ToDo", self.todo.name, field, file.file_url)
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		self.assertFalse(frappe.db.exists("File", personal))
		self.assertTrue(frappe.db.exists("File", shared.name))
		self.assertTrue(path.is_file())
		self.assertEqual(frappe.db.get_value("File", shared.name, "thumbnail_url"), thumbnail_url)
		self.assertTrue(thumbnail.is_file(), "The surviving attachment still references the thumbnail")
		self.assertEqual(thumbnail.read_bytes(), thumbnail_content)

	def test_redacted_attach_field_keeps_thumbnail_used_by_a_different_file(self):
		field = "custom_test_privacy_thumbnail"
		self._custom_todo_field(field, "Attach Image")
		personal = self._file("test-only-personal-thumbnail.txt", "ToDo", self.todo.name, field=field)
		other = self._file("test-only-other-thumbnail.txt", "ToDo", self.todo.name)
		doc = frappe.get_doc("File", personal)
		path = Path(doc.get_full_path())
		thumbnail = path.with_name(f"thumbnail-{path.name}")
		thumbnail.write_bytes(b"TEST-ONLY-SHARED-THUMBNAIL")
		self.addCleanup(thumbnail.unlink, missing_ok=True)
		thumbnail_url = f"/private/files/{thumbnail.name}"
		self.assertNotEqual(doc.file_url, frappe.db.get_value("File", other, "file_url"))
		for name in (personal, other):
			frappe.db.set_value("File", name, "thumbnail_url", thumbnail_url)
		frappe.db.set_value("ToDo", self.todo.name, field, doc.file_url)
		frappe.db.commit()

		with self._with_todo_data_fields(redact_fields=[field]):
			response = self.call()

		self.assertEqual(response.status_code, 200, response.data[:300])
		h.refresh()
		self.assertFalse(path.exists())
		self.assertFalse(frappe.db.exists("File", personal))
		self.assertEqual(frappe.db.get_value("File", other, "thumbnail_url"), thumbnail_url)
		self.assertTrue(thumbnail.is_file(), "The other attachment uses this thumbnail")
