# SPDX-License-Identifier: MIT
"""Shared fixture of the anonymization tests.

The test modules `test_anonymization*` use these sample people, constants and helpers.
This module holds no tests, so test discovery skips it.
"""

import hashlib
import hmac

import frappe
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils.background_jobs import get_queue, get_queue_args

from platform_core.identity import provider_setup
from platform_core.identity.tests import helpers as h

ANONYMIZE = "/api/method/platform_core.api.identity.anonymize_user"
PROVISION = "/api/method/platform_core.api.identity.provision"
SET_ENABLED = "/api/method/platform_core.api.identity.set_enabled"
CHANGE_EMAIL = "/api/method/platform_core.api.identity.change_email"
DELETED = "silinecek.musteri@example.test"
NAMESAKE = "adas.musteri@example.test"
SUBJECT = "sub-silinecek"
FULL_NAME = "Ayse Ornekoglu"
LINK = "PLT Identity Link"
DELETION = "PLT Identity Deletion"


def expected_hash() -> str:
	key = h.TEST_SETTINGS["kimlik_deletion_hmac_key"].encode()
	return hmac.new(key, f"{h.ISSUER}\n{SUBJECT}".encode(), hashlib.sha256).hexdigest()


class AnonymizationTestCase(FrappeAPITestCase):
	"""Shared sample people, cleanup and the service call of the anonymization tests."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		cls.address_country = frappe.db.get_value("Country", {}, "name")
		if not (
			frappe.db.exists("Address Template", {"country": cls.address_country})
			or frappe.db.exists("Address Template", {"is_default": 1})
		):
			template = frappe.get_doc(
				{
					"doctype": "Address Template",
					"country": cls.address_country,
					"template": "{{ address_line1 }}",
				}
			).insert()
			cls.addClassCleanup(h.refresh)
			cls.addClassCleanup(frappe.db.delete, "Address Template", {"name": template.name})
		provider_setup.ensure_social_login_key()
		h.refresh()
		cls.key = h.key()
		cls.patcher = h.jwks_patch(cls.key)
		cls.patcher.start()
		cls.addClassCleanup(cls.patcher.stop)

	def setUp(self):
		super().setUp()
		h.clear_links(DELETED, NAMESAKE)
		self._remove_test_people()
		self.addCleanup(self._remove_test_people)
		h.ensure_user(DELETED)
		frappe.db.set_value("User", DELETED, {"first_name": "Ayse", "last_name": "Ornekoglu"})
		# Another person with the same full name (review finding E3).
		h.ensure_user(NAMESAKE)
		frappe.db.set_value("User", NAMESAKE, {"first_name": "Ayse", "last_name": "Ornekoglu"})
		for email in (DELETED, NAMESAKE):
			frappe.db.set_value("User", email, "full_name", FULL_NAME)
		self.link = h.make_link(SUBJECT, DELETED)
		# Frappe creates one Contact for a new website user (User.after_insert). The test uses that record.
		self.contact = frappe.db.get_value("Contact", {"email_id": DELETED}, "name")
		self.assertTrue(self.contact)
		frappe.db.set_value("Contact", self.contact, {"first_name": "Ayse", "last_name": "Ornekoglu"})
		# A business record owned by the person. It must stay after anonymization.
		self.todo = frappe.get_doc(
			{"doctype": "ToDo", "description": "Ornek is kaydi", "allocated_to": DELETED}
		).insert(ignore_permissions=True)
		frappe.db.set_value("ToDo", self.todo.name, "owner", DELETED, update_modified=False)
		self.namesake_comment = self._comment(NAMESAKE, f"{FULL_NAME} yazdi")
		self.own_comment = self._comment(DELETED, f"Bana {DELETED} adresinden yazin")
		frappe.db.commit()

	def _comment(self, owner: str, content: str) -> frappe._dict:
		doc = frappe.get_doc(
			{
				"doctype": "Comment",
				"comment_type": "Comment",
				"reference_doctype": "ToDo",
				"reference_name": self.todo.name,
				"content": content,
				"comment_email": owner,
				"comment_by": FULL_NAME,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Comment", doc.name, "owner", owner, update_modified=False)
		return doc

	@staticmethod
	def _pending_renames():
		"""Returns the queued owner updates of the sample people. The test site has no worker to run them.

		Frappe 16.68 moves `owner` to the new name in a job (`User.after_rename`). It refuses to delete or
		rename a user while that job waits (`User.validate_no_pending_owner_sweep`).
		"""
		jobs = []
		for job in get_queue("long").jobs:
			queued = get_queue_args(job)
			if (
				queued.get("site") == frappe.local.site
				and queued.get("method") == "frappe.core.doctype.user.user.rewrite_owner_fields"
				and queued["kwargs"]["old_name"] in (DELETED, NAMESAKE)
			):
				jobs.append(job)
		return jobs

	@classmethod
	def _remove_test_people(cls):
		"""Removes the sample people and what earlier runs anonymized. Only test data is touched."""
		# The rows that such a job would update are deleted below, so the job has no work left.
		for job in cls._pending_renames():
			job.delete()
		for email in (DELETED, NAMESAKE):
			for name in frappe.get_all("Contact Email", filters={"email_id": email}, pluck="parent"):
				frappe.delete_doc("Contact", name, force=True, ignore_permissions=True, ignore_missing=True)
		for name in frappe.get_all("Contact", filters={"name": ("like", "deleted-user-%")}, pluck="name"):
			frappe.delete_doc("Contact", name, force=True, ignore_permissions=True, ignore_missing=True)
		frappe.db.delete("ToDo", {"description": "Ornek is kaydi"})
		frappe.db.delete("Comment", {"reference_doctype": "ToDo", "content": ("like", "%yaz%")})
		frappe.db.delete(DELETION, {"name": expected_hash()})
		frappe.db.delete(LINK, {"subject": SUBJECT})
		for name in frappe.get_all("User", filters={"name": ("like", "deleted-user-%")}, pluck="name"):
			frappe.delete_doc("User", name, force=True, ignore_permissions=True, ignore_missing=True)
		for email in (DELETED, NAMESAKE):
			frappe.delete_doc("User", email, force=True, ignore_permissions=True, ignore_missing=True)
		frappe.db.commit()

	def call(self, path=ANONYMIZE, body=None, **token):
		signed = self.key.sign(h.access_payload(**token))
		return h.request(
			h.new_client().post,
			path,
			json=body if body is not None else self.body(),
			headers={"Authorization": f"Bearer {signed}"},
		)

	def body(self, **overrides):
		payload = {"issuer": h.ISSUER, "subject": SUBJECT}
		payload.update(overrides)
		return payload

	def _file(self, name: str, doctype: str, docname: str, *, field: str | None = None) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": name,
				"content": name.encode(),
				"is_private": 1,
				"attached_to_doctype": doctype,
				"attached_to_name": docname,
				"attached_to_field": field,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("File", doc.name, "owner", DELETED, update_modified=False)
		frappe.db.commit()
		self.addCleanup(
			frappe.delete_doc, "File", doc.name, force=True, ignore_permissions=True, ignore_missing=True
		)
		return doc.name
