# SPDX-License-Identifier: MIT
"""G-64: the “Tenant Admin” reads the AI Action Log of its own site in the panel (AJA-6873).

The type stays readable only by a System Manager. The endpoint gives a page of rows to the two
roles of `tenant_admin.require_manager`. Each row names its Version record, so the panel links an
AI change to the change history. The expected fields come from the contract
(`contracts/platform_core-access.openapi.yaml`) (D-1). Written before the code. All people are
made up.
"""

import json
from urllib.parse import quote

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import tenant_admin
from platform_core.access.tests.base import PASSWORD
from platform_core.setup import panel_roles

API = "/api/method/platform_core.api.access."
HOLDER = "aal.yonetici@example.test"
PLAIN = "aal.uye@example.test"
PLAIN_ROLE = "AAL Deneme Rol"
LOG = "PLT AI Action Log"
TARGET = "AAL Deneme Kayit"
FIELDS = {
	"name",
	"created_at",
	"user",
	"stage",
	"tool",
	"tool_class",
	"target_doctype",
	"target_name",
	"decision",
	"deny_reason",
	"approval_state",
	"result",
	"version",
	"ip",
}


def _user(email: str, roles: list[str]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			doctype="User",
			email=email,
			first_name=email.split("@")[0],
			send_welcome_email=0,
			roles=[{"role": role} for role in roles],
		).insert(ignore_permissions=True)
	update_password(email, PASSWORD)


def _log(**values) -> str:
	row = {
		"doctype": LOG,
		"user": "Administrator",
		"principal": "human_session",
		"stage": "execute",
		"tool": "update_document",
		"tool_class": "write",
		"target_doctype": "ToDo",
		"target_name": TARGET,
		"args_hash": "0" * 64,
		"decision": "allowed",
		"result": "succeeded",
		"session_id": "gizli-oturum-ozeti",
		"client_info": "deneme istemci",
		"ip": "192.0.2.10",
	}
	row.update(values)
	# ignore-permissions: test fixture; the log type has no create right for any role.
	return frappe.get_doc(row).insert(ignore_permissions=True).name


class TestAIActionLogView(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		panel_roles.ensure()
		tenant_admin.ensure_permissions()
		if not frappe.db.exists("Role", PLAIN_ROLE):
			frappe.get_doc(doctype="Role", role_name=PLAIN_ROLE, desk_access=0).insert()
		_user(HOLDER, [tenant_admin.ROLE])
		_user(PLAIN, [PLAIN_ROLE])
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDownClass()

	@staticmethod
	def clean():
		frappe.db.delete(LOG, {"target_name": ["like", "AAL %"]})
		todos = frappe.get_all("ToDo", filters={"description": ["like", "AAL %"]}, pluck="name")
		if todos:
			frappe.db.delete("Version", {"ref_doctype": "ToDo", "docname": ["in", todos]})
			frappe.db.delete("ToDo", {"name": ["in", todos]})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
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
		frappe.db.commit()  # nosemgrep: frappe-request-commit
		try:
			return make_request(client.open, args=(), kwargs=kwargs, site=self.site)
		finally:
			frappe.db.rollback()

	def login(self, user: str = HOLDER):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", body={"usr": user, "pwd": PASSWORD})
		self.assertEqual(response.status_code, 200)
		return client

	def logs(self, client, **query):
		return self.send(client, "GET", API + "list_ai_action_logs", query=query or None)

	def test_holder_reads_the_rows_of_a_target_newest_first(self):
		older = _log(stage="preview", result="")
		newer = _log(stage="execute")
		client = self.login()
		response = self.logs(client, target_doctype="ToDo", target_name=TARGET)
		self.assertEqual(response.status_code, 200)
		message = response.json["message"]
		self.assertEqual([row["name"] for row in message["logs"]], [newer, older])
		row = message["logs"][0]
		self.assertEqual(set(row), FIELDS)
		self.assertEqual(row["tool"], "update_document")
		self.assertEqual(row["decision"], "allowed")
		self.assertIs(message["has_more"], False)

	def test_the_row_names_its_version_record(self):
		todo = frappe.get_doc(doctype="ToDo", description="AAL deneme").insert(ignore_permissions=True)
		changes = {"changed": [["description", "AAL deneme", "AAL deneme, yeni"]]}
		# Frappe skips `save_version` while `frappe.in_test` is true (`Document._save`).
		version = (
			frappe.get_doc(
				doctype="Version", ref_doctype="ToDo", docname=todo.name, data=json.dumps(changes)
			)
			.insert(ignore_permissions=True)
			.name
		)
		_log(target_name="AAL " + todo.name, version=version)
		client = self.login()
		response = self.logs(client, target_name="AAL " + todo.name)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"]["logs"][0]["version"], version)

	def test_a_denial_is_listed_with_its_reason(self):
		_log(decision="denied", deny_reason="write_off", result="", stage="call")
		_log(decision="denied", deny_reason="invalid_token", result="", stage="auth", tool="", user="")
		client = self.login()
		response = self.logs(client, target_name=TARGET, decision="denied")
		self.assertEqual(response.status_code, 200)
		rows = response.json["message"]["logs"]
		self.assertEqual(len(rows), 2)
		self.assertEqual(rows[0]["deny_reason"], "invalid_token")
		self.assertIsNone(rows[0]["tool"])
		self.assertIsNone(rows[0]["user"])
		self.assertEqual(rows[1]["deny_reason"], "write_off")

	def test_secret_fields_never_leave(self):
		_log()
		client = self.login()
		response = self.logs(client, target_name=TARGET)
		self.assertEqual(response.status_code, 200)
		text = response.get_data(as_text=True)
		for secret in ("gizli-oturum-ozeti", "deneme istemci", "0" * 64):
			self.assertNotIn(secret, text)

	def test_pages_are_bounded(self):
		_log()
		_log()
		client = self.login()
		response = self.logs(client, target_name=TARGET, page_length=1)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(len(response.json["message"]["logs"]), 1)
		self.assertIs(response.json["message"]["has_more"], True)
		defaults = self.logs(client, target_name=TARGET, start="", page_length="")
		self.assertEqual(defaults.status_code, 200)
		self.assertEqual((defaults.json["message"]["start"], defaults.json["message"]["page_length"]), (0, 20))
		for bad in (
			{"page_length": 0},
			{"page_length": 101},
			{"start": -1},
			{"page_length": "x"},
			{"decision": "other"},
			{"target_name": "x" * 141},
		):
			self.assertEqual(self.logs(client, **bad).status_code, 400, bad)
		unhashable = self.send(client, "GET", API + "list_ai_action_logs", body={"decision": ["allowed"]})
		self.assertEqual(unhashable.status_code, 400)

	def test_unknown_query_field_is_refused(self):
		client = self.login()
		self.assertEqual(self.logs(client, session_id="x").status_code, 400)

	def test_plain_user_cannot_read_the_log(self):
		client = self.login(PLAIN)
		self.assertEqual(self.logs(client).status_code, 403)
		self.assertEqual(self.logs(client, session_id="x").status_code, 403)
		response = self.send(client, "GET", "/api/resource/" + quote(LOG))
		self.assertEqual(response.status_code, 403)

	def test_guest_cannot_read_the_log(self):
		client = get_test_client(use_cookies=True)
		response = self.logs(client)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_post_is_refused(self):
		client = self.login()
		response = self.send(client, "POST", API + "list_ai_action_logs", body={})
		self.assertNotEqual(response.status_code, 200)
