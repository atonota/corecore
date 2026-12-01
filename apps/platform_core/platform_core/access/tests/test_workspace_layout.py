"""G-97: the “Tenant Admin” role hides and orders the shared workspaces of its site (AJA-2960).

Decision: AJA-2633, document “karar”. Frappe 16 lets only a “Workspace Manager” write a shared
`Workspace` record, and the role does not get that role. The three endpoints write the site's own
layer instead: the `Custom Workspace` record of a standard workspace. The record of the
application never changes.

Frappe skips its own check in test mode (`disable_saving_as_public`). Every test here turns that
skip off, so a refusal of the real site shows in the test too.
"""

import json
from unittest.mock import patch
from urllib.parse import quote

import frappe
from frappe.desk.doctype.custom_workspace.custom_workspace import upsert_settings_customization
from frappe.desk.doctype.workspace import workspace as frappe_workspace
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.utils.password import update_password

from platform_core.access import tenant_admin, workspace_layout
from platform_core.access.tests.base import PASSWORD

API = "/api/method/platform_core.api.customization."
BOOTSTRAP = "/api/method/platform_core.api.shell.get_bootstrap"
HOLDER = "wl.yonetici@example.test"
ASSISTANT = "wl.yardimci@example.test"
ASSISTANT_ROLE = "Tenant Admin Assistant"
# Two pages an application installed: shared and standard. They sort after every real page.
FIRST = "WL Birinci Alan"
SECOND = "WL Ikinci Alan"
FIRST_ORDER = 9001.0
SECOND_ORDER = 9002.0
# A shared page the operator made on the site: not standard.
SITE_PAGE = "WL Site Alani"
PRIVATE_PAGE = "WL Ozel Alan"
PAGES = (FIRST, SECOND, SITE_PAGE, PRIVATE_PAGE)
ENDPOINTS = ("list_workspaces", "set_workspace_layout", "reset_workspace_layout")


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


def _page(name: str, *, public: int = 1, standard: int = 0, order: float = 9000.0) -> None:
	frappe.get_doc(
		doctype="Workspace",
		label=name,
		title=name,
		public=public,
		for_user="" if public else "Administrator",
		module="Setup",
		content="[]",
		sequence_id=order,
	).insert(ignore_permissions=True)
	if standard:
		# Written past the document: in developer mode a save of a standard page writes a file
		# to the application folder.
		frappe.db.set_value("Workspace", name, "standard", 1, update_modified=False)


