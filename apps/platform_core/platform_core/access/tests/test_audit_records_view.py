# SPDX-License-Identifier: MIT
"""CC-P228 on a real site: the “Tenant Admin” lists and exports the audit records of its site.

The same acceptance samples as `platform_core/tests/test_cc_p228.py`, sent as real HTTP requests to
a bench site (D-6). The “Tenant Admin” is a Website User, so the request also proves the
`website_user_allowed_methods` entry. The expected fields come from the contract
(`contracts/platform_core-access.openapi.yaml`) (D-1). All people are made up.
"""

import csv
import io
import json

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import audit_records, tenant_admin
from platform_core.access.tests.base import PASSWORD
from platform_core.setup import panel_roles

API = "/api/method/platform_core.api.access."
HOLDER = "arv.yonetici@example.test"
PLAIN = "arv.uye@example.test"
MEMBER = "arv.degistiren@example.test"
OTHER = "arv.diger@example.test"
PLAIN_ROLE = "ARV Deneme Rol"
FIELDS = set(audit_records.COLUMNS)


def _user(email: str, roles: list[str]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name=email.split("@")[0],
			send_welcome_email=0,
			roles=[{"role": role} for role in roles],
		).insert()
	update_password(email, PASSWORD)


class TestAuditRecordsView(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		panel_roles.ensure()
		tenant_admin.ensure_permissions()
		if not frappe.db.exists("Role", PLAIN_ROLE):
			frappe.get_doc(doctype="Role", role_name=PLAIN_ROLE, desk_access=0).insert()
		for email, roles in ((HOLDER, [tenant_admin.ROLE]), (PLAIN, [PLAIN_ROLE]), (MEMBER, []), (OTHER, [])):
			_user(email, roles)
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.clean()
		frappe.db.commit()
		super().tearDownClass()

	@staticmethod
	def clean():
		frappe.db.delete("Version", {"docname": ["like", "ARV-%"]})
		frappe.db.delete("Activity Log", {"subject": ["like", "ARV %"]})
		frappe.db.delete("Access Log", {"report_name": ["like", "ARV %"]})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()
		super().tearDown()

	def send(self, client, method: str, path: str, *, body=None, query=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		if query:
			kwargs["query_string"] = query
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str = HOLDER):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", body={"usr": user, "pwd": PASSWORD})
		self.assertEqual(response.status_code, 200)
		return client

	def get(self, client, endpoint: str, query: dict | None = None):
		return self.send(client, "GET", API + endpoint, query=query or None)

	@staticmethod
	def version(owner: str, docname: str, created: str, changes: dict) -> str:
		name = frappe.get_doc(
			doctype="Version", ref_doctype="ToDo", docname=docname, data=json.dumps(changes)
		).insert().name
		frappe.db.set_value("Version", name, {"owner": owner, "creation": created}, update_modified=False)
		return name

	def fill(self) -> dict:
		names = {
			"member_old": self.version(MEMBER, "ARV-1", "2026-12-01 09:00:00", {"changed": [["status", "Open", "Closed"]]}),
			"member_new": self.version(MEMBER, "ARV-2", "2026-12-05 11:00:00", {"changed": [["description", "eski", "yeni"]]}),
			"other": self.version(OTHER, "ARV-3", "2026-12-03 10:00:00", {"changed": [["priority", "Low", "High"]]}),
		}
		frappe.get_doc(
			doctype="Activity Log", user=MEMBER, operation="Login", status="Success", subject="ARV giris"
		).insert()
		frappe.get_doc(
			doctype="Access Log",
			user=MEMBER,
			export_from="ToDo",
			file_type="PDF",
			method="PDF",
			report_name="ARV rapor",
			page="<table><tr><td>ARV gizli satir</td></tr></table>",
		).insert()
		return names

	def test_manager_roles_match_tenant_admin(self):
		self.assertEqual(audit_records.MANAGER_ROLES, {"System Manager", tenant_admin.ROLE})

	def test_holder_gets_only_the_version_rows_of_one_user(self):
		names = self.fill()
		client = self.login()
		response = self.get(client, "list_audit_records", {"record_type": "Version", "user": MEMBER})
		self.assertEqual(response.status_code, 200, response.data[:500])
		message = response.json["message"]
		self.assertEqual([row["name"] for row in message["records"]], [names["member_new"], names["member_old"]])
		self.assertEqual(set(message["records"][0]), FIELDS)
		self.assertEqual(message["records"][0]["details"], "description")
		self.assertNotIn("eski", response.get_data(as_text=True))
		self.assertIs(message["has_more"], False)

	def test_activity_and_access_rows_are_listed_without_report_content(self):
		self.fill()
		client = self.login()
		for record_type, action in (("Activity Log", "Login"), ("Access Log", "PDF")):
			with self.subTest(record_type=record_type):
				response = self.get(client, "list_audit_records", {"record_type": record_type, "user": MEMBER})
				self.assertEqual(response.status_code, 200, response.data[:500])
				rows = response.json["message"]["records"]
				self.assertEqual([row["action"] for row in rows], [action])
				self.assertNotIn("ARV gizli satir", response.get_data(as_text=True))

	def test_plain_user_gets_403(self):
		self.fill()
		client = self.login(PLAIN)
		for endpoint in ("list_audit_records", "export_audit_records"):
			with self.subTest(endpoint=endpoint):
				response = self.get(client, endpoint, {"record_type": "Version", "user": MEMBER})
				self.assertEqual(response.status_code, 403)
				self.assertNotIn("ARV-", response.get_data(as_text=True))

	def test_csv_holds_the_filtered_rows(self):
		names = self.fill()
		client = self.login()
		response = self.get(
			client,
			"export_audit_records",
			{"record_type": "Version", "user": MEMBER, "from_date": "2026-12-02", "to_date": "2026-12-31"},
		)
		self.assertEqual(response.status_code, 200, response.data[:500])
		self.assertIn("text/csv", response.headers["Content-Type"])
		self.assertIn("audit-version.csv", response.headers["Content-Disposition"])
		self.assertEqual(response.headers["Cache-Control"], "private, no-store")
		table = list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))
		self.assertEqual([row["name"] for row in table], [names["member_new"]])

	def test_wrong_query_gets_400(self):
		client = self.login()
		for query in ({}, {"record_type": "Error Log"}, {"record_type": "Version", "changed_by": MEMBER}):
			with self.subTest(query=query):
				self.assertEqual(self.get(client, "list_audit_records", query).status_code, 400)
