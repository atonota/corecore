# SPDX-License-Identifier: MIT
"""CC-P221: the idempotency key cleanup over real HTTP on a test site.

A local server runs Frappe's own `application`, so the request passes Frappe's login, method
and role checks. The rows and users are made up and removed after each test.

Run: dev/bin/test platform_core --module platform_core.idempotency.test_api
"""

import http.client
import json
import uuid
from threading import Thread

import frappe
from frappe.app import application
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime
from werkzeug.serving import make_server

ROUTE = "/api/method/platform_core.idempotency.api.purge_expired_keys"
KEY_DOCTYPE = "PLT Idempotency Key"
MANAGER = "cc-p221-manager@example.test"
PLAIN = "cc-p221-plain@example.test"


class TestPurgeExpiredKeysHTTP(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.server = make_server("127.0.0.1", 0, application, threaded=True)
		cls.addClassCleanup(cls.server.server_close)
		worker = Thread(target=cls.server.serve_forever, daemon=True)
		worker.start()
		cls.addClassCleanup(worker.join, 10)
		cls.addClassCleanup(cls.server.shutdown)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.marker = f"cc-p221-{uuid.uuid4().hex[:8]}"
		self.tokens = {MANAGER: self.user(MANAGER, "System Manager"), PLAIN: self.user(PLAIN, "Desk User")}
		now = now_datetime()
		self.row("old", status="done", finished_at=add_to_date(now, hours=-30))
		self.row("stale", status="processing", lock_expires_at=add_to_date(now, hours=-25))
		self.row("fresh", status="done", finished_at=add_to_date(now, hours=-1))
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		self.addCleanup(self.remove_rows)

	def remove_rows(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		frappe.db.delete(KEY_DOCTYPE, {"endpoint": self.marker})
		frappe.db.commit()  # nosemgrep: frappe-request-commit

	def user(self, email, role):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "CC P221", "send_welcome_email": 0}
			).insert()
		doc = frappe.get_doc("User", email)
		doc.set("roles", [])
		doc.append("roles", {"role": role})
		doc.api_key = frappe.generate_hash(length=15)
		secret = frappe.generate_hash(length=15)
		doc.api_secret = secret
		doc.save()
		return f"token {doc.api_key}:{secret}"

	def row(self, suffix, **values):
		frappe.get_doc(
			{
				"doctype": KEY_DOCTYPE,
				"organization": "org.example.test",
				"account": "cc-p221@example.test",
				"endpoint": self.marker,
				"idempotency_key": f"{self.marker}-{suffix}",
				"request_digest": "0" * 64,
				**values,
			}
		).db_insert()

	def post(self, user=None):
		connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
		headers = {"Host": frappe.local.site, "Accept": "application/json"}
		if user:
			headers["Authorization"] = self.tokens[user]
		try:
			connection.request("POST", ROUTE, headers=headers)
			response = connection.getresponse()
			return response.status, json.loads(response.read() or b"{}")
		finally:
			connection.close()

	def left(self):
		frappe.db.rollback()
		keys = frappe.get_all(KEY_DOCTYPE, filters={"endpoint": self.marker}, pluck="idempotency_key")
		return sorted(key.rsplit("-", 1)[1] for key in keys)

	def test_purge_expired_keys_guest_denied(self):
		status, _payload = self.post()
		self.assertEqual(status, 403)
		self.assertEqual(self.left(), ["fresh", "old", "stale"])

	def test_purge_expired_keys_foreign_data_denied(self):
		status, payload = self.post(PLAIN)
		self.assertEqual(status, 403)
		self.assertEqual(payload.get("exc_type"), "PermissionError")
		self.assertEqual(self.left(), ["fresh", "old", "stale"])

	def test_manager_deletes_expired_rows_and_gets_the_count(self):
		status, payload = self.post(MANAGER)
		self.assertEqual(status, 200)
		# Rows of earlier runs on the shared test site may expire too, so the count is a floor.
		self.assertGreaterEqual(payload["message"]["removed"], 2)
		self.assertEqual(self.left(), ["fresh"])
