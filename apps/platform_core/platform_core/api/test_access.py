"""Authorization tests of the access endpoints. The security gate requires these two tests for each endpoint.

The detailed behavior tests are in the `platform_core/erisim/tests/` folder.
"""

import re
import secrets

import frappe

from platform_core.access.record_links import LINK, REQUEST
from platform_core.access.tests.base import (
	DOCTYPE,
	EMPLOYEE_1,
	EMPLOYEE_2,
	HR,
	ROLE_EMPLOYEE,
	AccessRuleTestCase,
)

FIELD_BODY = {"doctype": DOCTYPE, "fieldname": "salary_amount", "permlevel": 0}
ROW_BODY = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE, "permissions": {"read": True}}
LEVEL_BODY = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE, "permlevel": 1, "read": True, "write": True}


class TestAccessEndpoints(AccessRuleTestCase):
	def explain(self, client, name: str, **query):
		return self.api(
			client, "GET", "explain_permission", query={"doctype": DOCTYPE, "name": name, **query}
		)

	def test_explain_permission_guest_denied(self):
		response = self.explain(self.anonymous(), self.records[EMPLOYEE_1])

		self.assertEqual(response.status_code, 403)

	def test_explain_permission_foreign_data_denied(self):
		"""An employee cannot ask about the permission of someone else. On the record of someone else a single denial reason is returned."""
		client = self.login(EMPLOYEE_1)

		other_user = self.explain(client, self.records[EMPLOYEE_1], user=EMPLOYEE_2)
		other_record = self.explain(client, self.records[EMPLOYEE_2])
		rule_doctype = self.api(
			client, "GET", "explain_permission", query={"doctype": "PLT Access Rule", "name": "AR-00001"}
		)

		self.assertEqual(other_user.status_code, 403)
		self.assertEqual(other_record.status_code, 200)
		self.assertFalse(other_record.json["message"]["allowed"])
		self.assertEqual(other_record.json["message"]["reason"], "not_permitted_or_missing")
		self.assertEqual(other_record.json["message"]["rules"], [])
		self.assertEqual(rule_doctype.status_code, 403)

	def test_get_access_summary_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "get_access_summary", query={"doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)

	def test_get_access_summary_foreign_data_denied(self):
		"""The employee has no read permission on the “Access Rule” document type."""
		response = self.api(
			self.login(EMPLOYEE_1), "GET", "get_access_summary", query={"doctype": "PLT Access Rule"}
		)

		self.assertEqual(response.status_code, 403)

	def test_set_field_level_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_field_level", body=FIELD_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.get_meta(DOCTYPE).get_field("salary_amount").permlevel, 1)

	def test_set_field_level_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_field_level", body=FIELD_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.get_meta(DOCTYPE).get_field("salary_amount").permlevel, 1)

	def test_set_level_access_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_level_access", body=LEVEL_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_set_level_access_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_level_access", body=LEVEL_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	# --- G-62: role permission rows. The holder's own tests are in `access/tests/test_tenant_admin.py`. ---

	def test_list_role_permissions_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_role_permissions", query={"doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)

	def test_list_role_permissions_foreign_data_denied(self):
		"""An employee has neither the “System Manager” nor the “Tenant Admin” role."""
		response = self.api(
			self.login(EMPLOYEE_1), "GET", "list_role_permissions", query={"doctype": DOCTYPE}
		)

		self.assertEqual(response.status_code, 403)

	def test_set_role_permission_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "set_role_permission", body=ROW_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_set_role_permission_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "set_role_permission", body=ROW_BODY)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_remove_role_permission_guest_denied(self):
		body = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE}
		response = self.api(self.anonymous(), "POST", "remove_role_permission", body=body)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	def test_remove_role_permission_foreign_data_denied(self):
		body = {"doctype": DOCTYPE, "role": ROLE_EMPLOYEE}
		response = self.api(self.login(EMPLOYEE_1), "POST", "remove_role_permission", body=body)

		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists("Custom DocPerm", {"parent": DOCTYPE}))

	# --- G-98: the Permission Log page. The holder's own tests are in `access/tests/test_permission_log.py`. ---

	def test_deliver_audit_events_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "deliver_audit_events", body={})
		self.assertEqual(response.status_code, 403)

	def test_deliver_audit_events_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "deliver_audit_events", body={})
		self.assertEqual(response.status_code, 403)

	def test_verify_audit_chain_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "verify_audit_chain", body={})
		self.assertEqual(response.status_code, 403)

	def test_verify_audit_chain_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "POST", "verify_audit_chain", body={})
		self.assertEqual(response.status_code, 403)

	def test_create_api_key_guest_denied(self):
		response = self.api(
			self.anonymous(),
			"POST",
			"create_api_key",
			body={"service_user": EMPLOYEE_2, "operations": ["ToDo:read"]},
		)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_create_api_key_foreign_data_denied(self):
		response = self.api(
			self.login(EMPLOYEE_1),
			"POST",
			"create_api_key",
			body={"service_user": EMPLOYEE_2, "operations": ["ToDo:read"]},
		)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_api_keys_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_api_keys")
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_api_keys_foreign_data_denied(self):
		response = self.api(self.login(EMPLOYEE_1), "GET", "list_api_keys")
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_revoke_api_key_guest_denied(self):
		response = self.api(self.anonymous(), "POST", "revoke_api_key", body={"key_id": "another-users-key"})
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_revoke_api_key_foreign_data_denied(self):
		response = self.api(
			self.login(EMPLOYEE_1), "POST", "revoke_api_key", body={"key_id": "another-users-key"}
		)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_permission_logs_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_permission_logs", query={"for_doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_permission_logs_foreign_data_denied(self):
		"""An employee reads no log row, not even the rows of its own record."""
		client = self.login(EMPLOYEE_1)

		for query in (
			{},
			{"for_doctype": DOCTYPE},
			{"for_doctype": DOCTYPE, "for_document": self.records[EMPLOYEE_1]},
			{"for_doctype": DOCTYPE, "for_document": self.records[EMPLOYEE_2]},
		):
			with self.subTest(query=query):
				response = self.api(client, "GET", "list_permission_logs", query=query)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)

	def test_list_ai_action_logs_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_ai_action_logs", query={"target_doctype": DOCTYPE})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_ai_action_logs_foreign_data_denied(self):
		"""An employee reads no log row, not even the rows of its own record."""
		client = self.login(EMPLOYEE_1)

		for query in (
			{},
			{"target_doctype": DOCTYPE},
			{"target_doctype": DOCTYPE, "target_name": self.records[EMPLOYEE_1]},
			{"target_doctype": DOCTYPE, "target_name": self.records[EMPLOYEE_2]},
		):
			with self.subTest(query=query):
				response = self.api(client, "GET", "list_ai_action_logs", query=query)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)

	def test_list_audit_records_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "list_audit_records", query={"record_type": "Version"})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_audit_records_foreign_data_denied(self):
		"""CC-P228: an employee reads no audit row, not even its own changes."""
		client = self.login(EMPLOYEE_1)

		for user in (EMPLOYEE_1, EMPLOYEE_2):
			for record_type in ("Version", "Activity Log", "Access Log"):
				with self.subTest(user=user, record_type=record_type):
					query = {"record_type": record_type, "user": user}
					response = self.api(client, "GET", "list_audit_records", query=query)

					self.assertEqual(response.status_code, 403)
					self.assertNotIn("message", response.json)

	def test_export_audit_records_guest_denied(self):
		response = self.api(self.anonymous(), "GET", "export_audit_records", query={"record_type": "Version"})

		self.assertEqual(response.status_code, 403)
		self.assertNotIn(b"record_type,name", response.data)

	def test_export_audit_records_foreign_data_denied(self):
		"""CC-P228: an employee gets no CSV file, not even of its own changes."""
		client = self.login(EMPLOYEE_1)

		for user in (EMPLOYEE_1, EMPLOYEE_2):
			with self.subTest(user=user):
				query = {"record_type": "Version", "user": user}
				response = self.api(client, "GET", "export_audit_records", query=query)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn(b"record_type,name", response.data)
				self.assertNotIn("attachment", response.headers.get("Content-Disposition", ""))

	def test_list_operator_audit_records_guest_denied(self):
		response = self.api(
			self.anonymous(), "GET", "list_operator_audit_records", query={"record_type": "Version"}
		)

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_list_operator_audit_records_foreign_data_denied(self):
		"""CC-P361: no one reads the operator report without a support approval, and no read is logged."""
		method = "platform_core.api.access.list_operator_audit_records"
		for user in (EMPLOYEE_1, HR):
			client = self.login(user)
			for record_type in ("Version", "Activity Log", "Access Log"):
				with self.subTest(user=user, record_type=record_type):
					query = {"record_type": record_type}
					response = self.api(client, "GET", "list_operator_audit_records", query=query)

					self.assertEqual(response.status_code, 403)
					self.assertNotIn("message", response.json)
		self.assertFalse(frappe.db.exists("Access Log", {"method": method}))


