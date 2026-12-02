"""G-48: upload security on a real site.

The test runs on a separate test site through `bin/test`.
"""

import io
from unittest.mock import patch

import frappe
from frappe.core.doctype.file.file import FileTypeNotAllowed
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.tests.utils import set_request
from frappe.utils import get_test_client

from platform_core.config import turkey_setup

EXPECTED = {
	"max_file_size": 25,
	"strip_exif_metadata_from_uploaded_images": 1,
	"allow_guests_to_upload_files": 0,
	"only_allow_system_managers_to_upload_public_files": 1,
}


class TestUploadSecurity(IntegrationTestCase):
	def tearDown(self):
		# Clean up even when a test fails half way, so no other test sees this state.
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.local.request = None
		for key in ("doctype", "docname", "file_name", "content"):
			frappe.form_dict.pop(key, None)

	def test_settings_are_applied(self):
		frappe.db.set_single_value(
			"System Settings",
			{
				"max_file_size": 100,
				"strip_exif_metadata_from_uploaded_images": 0,
				"allow_guests_to_upload_files": 1,
				"only_allow_system_managers_to_upload_public_files": 0,
			},
		)
		turkey_setup.apply()
		for field, expected_setting in EXPECTED.items():
			with self.subTest(field=field):
				self.assertEqual(frappe.db.get_single_value("System Settings", field), expected_setting)

	def test_guest_cannot_upload_a_file(self):
		# The guest check runs on the network route, so the test sends a real HTTP POST (rule D-6).
		frappe.db.set_single_value("System Settings", "allow_guests_to_upload_files", 1)
		turkey_setup.apply()
		# The test client answers in another thread with its own connection. It reads committed rows.
		frappe.db.commit()
		file_name = f"g48-{frappe.generate_hash()}.txt"
		upload = {"file": (io.BytesIO(b"x"), file_name), "is_private": "1"}
		response = make_request(
			target=get_test_client().post,
			args=("/api/method/upload_file",),
			kwargs={"data": upload, "content_type": "multipart/form-data"},
		)
		self.assertEqual(response.status_code, 403, response.get_data(as_text=True)[:200])
		self.assertFalse(frappe.db.exists("File", {"file_name": file_name}))

	def test_extension_outside_the_whitelist_is_rejected(self):
		with patch.object(turkey_setup, "ALLOWED_FILE_EXTENSIONS", ("pdf", "csv")):
			turkey_setup.apply()
		set_request(method="POST", path="/")
		name = frappe.generate_hash()
		bad = frappe.new_doc("File", file_name=f"{name}.exe", content=name)
		self.assertRaises(FileTypeNotAllowed, bad.insert)
		good = frappe.new_doc("File", file_name=f"{name}.csv", content=name)
		good.insert()

	def test_decided_whitelist_allows_csv_and_rejects_svg_and_html(self):
		frappe.db.set_single_value("System Settings", "allowed_file_extensions", "")
		turkey_setup.apply()
		set_request(method="POST", path="/")
		name = frappe.generate_hash()
		for ext in ("svg", "html"):
			with self.subTest(ext=ext):
				bad = frappe.new_doc("File", file_name=f"{name}.{ext}", content=name)
				self.assertRaises(FileTypeNotAllowed, bad.insert)
		frappe.new_doc("File", file_name=f"{name}.csv", content=name).insert()
