# SPDX-License-Identifier: MIT
"""CC-35: a private file is opened only for a member who may read its record.

The tests call Frappe's own download entry, `download_private_file`, and the permission hook that
Frappe asks before it shows a file or its preview. The site, the database and the record are
represented in the test: one record, one private file attached to it and two members.

Frappe lets the owner of a file, and anyone the file is shared with, read it without asking the
record (`frappe/core/doctype/file/file.py`, `has_permission`). In the test the member without
record access is the owner of the file and the file is shared with that member too. So the test
fails if any download skips the record check.
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe.core.doctype.file.file import File
from frappe.utils import response as frappe_response
from werkzeug.exceptions import Forbidden
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from platform_core.access import hooks as access_hooks
from platform_core.access.reports import GuardedFile
from platform_core.upload_guard import UploadContentGuard

READER = "okur@ornek.test"
OUTSIDER = "yetkisiz@ornek.test"
RECORD = ("ToDo", "TODO-0001")
FILE_URL = "/private/files/sozlesme.txt"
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
CONTENT = b"Sozlesme metni: yalniz kaydi okuyan uye gorur.\n"


class SiteFile(GuardedFile, UploadContentGuard, File):
	"""The File class as the site builds it from `extend_doctype_class`, without a database meta."""

	_table_fieldnames = ()
	_non_computed_table_fieldnames = ()

	def get_valid_columns(self):
		return list(COLUMNS)


class PrivateFileDownload(unittest.TestCase):
	def setUp(self):
		self.site = tempfile.TemporaryDirectory()
		os.makedirs(os.path.join(self.site.name, "private", "files"))
		with open(os.path.join(self.site.name, "private", "files", "sozlesme.txt"), "wb") as handle:
			handle.write(CONTENT)
		self.file_row = {
			"doctype": "File",
			"name": "FILE-0001",
			"file_name": "sozlesme.txt",
			"file_url": FILE_URL,
			"is_private": 1,
			"is_folder": 0,
			"owner": OUTSIDER,
			"attached_to_doctype": RECORD[0],
			"attached_to_name": RECORD[1],
		}
		# Who may read the record. The access engine of the site decides this.
		self.record_readers = {READER}
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		self.addCleanup(self.site.cleanup)
		frappe.local.conf = frappe._dict()
		frappe.local.site_path = self.site.name
		frappe.local.form_dict = frappe._dict()
		frappe.local.message_log = []
		frappe.local.request = Request(EnvironBuilder(path=FILE_URL).get_environ())
		self.addCleanup(self._leave_site)
		for target, stand_in in (
			("frappe.get_all", self._get_all),
			("frappe.get_doc", lambda *args, **kwargs: SiteFile(dict(kwargs))),
			("frappe.get_lazy_doc", self._record),
			("frappe.has_permission", self._has_permission),
			("frappe.share.get_shared", self._shared_files),
			("frappe.utils.response.make_access_log", lambda **kwargs: None),
			# The refusal text needs the translation cache of a site.
			("frappe.utils.response._", lambda text, *args, **kwargs: text),
			# No document type has an access rule here. The record permission stands for the engine.
			("platform_core.access.rules.active_rules", dict),
		):
			self.stack.enter_context(patch(target, side_effect=stand_in))

	@staticmethod
	def _leave_site():
		for name in ("conf", "site_path", "form_dict", "message_log", "request", "session"):
			if hasattr(frappe.local, name):
				delattr(frappe.local, name)

	def _get_all(self, doctype, filters=None, **kwargs):
		self.assertEqual(doctype, "File")
		row = self.file_row
		columns = {key: cell for key, cell in row.items() if key != "doctype"}
		return [frappe._dict(columns)] if filters.get("file_url") == row["file_url"] else []

	def _record_readable(self, doctype, name, user):
		if doctype == RECORD[0] and name != RECORD[1]:
			# Frappe raises this when it loads a record that was deleted.
			raise frappe.DoesNotExistError(doctype, name)
		return (doctype, name) == RECORD and user in self.record_readers

	def _record(self, doctype, name):
		test = self

		class Record:
			def has_permission(self, ptype="read", user=None, debug=False):
				return test._record_readable(doctype, name, user or frappe.session.user)

		return Record()

	def _has_permission(self, doctype=None, ptype="read", doc=None, user=None, **kwargs):
		name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		return self._record_readable(doctype, name, user or frappe.session.user)

	def _shared_files(self, doctype, filters=None, rights=None, user=None):
		# The file is shared with the member who may not read the record.
		return [self.file_row["name"]] if user == OUTSIDER else []

	def download(self, user):
		frappe.local.session = frappe._dict(user=user)
		return frappe_response.download_private_file(FILE_URL)

	def test_cc_35_a_reader_downloads_the_right_file(self):
		"""CC-35-A: the member who may read the record gets the content of the right file."""
		response = self.download(READER)
		self.addCleanup(response.close)
		response.direct_passthrough = False

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.get_data(), CONTENT)
		self.assertIn("filename=sozlesme.txt", response.headers["Content-Disposition"])
		self.assertTrue(access_hooks.has_permission(SiteFile(self.file_row), "read", READER))

	def test_cc_35_b_same_link_is_refused_to_member_without_record_access(self):
		"""CC-35-B: the same link shows neither the content nor the preview to the other member."""
		with self.assertRaises(Forbidden):
			self.download(OUTSIDER)

		file = SiteFile(self.file_row)
		# The preview and the file form read the File document through the permission hook.
		for ptype in ("read", "select", "print", "export", None):
			with self.subTest(ptype=ptype):
				self.assertFalse(access_hooks.has_permission(file, ptype, OUTSIDER))

	def test_record_access_is_checked_again_on_every_download(self):
		"""A member who loses read access on the record cannot download the file again."""
		response = self.download(READER)
		response.close()
		self.assertEqual(response.status_code, 200)

		self.record_readers.discard(READER)

		with self.assertRaises(Forbidden):
			self.download(READER)

	def test_public_file_is_left_to_frappe(self):
		"""Public files are out of scope: the record check does not apply to them."""
		frappe.local.session = frappe._dict(user=OUTSIDER)
		public = SiteFile({**self.file_row, "is_private": 0, "file_url": "/files/sozlesme.txt"})

		self.assertTrue(access_hooks.has_permission(public, "read", OUTSIDER))
		self.assertTrue(public.is_downloadable())

	def test_record_that_no_longer_exists_closes_the_file(self):
		self.file_row["attached_to_name"] = "TODO-SILINDI"
		self.record_readers.add(OUTSIDER)

		with self.assertRaises(Forbidden):
			self.download(OUTSIDER)


if __name__ == "__main__":
	unittest.main()