# The record type is governed by the access rule engine. A role without a rule reads nothing,
# so the System Manager cannot share these records. HR reads every record and has the share
# permission, so HR is the sharer here.
SHARER = HR


class TestRecordLinks(AccessRuleTestCase):
	def clean_link(self, link_id):
		frappe.db.delete("Activity Log", {"reference_doctype": LINK, "reference_name": link_id})
		frappe.db.delete(LINK, {"name": link_id})
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def clean_requests(self, name):
		requests = frappe.get_all(
			REQUEST, filters={"target_type": DOCTYPE, "target_name": name}, pluck="name"
		)
		if requests:
			frappe.db.delete(
				"Activity Log", {"reference_doctype": REQUEST, "reference_name": ("in", requests)}
			)
			frappe.db.delete(REQUEST, {"name": ("in", requests)})
			frappe.db.commit()  # nosemgrep: frappe-request-commit

	def rpc(self, client, method, **body):
		return self.send(client, "POST", f"/api/method/platform_core.api.access.{method}", body=body)

	def test_private_link_uses_the_readers_own_permission(self):
		name = self.records[EMPLOYEE_2]
		sharer = self.login(SHARER)
		response = self.rpc(sharer, "create_record_link", doctype=DOCTYPE, name=name)
		self.assertEqual(response.status_code, 200)
		link = response.json["message"]
		self.addCleanup(self.clean_link, link["id"])
		token = link["path"].split("#", 1)[1]
		self.assertNotIn(name, link["path"])

		reader = self.login(EMPLOYEE_2)
		other = self.login(EMPLOYEE_1)
		opened = self.rpc(reader, "open_record_link", token=token)
		self.assertEqual(opened.status_code, 200)
		self.assertEqual(opened.json["message"]["name"], name)
		denied = self.rpc(other, "open_record_link", token=token)
		self.assertEqual(denied.status_code, 404)
		self.assertNotIn(name, denied.get_data(as_text=True))

		self.assertEqual(self.rpc(other, "revoke_record_link", link_id=link["id"]).status_code, 404)
		self.assertEqual(self.rpc(sharer, "revoke_record_link", link_id=link["id"]).status_code, 200)
		self.assertEqual(self.rpc(sharer, "revoke_record_link", link_id=link["id"]).status_code, 200)
		self.assertEqual(self.rpc(reader, "open_record_link", token=token).status_code, 410)
		for event in ("Record link created", "Record link revoked"):
			self.assertEqual(
				frappe.db.count("Activity Log", {"reference_name": link["id"], "subject": event}), 1
			)

	def remove_record(self, name):
		frappe.set_user("Administrator")
		frappe.delete_doc(DOCTYPE, name, force=True, ignore_missing=True)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def test_private_link_does_not_follow_a_new_record_with_the_same_name(self):
		"""A link names one record. A later record that reuses the name is a different record."""
		frappe.set_user("Administrator")
		name = self.insert_record(EMPLOYEE_2)
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		self.addCleanup(self.remove_record, name)
		self.addCleanup(self.clean_requests, name)
		sharer = self.login(SHARER)
		link = self.rpc(sharer, "create_record_link", doctype=DOCTYPE, name=name).json["message"]
		self.addCleanup(self.clean_link, link["id"])
		token = link["path"].split("#", 1)[1]
		reader = self.login(EMPLOYEE_2)
		self.assertEqual(self.rpc(reader, "open_record_link", token=token).status_code, 200)

		frappe.set_user("Administrator")
		replacement = frappe.copy_doc(frappe.get_doc(DOCTYPE, name))
		frappe.delete_doc(DOCTYPE, name, force=True)
		replacement.insert(set_name=name)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

		# The reader may read the new record. The link was not made for the new record.
		self.assertEqual(self.rest_get(reader, name).status_code, 200)
		reopened = self.rpc(reader, "open_record_link", token=token)
		self.assertEqual(reopened.status_code, 404)
		self.assertEqual(reopened.json, {"message": {"status": "unavailable"}})
		outsider = self.login(EMPLOYEE_1)
		asked = self.rpc(outsider, "request_record_access", token=token)
		self.assertEqual(asked.json, {"message": {"status": "received"}})
		self.assertEqual(frappe.db.count(REQUEST, {"target_type": DOCTYPE, "target_name": name}), 0)
		# The creator can still revoke the link.
		self.assertEqual(self.rpc(sharer, "revoke_record_link", link_id=link["id"]).status_code, 200)

	def test_request_record_access_foreign_data_denied(self):
		name = self.records[EMPLOYEE_2]
		self.addCleanup(self.clean_requests, name)
		reader = self.login(EMPLOYEE_1)
		valid = self.rpc(reader, "request_record_access", doctype=DOCTYPE, name=name)
		missing = self.rpc(reader, "request_record_access", doctype=DOCTYPE, name="missing-record")
		repeat = self.rpc(reader, "request_record_access", doctype=DOCTYPE, name=name)

		self.assertEqual(valid.status_code, 202)
		self.assertEqual(valid.json, {"message": {"status": "received"}})
		self.assertEqual(valid.json, missing.json)
		self.assertEqual(valid.json, repeat.json)
		filters = {"target_type": DOCTYPE, "target_name": name, "owner": EMPLOYEE_1}
		self.assertEqual(frappe.db.count(REQUEST, filters), 1)
		request_id = frappe.db.get_value(REQUEST, filters, "name")
		self.assertTrue(
			frappe.db.exists(
				"Activity Log", {"reference_name": request_id, "subject": "Record access requested"}
			)
		)
		self.assertEqual(self.rest_get(reader, name).status_code, 403)

	def test_request_record_access_counts_a_new_record_with_the_same_name(self):
		"""A repeated request for one record is one row. A later record with the same name is new."""
		frappe.set_user("Administrator")
		name = self.insert_record(EMPLOYEE_2)
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		self.addCleanup(self.remove_record, name)
		self.addCleanup(self.clean_requests, name)
		reader = self.login(EMPLOYEE_1)
		filters = {"target_type": DOCTYPE, "target_name": name, "owner": EMPLOYEE_1}

		for _attempt in range(2):
			asked = self.rpc(reader, "request_record_access", doctype=DOCTYPE, name=name)
			self.assertEqual(asked.status_code, 202)
		self.assertEqual(frappe.db.count(REQUEST, filters), 1)

		frappe.set_user("Administrator")
		replacement = frappe.copy_doc(frappe.get_doc(DOCTYPE, name))
		frappe.delete_doc(DOCTYPE, name, force=True)
		replacement.insert(set_name=name)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

		asked = self.rpc(reader, "request_record_access", doctype=DOCTYPE, name=name)
		self.assertEqual(asked.status_code, 202)
		self.assertEqual(asked.json, {"message": {"status": "received"}})
		self.assertEqual(frappe.db.count(REQUEST, filters), 2)
		requests = frappe.get_all(REQUEST, filters=filters, pluck="name")
		for request_id in requests:
			self.assertEqual(
				frappe.db.count(
					"Activity Log", {"reference_name": request_id, "subject": "Record access requested"}
				),
				1,
			)

	def test_guest_preview_depends_on_route_shape_only(self):
		visitor = self.anonymous()
		name = self.records[EMPLOYEE_2]
		prefix = "/panel/hrms/leave-application/"
		existing = self.send(visitor, "GET", prefix + name)
		missing = self.send(visitor, "GET", prefix + "missing-record")
		self.assertEqual(existing.status_code, 200)
		self.assertEqual(missing.status_code, 200)
		self.assertEqual(existing.headers["X-Robots-Tag"], "noindex, nofollow")
		first = existing.get_data(as_text=True)
		second = missing.get_data(as_text=True)
		self.assertNotIn(self.stored(name, "title"), first)
		self.assertEqual(first.replace(name, "missing-record"), second)
		# The card text is fixed source text, translated into the page language only.
		lang = re.search(r'<html lang="([^"]+)"', first).group(1)
		context = "shell.record_preview"
		for prop, expected in (
			("title", frappe._("Record", lang=lang, context=context)),
			("description", frappe._("Sign in to open this record.", lang=lang, context=context)),
			("image", "/api/method/platform_core.api.shell.record_preview_image"),
		):
			pattern = rf'property="og:{prop}" content="([^"]+)"'
			left = re.search(pattern, first).group(1)
			right = re.search(pattern, second).group(1)
			self.assertEqual(left, right)
			if prop == "image":
				self.assertTrue(left.endswith(expected))
			else:
				self.assertEqual(left, expected)
		self.assertEqual(existing.headers["Vary"], "Cookie, Sec-Fetch-User")
		self.assertEqual(existing.headers["Cache-Control"], "private, no-store")

		image = self.send(visitor, "GET", "/api/method/platform_core.api.shell.record_preview_image")
		self.assertEqual(image.status_code, 200)
		self.assertEqual(image.mimetype, "image/png")
		self.assertTrue(image.data.startswith(b"\x89PNG\r\n\x1a\n"))

	def test_create_record_link_guest_denied(self):
		response = self.rpc(
			self.anonymous(), "create_record_link", doctype=DOCTYPE, name=self.records[EMPLOYEE_2]
		)
		self.assertEqual(response.status_code, 403)

	def test_create_record_link_foreign_data_denied(self):
		reader = self.login(EMPLOYEE_1)
		response = self.rpc(reader, "create_record_link", doctype=DOCTYPE, name=self.records[EMPLOYEE_2])
		missing = self.rpc(reader, "create_record_link", doctype=DOCTYPE, name="missing-record")
		self.assertEqual(response.status_code, 404)
		self.assertEqual(response.json, {"message": {"status": "unavailable"}})
		self.assertEqual(response.json, missing.json)

	def test_open_record_link_guest_denied(self):
		response = self.rpc(self.anonymous(), "open_record_link", token=secrets.token_urlsafe(32))
		self.assertEqual(response.status_code, 403)

	def test_open_record_link_foreign_data_denied(self):
		sharer = self.login(SHARER)
		response = self.rpc(sharer, "create_record_link", doctype=DOCTYPE, name=self.records[EMPLOYEE_2])
		link = response.json["message"]
		self.addCleanup(self.clean_link, link["id"])
		reader = self.login(EMPLOYEE_1)
		denied = self.rpc(reader, "open_record_link", token=link["path"].split("#", 1)[1])
		missing = self.rpc(reader, "open_record_link", token=secrets.token_urlsafe(32))
		self.assertEqual(denied.status_code, 404)
		self.assertEqual(denied.json, {"message": {"status": "unavailable"}})
		self.assertEqual(denied.json, missing.json)

	def test_revoke_record_link_guest_denied(self):
		response = self.rpc(self.anonymous(), "revoke_record_link", link_id=secrets.token_hex(16))
		self.assertEqual(response.status_code, 403)

	def test_revoke_record_link_foreign_data_denied(self):
		sharer = self.login(SHARER)
		response = self.rpc(sharer, "create_record_link", doctype=DOCTYPE, name=self.records[EMPLOYEE_2])
		link_id = response.json["message"]["id"]
		self.addCleanup(self.clean_link, link_id)
		reader = self.login(EMPLOYEE_1)
		response = self.rpc(reader, "revoke_record_link", link_id=link_id)
		missing = self.rpc(reader, "revoke_record_link", link_id=secrets.token_hex(16))
		self.assertEqual(response.status_code, 404)
		self.assertEqual(response.json, {"message": {"status": "unavailable"}})
		self.assertEqual(response.json, missing.json)
		self.assertFalse(frappe.db.get_value(LINK, link_id, "revoked_at"))

	def test_request_record_access_guest_denied(self):
		response = self.rpc(
			self.anonymous(), "request_record_access", doctype=DOCTYPE, name=self.records[EMPLOYEE_2]
		)
		self.assertEqual(response.status_code, 403)


