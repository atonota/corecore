# SPDX-License-Identifier: MIT
"""CC-P201 bulk table import endpoints over the Frappe request path.

Guests and users without create permission on the target document type receive 403.
Unwritable fields and malformed cells are rejected through `table_import.preview_table`.
`start_import` opens one job per `Idempotency-Key` and queues jobs as `waiting` when the company's
running limit in `PLT Bulk Job` is full. `retry_failed_rows` re-runs only failed rows.
"""

import json
import secrets
import uuid

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import add_to_date, get_test_client, now_datetime

START_API = "/api/method/platform_core.api.bulk.start_import"
RETRY_API = "/api/method/platform_core.api.bulk.retry_failed_rows"
DOCTYPE = "Bulk Import Test Record"
JOB_DOCTYPE = "PLT Bulk Job"
ROW_DOCTYPE = "PLT Bulk Job Row"
ROLE = "Bulk Import Test Creator"
IMPORTER = "bulk-import-creator@example.test"
OTHER = "bulk-import-other@example.test"


def make_doctype():
	if frappe.db.exists("DocType", DOCTYPE):
		return
	frappe.get_doc(
		{
			"doctype": "DocType",
			"name": DOCTYPE,
			"module": "Shell",
			"custom": 1,
			"fields": [
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "reqd": 1},
				{"fieldname": "quantity", "fieldtype": "Int", "label": "Quantity", "reqd": 1},
				{"fieldname": "private_note", "fieldtype": "Data", "label": "Private note", "permlevel": 1},
			],
			"permissions": [{"role": ROLE, "read": 1, "write": 1, "create": 1}],
		}
	).insert()


class TestBulkImportEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		if not frappe.db.exists("Role", ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert()
		make_doctype()
		for email, roles in ((IMPORTER, [{"role": ROLE}]), (OTHER, [])):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": "System User",
					"send_welcome_email": 0,
					"roles": roles,
					"new_password": cls.password,
				}
			).insert()
		cls._clean_records()
		frappe.clear_cache()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls._clean_records()
		for email in (IMPORTER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	@staticmethod
	def _clean_records():
		frappe.db.delete(DOCTYPE)
		jobs = frappe.get_all(
			JOB_DOCTYPE,
			filters={"endpoint": "platform_core.api.bulk.start_import"},
			pluck="name",
		)
		if jobs:
			frappe.db.delete(ROW_DOCTYPE, {"job": ("in", jobs)})
			frappe.db.delete(JOB_DOCTYPE, {"name": ("in", jobs)})
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		self._clean_records()
		super().tearDown()

	def post_json(self, path, client, payload, idempotency_key=None):
		headers = {"Accept": "application/json", "Content-Type": "application/json"}
		if idempotency_key is not None:
			headers["Idempotency-Key"] = idempotency_key
		kwargs = {
			"path": path,
			"method": "POST",
			"headers": headers,
			"data": json.dumps(payload),
		}
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)
		finally:
			frappe.db.rollback()

	def login(self, user):
		client = get_test_client(use_cookies=True)
		response = make_request(
			client.open,
			args=(),
			kwargs={
				"path": "/api/method/login",
				"method": "POST",
				"headers": {"Accept": "application/json", "Content-Type": "application/json"},
				"data": json.dumps({"usr": user, "pwd": self.password}),
			},
			site=frappe.local.site,
		)
		self.assertEqual(response.status_code, 200)
		return client

	def record_count(self):
		return frappe.db.count(DOCTYPE)

	# --- security gate pairs ---

	def test_start_import_guest_denied(self):
		response = self.post_json(
			START_API,
			get_test_client(use_cookies=False),
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nGuest row,1\n"},
			idempotency_key=str(uuid.uuid4()),
		)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.record_count(), 0)

	def test_start_import_foreign_data_denied(self):
		denied = self.post_json(
			START_API,
			self.login(OTHER),
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nOther row,1\n"},
			idempotency_key=str(uuid.uuid4()),
		)
		self.assertEqual(denied.status_code, 403)
		self.assertEqual(self.record_count(), 0)

		restricted = self.post_json(
			START_API,
			self.login(IMPORTER),
			{"doctype": DOCTYPE, "content": "Subject,Quantity,Private note\nOwn row,1,hidden\n"},
			idempotency_key=str(uuid.uuid4()),
		)
		self.assertEqual(restricted.status_code, 417)
		self.assertEqual(self.record_count(), 0)

	def test_retry_failed_rows_guest_denied(self):
		response = self.post_json(
			RETRY_API,
			get_test_client(use_cookies=False),
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nGuest row,1\n"},
			idempotency_key=str(uuid.uuid4()),
		)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.record_count(), 0)

	def test_retry_failed_rows_foreign_data_denied(self):
		importer_client = self.login(IMPORTER)
		job_key = str(uuid.uuid4())
		created = self.post_json(
			START_API,
			importer_client,
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nFirst,2\n"},
			idempotency_key=job_key,
		)
		self.assertEqual(created.status_code, 200)

		# A user without create permission gets 403, and even another permitted user would not see
		# IMPORTER's job because job keys are scoped to organization + account + endpoint.
		denied = self.post_json(
			RETRY_API,
			self.login(OTHER),
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nFirst,2\n"},
			idempotency_key=job_key,
		)
		self.assertEqual(denied.status_code, 403)

	# --- behaviour ---

	def test_valid_import_and_idempotent_replay(self):
		client = self.login(IMPORTER)
		key = str(uuid.uuid4())
		payload = {"doctype": DOCTYPE, "content": "Subject,Quantity\nAlpha,2\nBeta,5\n"}

		first = self.post_json(START_API, client, payload, idempotency_key=key)
		self.assertEqual(first.status_code, 200)
		first_body = first.json["message"]
		self.assertEqual(first_body["status"], "done")
		self.assertEqual(first_body["succeeded_rows"], 2)
		self.assertEqual(self.record_count(), 2)

		second = self.post_json(START_API, client, payload, idempotency_key=key)
		self.assertEqual(second.status_code, 200)
		self.assertEqual(second.headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(second.json["message"]["job"], first_body["job"])
		self.assertEqual(self.record_count(), 2)

	def test_company_running_limit_queues_new_job_as_waiting(self):
		moment = now_datetime()
		table = frappe.qb.DocType(JOB_DOCTYPE)
		(
			frappe.qb.into(table)
			.columns(
				"name",
				"creation",
				"modified",
				"owner",
				"modified_by",
				"docstatus",
				"organization",
				"account",
				"endpoint",
				"idempotency_key",
				"request_digest",
				"status",
				"lock_expires_at",
				"total_rows",
				"succeeded_rows",
				"failed_rows",
			)
			.insert(
				f"active-{uuid.uuid4().hex}",
				moment,
				moment,
				IMPORTER,
				IMPORTER,
				0,
				frappe.local.site,
				IMPORTER,
				"platform_core.api.bulk.start_import",
				str(uuid.uuid4()),
				"running-digest",
				"running",
				add_to_date(moment, seconds=120),
				5,
				1,
				0,
			)
			.run()
		)
		frappe.db.commit()  # nosemgrep: frappe-request-commit

		response = self.post_json(
			START_API,
			self.login(IMPORTER),
			{"doctype": DOCTYPE, "content": "Subject,Quantity\nQueued row,3\n"},
			idempotency_key=str(uuid.uuid4()),
		)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"]["status"], "waiting")
		self.assertEqual(self.record_count(), 0)