class TestWorkspaceLayout(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.site = frappe.local.site
		frappe.set_user("Administrator")
		tenant_admin.ensure_permissions()
		if not frappe.db.exists("Role", ASSISTANT_ROLE):
			frappe.get_doc(doctype="Role", role_name=ASSISTANT_ROLE, desk_access=0).insert()
		_user(HOLDER, [tenant_admin.ROLE])
		_user(ASSISTANT, [ASSISTANT_ROLE])
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	@staticmethod
	def clean():
		for name in PAGES:
			if frappe.db.exists("Custom Workspace", name):
				# Through the document, so Frappe empties its own cache of the layer.
				frappe.delete_doc("Custom Workspace", name, ignore_permissions=True, force=True)
		frappe.db.delete("Workspace", {"name": ("in", PAGES)})
		for child in ("Has Role", "Workspace Link"):
			frappe.db.delete(child, {"parenttype": "Workspace", "parent": ("in", PAGES)})
		frappe.clear_cache()

	def setUp(self):
		super().setUp()
		for target, attribute in (
			# The test site runs in developer mode. Only the developer mode test turns it on here.
			(tenant_admin, "developer_mode"),
			# Frappe's check of a shared page runs as it does on a real site.
			(frappe_workspace, "disable_saving_as_public"),
		):
			patcher = patch.object(target, attribute, return_value=False)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.set_user("Administrator")
		self.clean()
		_page(FIRST, standard=1, order=FIRST_ORDER)
		_page(SECOND, standard=1, order=SECOND_ORDER)
		_page(SITE_PAGE)
		_page(PRIVATE_PAGE, public=0)
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		self.clean()
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		super().tearDown()

	# --- request helpers ---

	def send(self, client, method: str, path: str, *, body=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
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

	def call(self, client, endpoint: str, **params):
		if endpoint == "list_workspaces":
			return self.send(client, "GET", API + endpoint)
		return self.send(client, "POST", API + endpoint, body=params)

	def set_layout(self, client, workspace: str, **values):
		return self.call(client, "set_workspace_layout", workspace=workspace, **values)

	def rows(self, client) -> dict:
		response = self.call(client, "list_workspaces")
		self.assertEqual(response.status_code, 200, response.json)
		return {row["name"]: row for row in response.json["message"]["workspaces"]}

	def shell_pages(self, client) -> list[str]:
		"""The test pages in the shell response, in the order the shell shows them."""
		response = self.send(client, "GET", BOOTSTRAP)
		self.assertEqual(response.status_code, 200, response.json)
		return [row["name"] for row in response.json["message"]["workspaces"] if row["name"] in PAGES]

	def layer(self, workspace: str = FIRST):
		return frappe.db.get_value(
			"Custom Workspace",
			workspace,
			["visibility", "override_sequence", "sequence_id"],
			as_dict=True,
		)

	def page_state(self, workspace: str = FIRST):
		return frappe.db.get_value(
			"Workspace", workspace, ["modified", "is_hidden", "sequence_id"], as_dict=True
		)

	# --- wiring ---

	def test_endpoints_are_on_the_website_user_list(self):
		allowed = frappe.get_hooks("website_user_allowed_methods")
		for endpoint in ENDPOINTS:
			self.assertIn("platform_core.api.customization." + endpoint, allowed)

	def test_generic_ai_writes_of_the_layer_are_closed(self):
		self.assertIn("Custom Workspace", frappe.get_hooks("ai_write_closed_doctypes"))

	# --- the finding: Frappe refuses the holder on a real site ---

	def test_frappe_refuses_a_shared_workspace_write_of_the_holder(self):
		frappe.set_user(HOLDER)
		doc = frappe.get_doc("Workspace", SITE_PAGE)
		doc.is_hidden = 1
		with self.assertRaises(frappe.ValidationError) as refusal:
			# Without the permission check, so the refusal is Frappe's own role check.
			doc.save(ignore_permissions=True)
		self.assertIn("Workspace Manager", str(refusal.exception))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Workspace", SITE_PAGE, "is_hidden"), 0)

	# --- acceptance 1: hide ---

	def test_holder_hides_a_standard_shared_workspace(self):
		client = self.login()
		self.assertIn(FIRST, self.shell_pages(client))
		response = self.set_layout(client, FIRST, hidden=1)
		self.assertEqual(response.status_code, 200, response.json)
		self.assertEqual(response.json["message"]["name"], FIRST)
		self.assertEqual(response.json["message"]["hidden"], 1)
		self.assertNotIn(FIRST, self.shell_pages(client))
		self.assertIn(SECOND, self.shell_pages(client))
		self.assertEqual(self.rows(client)[FIRST]["hidden"], 1)
		self.assertEqual(self.layer().visibility, "Hidden")
		# The order was not sent, so the page keeps the order of the application.
		self.assertEqual(self.layer().override_sequence, 0)
		response = self.set_layout(client, FIRST, hidden=0)
		self.assertEqual(response.status_code, 200, response.json)
		self.assertIn(FIRST, self.shell_pages(client))
		self.assertEqual(self.rows(client)[FIRST]["hidden"], 0)

	# --- acceptance 2: order ---

	def test_holder_changes_the_order_of_a_standard_shared_workspace(self):
		client = self.login()
		pages = self.shell_pages(client)
		self.assertLess(pages.index(FIRST), pages.index(SECOND))
		response = self.set_layout(client, FIRST, sequence_id=SECOND_ORDER + 1)
		self.assertEqual(response.status_code, 200, response.json)
		self.assertEqual(response.json["message"]["sequence_id"], SECOND_ORDER + 1)
		pages = self.shell_pages(client)
		self.assertLess(pages.index(SECOND), pages.index(FIRST))
		rows = self.rows(client)
		self.assertEqual(rows[FIRST]["sequence_id"], SECOND_ORDER + 1)
		self.assertLess(list(rows).index(SECOND), list(rows).index(FIRST))
		# The hidden flag was not sent, so the page keeps the value of the application.
		self.assertEqual(self.layer().visibility, "Inherit")

	def test_list_gives_every_shared_workspace_and_no_private_one(self):
		rows = self.rows(self.login())
		self.assertEqual(
			rows[FIRST],
			{
				"name": FIRST,
				"title": FIRST,
				"module": "Setup",
				"hidden": 0,
				"sequence_id": FIRST_ORDER,
				"locked": 0,
			},
		)
		self.assertEqual(rows[SITE_PAGE]["locked"], 1)
		self.assertNotIn(PRIVATE_PAGE, rows)

	def test_input_is_checked(self):
		client = self.login()
		cases = {
			"nothing": {},
			"hidden text": {"hidden": "evet"},
			"hidden 2": {"hidden": 2},
			"order text": {"sequence_id": "ilk"},
			"order flag": {"sequence_id": True},
			"order below zero": {"sequence_id": -1},
		}
		for case, values in cases.items():
			with self.subTest(case=case):
				response = self.set_layout(client, FIRST, **values)
				self.assertEqual(response.status_code, 417, response.json)
		self.assertEqual(self.set_layout(client, "WL Olmayan Alan", hidden=1).status_code, 404)
		self.assertEqual(self.call(client, "reset_workspace_layout", workspace="WL Olmayan").status_code, 404)
		self.assertIsNone(self.layer())

	def test_order_too_large_for_a_number_is_refused(self):
		# Python reads a long whole number as it is. It does not fit in a decimal number.
		client = self.login()
		response = self.set_layout(client, FIRST, sequence_id=10**400)
		self.assertEqual(response.status_code, 417, response.json)
		# The request parser may turn the long number into a decimal one. A call from server
		# code sends the whole number itself.
		frappe.set_user(HOLDER)
		with self.assertRaises(frappe.ValidationError):
			workspace_layout.set_workspace_layout(FIRST, sequence_id=10**400)
		self.assertIsNone(self.layer())

	# --- acceptance 3: reset ---

	def test_reset_brings_back_the_application_values_and_keeps_the_record(self):
		client = self.login()
		self.assertEqual(self.set_layout(client, FIRST, hidden=1, sequence_id=9100).status_code, 200)
		response = self.call(client, "reset_workspace_layout", workspace=FIRST)
		self.assertEqual(response.status_code, 200, response.json)
		self.assertEqual(response.json["message"]["hidden"], 0)
		self.assertEqual(response.json["message"]["sequence_id"], FIRST_ORDER)
		row = self.rows(client)[FIRST]
		self.assertEqual((row["hidden"], row["sequence_id"]), (0, FIRST_ORDER))
		pages = self.shell_pages(client)
		self.assertLess(pages.index(FIRST), pages.index(SECOND))
		# The record stays: the operator may keep content or roles in it.
		self.assertEqual((self.layer().visibility, self.layer().override_sequence), ("Inherit", 0))

	def test_reset_of_a_page_without_a_record_writes_nothing(self):
		response = self.call(self.login(), "reset_workspace_layout", workspace=FIRST)
		self.assertEqual(response.status_code, 200, response.json)
		self.assertIsNone(self.layer())

	# --- acceptance 4 and 5: locked pages ---

	def test_shared_workspace_that_is_not_standard_gets_403(self):
		client = self.login()
		response = self.set_layout(client, SITE_PAGE, hidden=1)
		self.assertEqual(response.status_code, 403, response.json)
		response = self.call(client, "reset_workspace_layout", workspace=SITE_PAGE)
		self.assertEqual(response.status_code, 403, response.json)
		self.assertIsNone(self.layer(SITE_PAGE))
		self.assertIn(SITE_PAGE, self.shell_pages(client))

	def test_private_workspace_gets_403(self):
		# Standard too, so the refusal is the one for a page that is not shared.
		frappe.db.set_value("Workspace", PRIVATE_PAGE, "standard", 1)
		client = self.login()
		response = self.set_layout(client, PRIVATE_PAGE, hidden=1)
		self.assertEqual(response.status_code, 403, response.json)
		response = self.call(client, "reset_workspace_layout", workspace=PRIVATE_PAGE)
		self.assertEqual(response.status_code, 403, response.json)
		self.assertIsNone(self.layer(PRIVATE_PAGE))

	# --- acceptance 6: the assistant role ---

	def test_assistant_is_refused_on_all_three_endpoints(self):
		client = self.login(ASSISTANT)
		self.assertEqual(self.call(client, "list_workspaces").status_code, 403)
		response = self.set_layout(client, FIRST, hidden=1, sequence_id=9100)
		self.assertEqual(response.status_code, 403, response.json)
		response = self.call(client, "reset_workspace_layout", workspace=FIRST)
		self.assertEqual(response.status_code, 403, response.json)
		self.assertIsNone(self.layer())

	# --- acceptance 7: the generic REST path of the layer ---

	def test_holder_does_not_write_the_layer_through_rest(self):
		client = self.login()
		path = "/api/resource/" + quote("Custom Workspace")
		body = {"workspace": SECOND, "visibility": "Hidden", "added_roles": [{"role": "Guest"}]}
		self.assertEqual(self.send(client, "POST", path, body=body).status_code, 403)
		self.assertIsNone(self.layer(SECOND))
		self.assertEqual(self.set_layout(client, FIRST, hidden=1).status_code, 200)
		record = path + "/" + quote(FIRST)
		response = self.send(client, "PUT", record, body={"visibility": "Visible", "icon": "star"})
		self.assertEqual(response.status_code, 403, response.json)
		self.assertEqual(self.send(client, "DELETE", record).status_code, 403)
		self.assertEqual(self.layer().visibility, "Hidden")
		self.assertIsNone(frappe.db.get_value("Custom Workspace", FIRST, "icon"))

	# --- acceptance 8: developer mode ---

	def test_endpoints_refuse_a_write_in_developer_mode(self):
		client = self.login()
		self.assertEqual(self.set_layout(client, FIRST, hidden=1).status_code, 200)
		with patch.object(tenant_admin, "developer_mode", return_value=True):
			response = self.set_layout(client, FIRST, hidden=0, sequence_id=9100)
			self.assertEqual(response.status_code, 403, response.json)
			response = self.call(client, "reset_workspace_layout", workspace=FIRST)
			self.assertEqual(response.status_code, 403, response.json)
		layer = self.layer()
		self.assertEqual((layer.visibility, layer.override_sequence), ("Hidden", 0))

	# --- acceptance 9: the record of the application ---

	def test_workspace_record_of_the_application_does_not_change(self):
		before = {name: self.page_state(name) for name in (FIRST, SECOND)}
		client = self.login()
		self.assertEqual(self.set_layout(client, FIRST, hidden=1, sequence_id=9100).status_code, 200)
		self.assertEqual(self.set_layout(client, SECOND, sequence_id=9050.5).status_code, 200)
		self.assertEqual(self.call(client, "reset_workspace_layout", workspace=FIRST).status_code, 200)
		for name, state in before.items():
			with self.subTest(workspace=name):
				self.assertEqual(self.page_state(name), state)

	# --- acceptance 10: icon, colour, content and roles ---

	def test_endpoints_keep_icon_colour_content_and_roles_of_the_layer(self):
		# The operator's own settings of the same record.
		upsert_settings_customization(FIRST, icon="star", indicator_color="red", roles=["Accounts User"])
		content = '[{"id": "wl", "type": "header", "data": {"text": "WL", "col": 12}}]'
		frappe.db.set_value("Custom Workspace", FIRST, {"content": content, "widgets": "{}"})

		def kept() -> dict:
			doc = frappe.get_doc("Custom Workspace", FIRST)
			return {
				"icon": doc.icon,
				"indicator_color": doc.indicator_color,
				"content": doc.content,
				"widgets": doc.widgets,
				"added_roles": [row.role for row in doc.added_roles],
				"removed_roles": [row.role for row in doc.removed_roles],
			}

		before = kept()
		self.assertEqual(before["added_roles"], ["Accounts User"])
		page = frappe.db.get_value("Workspace", FIRST, ["icon", "indicator_color", "content"], as_dict=True)
		client = self.login()
		self.assertEqual(self.set_layout(client, FIRST, hidden=1, sequence_id=9100).status_code, 200)
		self.assertEqual(kept(), before)
		self.assertEqual(self.call(client, "reset_workspace_layout", workspace=FIRST).status_code, 200)
		self.assertEqual(kept(), before)
		self.assertEqual(
			frappe.db.get_value("Workspace", FIRST, ["icon", "indicator_color", "content"], as_dict=True),
			page,
		)
		self.assertEqual(frappe.get_all("Has Role", {"parenttype": "Workspace", "parent": FIRST}), [])