class TestFileDownloadLinks(AccessRuleTestCase):
	"""CC-189: a temporary download address opens a private file of a record the member may read."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.files = {}
		for user in (EMPLOYEE_1, EMPLOYEE_2):
			name = cls.records[user]
			file = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": f"cc189-{name}.txt",
					"attached_to_doctype": DOCTYPE,
					"attached_to_name": name,
					"is_private": 1,
					"content": f"cc189 file of {name}".encode(),
				}
			).insert()
			cls.files[user] = file.name
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		for file_name in cls.files.values():
			frappe.delete_doc("File", file_name, force=True)
		# Committed on purpose: other connections must see this.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		super().tearDownClass()

	def create_link(self, client, file_name):
		return self.api(client, "POST", "create_file_download_link", body={"file": file_name})

	def token_of(self, response):
		self.assertEqual(response.status_code, 200)
		return response.json["message"]["path"].split("?token=", 1)[1]

	def download(self, client, token):
		return self.api(client, "GET", "download_file", query={"token": token})

	def test_create_file_download_link_guest_denied(self):
		response = self.create_link(self.anonymous(), self.files[EMPLOYEE_1])
		self.assertEqual(response.status_code, 403)

	def test_create_file_download_link_foreign_data_denied(self):
		reader = self.login(EMPLOYEE_1)
		foreign = self.create_link(reader, self.files[EMPLOYEE_2])
		missing = self.create_link(reader, "missing-file")
		self.assertEqual(foreign.status_code, 403)
		self.assertEqual(missing.status_code, 403)
		self.assertNotIn("message", foreign.json)
		self.assertEqual(foreign.json.get("exc_type"), missing.json.get("exc_type"))

	def test_download_file_guest_denied(self):
		token = self.token_of(self.create_link(self.login(EMPLOYEE_1), self.files[EMPLOYEE_1]))
		response = self.download(self.anonymous(), token)
		self.assertEqual(response.status_code, 403)

	def test_download_file_foreign_data_denied(self):
		token = self.token_of(self.create_link(self.login(SHARER), self.files[EMPLOYEE_2]))
		reader = self.login(EMPLOYEE_1)
		self.assertEqual(self.download(reader, token).status_code, 403)
		self.assertEqual(self.download(reader, "a" * 20 + "." + "b" * 43).status_code, 403)

	def test_member_reads_own_file_through_the_address(self):
		reader = self.login(EMPLOYEE_1)
		token = self.token_of(self.create_link(reader, self.files[EMPLOYEE_1]))
		response = self.download(reader, token)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.get_data(), f"cc189 file of {self.records[EMPLOYEE_1]}".encode())
		self.assertEqual(response.headers["Cache-Control"], "private, no-store")
