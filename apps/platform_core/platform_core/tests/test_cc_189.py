# SPDX-License-Identifier: MIT
"""CC-189: a temporary download address works for one minute only.

The tests call the two endpoints a member calls: `create_file_download_link` makes the address and
`download_file` reads the file through it. The site, the record and the clock are represented in
the test. Each example has its own site folder, its own record and its own file, so the two
examples cannot share an address or a file.

The download right is bound to the file, to the record the file is attached to and to the member.
The time limit is checked on every read: at the limit the address is closed for good.
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.core.doctype.file.file import File
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from platform_core.access import files
from platform_core.access.reports import GuardedFile
from platform_core.api import access as access_api
from platform_core.upload_guard import UploadContentGuard

READER = "okur@ornek.test"
OUTSIDER = "yetkisiz@ornek.test"
NOW = 1_800_000_000
COLUMNS = (
	"name",
	"owner",
	"file_name",
	"file_url",
	"is_private",
	"is_folder",
	"attached_to_doctype",
	"attached_to_name",
)


class SiteFile(GuardedFile, UploadContentGuard, File):
	"""The File class as the site builds it from `extend_doctype_class`, without a database meta."""

	_table_fieldnames = ()
	_non_computed_table_fieldnames = ()

	def get_valid_columns(self):
		return list(COLUMNS)


class TemporaryDownloadSite:
	"""One isolated site per example: its own folder, key, record, file and clock."""

	RECORD: tuple[str, str]
	FILE_NAME: str
	FILE_ID: str
	CONTENT: bytes
	KEY: str

	def setUp(self):
		self.site = tempfile.TemporaryDirectory()
		self.addCleanup(self.site.cleanup)
		os.makedirs(os.path.join(self.site.name, "private", "files"))
		with open(os.path.join(self.site.name, "private", "files", self.FILE_NAME), "wb") as handle:
			handle.write(self.CONTENT)
		self.file_row = {
			"doctype": "File",
			"name": self.FILE_ID,
			"file_name": self.FILE_NAME,
			"file_url": f"/private/files/{self.FILE_NAME}",
			"is_private": 1,
			"is_folder": 0,
			"owner": READER,
			"attached_to_doctype": self.RECORD[0],
			"attached_to_name": self.RECORD[1],
		}
		self.record_readers = {READER}
		self.clock = NOW
		self.access_logs = []
		frappe.local.conf = frappe._dict(encryption_key=self.KEY)
		frappe.local.site_path = self.site.name
		frappe.local.form_dict = frappe._dict()
		frappe.local.message_log = []
		frappe.local.response_headers = {}
		frappe.local.flags = frappe._dict()
		frappe.local.request = Request(EnvironBuilder(path="/api/method/download_file").get_environ())
		self.addCleanup(self._leave_site)
		stack = ExitStack()
		self.addCleanup(stack.close)
		for target, stand_in in (
			("frappe.get_doc", self._get_doc),
			("frappe.get_lazy_doc", self._record),
			("frappe.has_permission", self._has_permission),
			("frappe.share.get_shared", lambda *args, **kwargs: []),
			("platform_core.access.files.make_access_log", self._access_log),
			("platform_core.access.files._now", lambda: self.clock),
			("platform_core.access.files._", lambda text, *args, **kwargs: text),
			# No document type has an access rule here. The record permission stands for the engine.
			("platform_core.access.rules.active_rules", dict),
		):
			stack.enter_context(patch(target, side_effect=stand_in))

	@staticmethod
	def _leave_site():
		for name in (
			"conf",
			"site_path",
			"form_dict",
			"message_log",
			"response_headers",
			"flags",
			"request",
			"session",
		):
			if hasattr(frappe.local, name):
				delattr(frappe.local, name)

	def _get_doc(self, doctype, name=None, **kwargs):
		if doctype == "File" and name == self.file_row["name"]:
			return SiteFile(dict(self.file_row))
		raise frappe.DoesNotExistError(doctype, name)

	def _record_readable(self, doctype, name, user):
		return (doctype, name) == self.RECORD and user in self.record_readers

	def _record(self, doctype, name):
		test = self

		class Record:
			def has_permission(self, ptype="read", user=None, debug=False):
				return test._record_readable(doctype, name, user or frappe.session.user)

		return Record()

	def _has_permission(self, doctype=None, ptype="read", doc=None, user=None, **kwargs):
		name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		return self._record_readable(doctype, name, user or frappe.session.user)

	def _access_log(self, **kwargs):
		self.access_logs.append(kwargs)

	def sign_in(self, user):
		frappe.local.session = frappe._dict(user=user)

	def create_link(self, user=READER):
		self.sign_in(user)
		return access_api.create_file_download_link(self.FILE_ID)

	def token_of(self, link):
		return parse_qs(urlsplit(link["path"]).query)["token"][0]

	def download(self, token, user=READER):
		self.sign_in(user)
		response = access_api.download_file(token)
		self.addCleanup(response.close)
		response.direct_passthrough = False
		return response

	def assert_refused(self, token, user=READER):
		self.sign_in(user)
		with self.assertRaises(frappe.PermissionError):
			access_api.download_file(token)


class OneMinuteAddress(TemporaryDownloadSite, unittest.TestCase):
	"""CC-189-A: an address valid for one minute."""

	RECORD = ("ToDo", "TODO-189-A")
	FILE_NAME = "bir-dakika.txt"
	FILE_ID = "FILE-189-A"
	CONTENT = b"Bir dakika gecerli adresin dosyasi.\n"
	KEY = "cc-189-a-deneme-anahtari"

	def test_cc_189_a_member_reads_the_file_within_one_minute(self):
		"""CC-189-A: the member who may read the record reads the file through the address."""
		link = self.create_link()

		self.assertEqual(link["expires_in"], 60)
		self.assertEqual(link["expires_at"], NOW + 60)
		self.assertTrue(link["path"].startswith("/api/method/platform_core.api.access.download_file?token="))

		self.clock = NOW + 59
		response = self.download(self.token_of(link))

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.get_data(), self.CONTENT)
		self.assertEqual(response.headers["Cache-Control"], "private, no-store")
		self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
		self.assertEqual(
			self.access_logs, [{"doctype": "File", "document": self.FILE_ID, "file_type": "txt"}]
		)

	def test_address_belongs_to_the_member_who_made_it(self):
		"""Another member cannot use the address, even if the file is shared with that member."""
		token = self.token_of(self.create_link())
		self.record_readers.add(OUTSIDER)

		self.assert_refused(token, user=OUTSIDER)
		self.assert_refused(token, user="Guest")

	def test_record_is_asked_again_on_every_read(self):
		"""A member who loses read access on the record cannot use a valid address."""
		token = self.token_of(self.create_link())
		self.download(token)

		self.record_readers.discard(READER)

		self.assert_refused(token)

	def test_address_is_bound_to_the_record_of_the_file(self):
		"""The address closes when the file is moved to another record."""
		token = self.token_of(self.create_link())

		self.file_row["attached_to_name"] = "TODO-189-BASKA"

		self.assert_refused(token)

	def test_changed_or_foreign_address_is_refused(self):
		token = self.token_of(self.create_link())
		body, signature = token.split(".")

		for forged in (f"{body}.{signature[:-2]}AA", f"{body[:-2]}AA.{signature}", "", "x" * 3000):
			with self.subTest(forged=forged[:20]):
				self.assert_refused(forged)

		# The same address does not open the file on a site with another key.
		frappe.local.conf.encryption_key = "baska-sitenin-anahtari"
		self.assert_refused(token)

	def test_only_a_member_who_may_read_the_record_gets_an_address(self):
		self.sign_in(OUTSIDER)
		with self.assertRaises(frappe.PermissionError):
			access_api.create_file_download_link(self.FILE_ID)

		self.sign_in("Guest")
		with self.assertRaises(frappe.PermissionError):
			access_api.create_file_download_link(self.FILE_ID)

	def test_file_without_a_record_gets_no_address(self):
		for change in ({"is_private": 0}, {"attached_to_doctype": None, "attached_to_name": None}):
			with self.subTest(change=change):
				self.file_row.update(change)
				self.sign_in(READER)
				with self.assertRaises(frappe.PermissionError):
					access_api.create_file_download_link(self.FILE_ID)


class AddressAtTheLimit(TemporaryDownloadSite, unittest.TestCase):
	"""CC-189-B: the moment the limit is reached."""

	RECORD = ("ToDo", "TODO-189-B")
	FILE_NAME = "sinir-ani.txt"
	FILE_ID = "FILE-189-B"
	CONTENT = b"Sinirin doldugu an kapanan dosya.\n"
	KEY = "cc-189-b-deneme-anahtari"

	def test_cc_189_b_address_cannot_be_used_again_at_the_limit(self):
		"""CC-189-B: the address that worked a moment ago is closed when the limit is reached."""
		token = self.token_of(self.create_link())

		self.clock = NOW + 59
		self.assertEqual(self.download(token).status_code, 200)

		for moment in (NOW + 60, NOW + 61, NOW + 3600):
			with self.subTest(moment=moment):
				self.clock = moment
				self.assert_refused(token)
		self.assertEqual(len(self.access_logs), 1)

	def test_an_expired_address_cannot_be_renewed_by_changing_its_time(self):
		"""The time limit is signed. A later time written into the address breaks the signature."""
		token = self.token_of(self.create_link())
		self.clock = NOW + 60
		body, signature = token.split(".")
		payload = files._decode(body)
		payload["exp"] = NOW + 600

		self.assert_refused(f"{files._encode(payload)}.{signature}")


if __name__ == "__main__":
	unittest.main()
