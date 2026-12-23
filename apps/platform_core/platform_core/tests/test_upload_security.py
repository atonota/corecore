"""G-48: upload security on a real site.

The test runs on a separate test site through `bin/test`.
"""

import io
import struct
from unittest.mock import patch

import frappe
from frappe.core.api.file import get_max_file_size
from frappe.core.doctype.file.exceptions import FileTypeNotAllowed, MaxFileSizeReachedError
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client, set_request
from pypdf import PdfWriter

from platform_core.config import turkey_setup

EXPECTED = {
	"max_file_size": 25,
	"strip_exif_metadata_from_uploaded_images": 1,
	"allow_guests_to_upload_files": 0,
	"only_allow_system_managers_to_upload_public_files": 1,
}
# G-48: the size limit in MB from src/data/requirements.json.
MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024


def blank_pdf() -> bytes:
	"""A valid PDF. Frappe parses every PDF upload for JavaScript before it saves the file."""
	writer = PdfWriter()
	writer.add_blank_page(width=72, height=72)
	stream = io.BytesIO()
	writer.write(stream)
	return stream.getvalue()


def windows_program() -> bytes:
	"""The header that Windows reads as a program: MZ, then a pointer to "PE\\0\\0"."""
	header = bytearray(b"MZ" + bytes(0x3E))
	header[0x3C:0x40] = struct.pack("<I", 0x40)
	return bytes(header) + b"PE\0\0" + bytes(16)


class TestUploadSecurity(IntegrationTestCase):
	def setUp(self):
		self.created_users = []

	def tearDown(self):
		# Clean up even when a test fails half way, so no other test sees this state.
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.local.request = None
		for key in ("doctype", "docname", "file_name", "content"):
			frappe.form_dict.pop(key, None)
		# Users and files of the HTTP tests are committed, because the test client reads committed rows.
		for user in self.created_users:
			for name in frappe.get_all("File", filters={"owner": user}, pluck="name"):
				frappe.delete_doc("File", name, ignore_permissions=True, force=True)
			frappe.delete_doc("User", user, ignore_permissions=True, force=True)
		frappe.db.commit()

	def token_user(self, *roles):
		"""A committed user that signs requests with an API key. Returns the request headers."""
		email = f"g48-{frappe.generate_hash(length=8)}@example.com"
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "G48", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
		user.add_roles(*roles)
		api_key = frappe.generate_hash(length=15)
		api_secret = frappe.generate_hash(length=15)
		user.api_key = api_key
		user.api_secret = api_secret
		user.save(ignore_permissions=True)
		self.created_users.append(email)
		return {"Authorization": f"token {api_key}:{api_secret}"}

	def upload(self, headers, file_name, content, is_private="1"):
		"""Send a real upload over HTTP (rule D-6)."""
		frappe.db.commit()
		form = {"file": (io.BytesIO(content), file_name), "is_private": is_private}
		return make_request(
			target=get_test_client().post,
			args=("/api/method/upload_file",),
			kwargs={
				"base_url": f"http://{frappe.local.site}",
				"data": form,
				"content_type": "multipart/form-data",
				"headers": headers,
			},
		)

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
			kwargs={
				"base_url": f"http://{frappe.local.site}",
				"data": upload,
				"content_type": "multipart/form-data",
			},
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

	def test_file_over_the_size_limit_is_rejected(self):
		frappe.db.set_single_value("System Settings", "max_file_size", 100)
		turkey_setup.apply()
		self.assertEqual(get_max_file_size(), MAX_FILE_SIZE_BYTES)
		set_request(method="POST", path="/")
		name = frappe.generate_hash()
		too_big = frappe.new_doc(
			"File", file_name=f"{name}-big.txt", content=b"x" * (MAX_FILE_SIZE_BYTES + 1)
		)
		self.assertRaises(MaxFileSizeReachedError, too_big.insert)
		at_limit = frappe.new_doc("File", file_name=f"{name}-limit.txt", content=b"y" * MAX_FILE_SIZE_BYTES)
		at_limit.insert()
		self.assertEqual(at_limit.file_size, MAX_FILE_SIZE_BYTES)

	def test_only_a_system_manager_uploads_a_public_file(self):
		turkey_setup.apply()
		# A Website User may not call upload_file at all (platform_core/shell/native_metadata.py).
		member = self.token_user("Desk User")
		public_name = f"g48-{frappe.generate_hash()}.txt"
		public = self.upload(member, public_name, b"public", is_private="0")
		# Frappe raises PermissionError in enforce_public_file_restrictions (file.py), so HTTP 403.
		self.assertEqual(public.status_code, 403, public.get_data(as_text=True)[:200])
		self.assertFalse(frappe.db.exists("File", {"file_name": ("like", public_name[:-4] + "%")}))
		private = self.upload(member, f"g48-{frappe.generate_hash()}.txt", b"private")
		self.assertEqual(private.status_code, 200, private.get_data(as_text=True)[:200])
		admin_headers = self.token_user("System Manager")
		allowed = self.upload(admin_headers, f"g48-{frappe.generate_hash()}.txt", b"manager", is_private="0")
		self.assertEqual(allowed.status_code, 200, allowed.get_data(as_text=True)[:200])

	def test_program_named_as_a_document_is_rejected(self):
		# AJA-38: Frappe checks only the extension. The content guard reads the first bytes.
		turkey_setup.apply()
		admin_headers = self.token_user("System Manager")
		for file_name in (f"g48-{frappe.generate_hash()}.pdf", f"g48-{frappe.generate_hash()}.txt"):
			with self.subTest(file_name=file_name):
				response = self.upload(admin_headers, file_name, windows_program())
				self.assertEqual(response.status_code, 417, response.get_data(as_text=True)[:200])
				self.assertIn("FileTypeNotAllowed", response.get_data(as_text=True))
				self.assertFalse(frappe.db.exists("File", {"file_name": ("like", file_name[:-4] + "%")}))
		file_name = f"g48-{frappe.generate_hash()}.pdf"
		response = self.upload(admin_headers, file_name, blank_pdf())
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:200])

	def test_page_named_as_an_image_is_rejected(self):
		turkey_setup.apply()
		set_request(method="POST", path="/")
		name = frappe.generate_hash()
		fake = frappe.new_doc("File", file_name=f"{name}.png", content=b"<html><script>alert(1)</script>")
		self.assertRaises(FileTypeNotAllowed, fake.insert)
		real = frappe.new_doc("File", file_name=f"{name}.png", content=b"\x89PNG\r\n\x1a\n" + bytes(16))
		real.insert()
