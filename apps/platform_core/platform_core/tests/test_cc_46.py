# SPDX-License-Identifier: MIT
"""CC-46: a data package is opened only for the admin who asked for it.

A data package is the private file of a `Personal Data Download Request`. Frappe builds the file,
attaches it to the request and mails a signed link to `frappe.utils.file_manager.download_file`.
The tests call Frappe's two download entries: that link (`frappe.handler.download_file`) and the
direct address (`frappe.utils.response.download_private_file`).

The site, the database and the users are represented in the test. The site belongs to company A.
Company A has two admins: the requester and a second admin. Company B has one admin. Both other
admins hold the "System Manager" role, which reads every request record in Frappe, and the file is
shared with them. So the test fails if any download asks only the role or the share.
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import frappe
from frappe import handler as frappe_handler
from frappe.core.doctype.file.file import File
from frappe.utils import response as frappe_response
from werkzeug.exceptions import Forbidden
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from platform_core.access import data_package
from platform_core.access import hooks as access_hooks
from platform_core.access.reports import GuardedFile
from platform_core.upload_guard import UploadContentGuard

REQUEST_DOCTYPE = "Personal Data Download Request"
REQUEST = "PDDR-A-0001"
ORGANIZATION_A = "kurum-a"
ORGANIZATION_B = "kurum-b"
REQUESTER = "yonetici-1@kurum-a.test"
SECOND_ADMIN = "yonetici-2@kurum-a.test"
OTHER_COMPANY_ADMIN = "yonetici@kurum-b.test"
FILE_NAME = "Personal-Data-Yonetici-PDDR-A-0001.json"
FILE_URL = f"/private/files/{FILE_NAME}"
CONTENT = b'{"ToDo": [{"description": "deneme"}]}\n'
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


class SiteDatabase:
	"""The rows the check reads: the request record and the membership records."""

	def __init__(self, test):
		self.test = test

	def get_value(self, doctype, name, fields=None, as_dict=False, **kwargs):
		self.test.assertEqual(doctype, REQUEST_DOCTYPE)
		row = self.test.requests.get(name)
		return frappe._dict(row) if row else None

	def exists(self, doctype, filters=None, **kwargs):
		self.test.assertEqual(doctype, "PLT Organization Membership")
		key = (filters.get("user"), filters.get("organization"), filters.get("status"))
		return "MEMBERSHIP" if key in self.test.memberships else None


class DataPackageDownload(unittest.TestCase):
	def setUp(self):
		self.site = tempfile.TemporaryDirectory()
		self.addCleanup(self.site.cleanup)
		os.makedirs(os.path.join(self.site.name, "private", "files"))
		with open(os.path.join(self.site.name, "private", "files", FILE_NAME), "wb") as handle:
			handle.write(CONTENT)
		# Frappe writes the requester as the owner of the file and of the request.
		self.file_row = {
			"doctype": "File",
			"name": "FILE-PDDR-0001",
			"file_name": FILE_NAME,
			"file_url": FILE_URL,
			"is_private": 1,
			"is_folder": 0,
			"owner": REQUESTER,
			"attached_to_doctype": REQUEST_DOCTYPE,
			"attached_to_name": REQUEST,
		}
		self.requests = {REQUEST: {"name": REQUEST, "user": REQUESTER, "owner": REQUESTER}}
		self.roles = {
			REQUESTER: ["All", "Tenant Admin", "System Manager"],
			SECOND_ADMIN: ["All", "Tenant Admin", "System Manager"],
			OTHER_COMPANY_ADMIN: ["All", "Tenant Admin", "System Manager"],
		}
		self.memberships = {
			(REQUESTER, ORGANIZATION_A, "active"),
			(SECOND_ADMIN, ORGANIZATION_A, "active"),
			(OTHER_COMPANY_ADMIN, ORGANIZATION_B, "active"),
		}
		self.stack = ExitStack()
		self.addCleanup(self.stack.close)
		frappe.local.conf = frappe._dict(keycloak_organization_id=ORGANIZATION_A)
		frappe.local.site_path = self.site.name
		frappe.local.form_dict = frappe._dict()
		frappe.local.message_log = []
		frappe.local.response = frappe._dict()
		frappe.local.db = SiteDatabase(self)
		frappe.local.request = Request(EnvironBuilder(path=FILE_URL).get_environ())
		self.addCleanup(self._leave_site)
		for target, stand_in in (
			("frappe.get_all", self._get_all),
			("frappe.get_doc", lambda *args, **kwargs: SiteFile(dict(kwargs))),
			("frappe.get_lazy_doc", self._record),
			("frappe.has_permission", self._has_permission),
			("frappe.get_roles", lambda user=None: list(self.roles.get(user or frappe.session.user, []))),
			("frappe.share.get_shared", self._shared_files),
			("frappe.utils.response.make_access_log", lambda **kwargs: None),
			# The refusal text needs the translation cache of a site.
			("frappe.utils.response._", lambda text, *args, **kwargs: text),
			# No document type has an access rule here.
			("platform_core.access.rules.active_rules", dict),
		):
			self.stack.enter_context(patch(target, side_effect=stand_in))

	@staticmethod
	def _leave_site():
		for name in ("conf", "site_path", "form_dict", "message_log", "response", "db", "request", "session"):
			if hasattr(frappe.local, name):
				delattr(frappe.local, name)

	def _get_all(self, doctype, filters=None, **kwargs):
		self.assertEqual(doctype, "File")
		row = self.file_row
		columns = {key: cell for key, cell in row.items() if key != "doctype"}
		return [frappe._dict(columns)] if filters.get("file_url") == row["file_url"] else []

	def _request_readable(self, doctype, name, user):
		"""Frappe's rule for the request: its owner reads it, a "System Manager" reads every request."""
		row = self.requests.get(name) if doctype == REQUEST_DOCTYPE else None
		if not row:
			raise frappe.DoesNotExistError(doctype, name)
		return row["owner"] == user or "System Manager" in self.roles.get(user, [])

	def _record(self, doctype, name):
		test = self

		class Record:
			def has_permission(self, ptype="read", user=None, debug=False):
				return test._request_readable(doctype, name, user or frappe.session.user)

		return Record()

	def _has_permission(self, doctype=None, ptype="read", doc=None, user=None, **kwargs):
		name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		return self._request_readable(doctype, name, user or frappe.session.user)

	def _shared_files(self, doctype, filters=None, rights=None, user=None):
		# The package is shared with both other admins.
		return [self.file_row["name"]] if user in {SECOND_ADMIN, OTHER_COMPANY_ADMIN} else []

	def sign_in(self, user):
		frappe.local.session = frappe._dict(user=user)

	def open_mailed_link(self, user):
		"""The link in the mail: `/api/method/frappe.utils.file_manager.download_file`."""
		self.sign_in(user)
		frappe.local.response = frappe._dict()
		frappe_handler.download_file(FILE_URL)
		return frappe.local.response

	def open_direct_address(self, user):
		self.sign_in(user)
		return frappe_response.download_private_file(FILE_URL)

	def test_cc_46_a_requester_downloads_the_package(self):
		"""CC-46-A: the admin who asked for the package gets the content of the right file."""
		mailed = self.open_mailed_link(REQUESTER)
		# `get_content` decodes a text file.
		self.assertEqual(mailed.filecontent, CONTENT.decode())
		self.assertEqual(mailed.filename, FILE_NAME)
		self.assertEqual(mailed.type, "download")

		response = self.open_direct_address(REQUESTER)
		self.addCleanup(response.close)
		response.direct_passthrough = False
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.get_data(), CONTENT)
		self.assertTrue(access_hooks.has_permission(SiteFile(self.file_row), "read", REQUESTER))

	def test_cc_46_b_other_admins_are_refused_without_content(self):
		"""CC-46-B: the second admin of company A and the admin of company B get no content."""
		for user in (SECOND_ADMIN, OTHER_COMPANY_ADMIN):
			with self.subTest(user=user):
				with self.assertRaises(frappe.PermissionError):
					self.open_mailed_link(user)
				self.assertNotIn("filecontent", frappe.local.response)

				with self.assertRaises(Forbidden):
					self.open_direct_address(user)

				file = SiteFile(self.file_row)
				# The file form and its preview read the File document through the permission hook.
				for ptype in ("read", "select", "print", "export", None):
					self.assertFalse(access_hooks.has_permission(file, ptype, user))

	def test_requester_who_lost_the_admin_role_is_refused(self):
		self.roles[REQUESTER] = ["All"]

		with self.assertRaises(frappe.PermissionError):
			self.open_mailed_link(REQUESTER)
		self.assertNotIn("filecontent", frappe.local.response)

	def test_requester_who_left_the_company_is_refused(self):
		self.memberships.discard((REQUESTER, ORGANIZATION_A, "active"))

		with self.assertRaises(frappe.PermissionError):
			self.open_mailed_link(REQUESTER)

	def test_package_whose_owner_is_another_person_is_refused(self):
		"""The request names the requester, but the file belongs to someone else."""
		self.file_row["owner"] = SECOND_ADMIN

		self.assertFalse(data_package.requester_allows_read(SiteFile(self.file_row), REQUESTER))
		with self.assertRaises(frappe.PermissionError):
			self.open_mailed_link(REQUESTER)

	def test_deleted_request_closes_the_package(self):
		self.requests.clear()

		with self.assertRaises(frappe.PermissionError):
			self.open_mailed_link(REQUESTER)

	def test_guest_and_administrator_are_refused(self):
		for user in ("Guest", "Administrator"):
			with self.subTest(user=user):
				self.assertFalse(data_package.requester_allows_read(SiteFile(self.file_row), user))

	def test_other_private_files_are_left_to_the_record_rule(self):
		other = SiteFile({**self.file_row, "attached_to_doctype": "ToDo", "attached_to_name": "TODO-1"})

		self.assertTrue(data_package.requester_allows_read(other, SECOND_ADMIN))


if __name__ == "__main__":
	unittest.main()
