"""G-70 saved list view endpoints over the Frappe request path.

Each user reads and changes only their own views. A guest gets 403.
A DocType the user cannot read gets 403. Filter and sort fields must be list fields.
The expected results come from requirement G-70 and `contracts/platform_core-list-view.openapi.yaml`.
"""

import json
import secrets

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

API = "/api/method/platform_core.api.list_view."
DOCTYPE = "PLT Saved List View"
LISTED = "List View Test Ticket"
CLOSED = "List View Test Closed"
ROLE = "List View Test Reader"
OWNER = "list-view-owner@example.test"
OTHER = "list-view-other@example.test"


def make_doctype(name, permissions):
	if frappe.db.exists("DocType", name):
		return
	frappe.get_doc(
		{
			"doctype": "DocType",
			"name": name,
			"module": "Shell",
			"custom": 1,
			"title_field": "subject",
			"fields": [
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject"},
				{
					"fieldname": "status",
					"fieldtype": "Select",
					"label": "Status",
					"options": "Open\nClosed",
					"in_list_view": 1,
					"in_standard_filter": 1,
				},
				{"fieldname": "amount", "fieldtype": "Currency", "label": "Amount", "in_list_view": 1},
				{"fieldname": "notes", "fieldtype": "Small Text", "label": "Notes"},
			],
			"permissions": permissions,
		}
	).insert(ignore_permissions=True)


class TestListViewEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		if not frappe.db.exists("Role", ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0}).insert(
				ignore_permissions=True
			)
		make_doctype(LISTED, [{"role": ROLE, "read": 1}])
		make_doctype(CLOSED, [{"role": "System Manager", "read": 1}])
		for email in (OWNER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True, ignore_permissions=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": "Website User",
					"send_welcome_email": 0,
					"roles": [{"role": ROLE}],
					"new_password": cls.password,
				}
			).insert(ignore_permissions=True)
		frappe.db.delete(DOCTYPE, {"reference_doctype": ("in", (LISTED, CLOSED))})
		frappe.db.commit()
		frappe.clear_cache()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"reference_doctype": ("in", (LISTED, CLOSED))})
		for email in (OWNER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True, ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"reference_doctype": ("in", (LISTED, CLOSED))})
		frappe.db.commit()

	def send(self, client, method, endpoint, *, body=None, query=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": API + endpoint, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		if query:
			kwargs["query_string"] = query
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

	def anonymous(self):
		return get_test_client(use_cookies=False)

	def view(self, label="Open tickets", **query):
		return {"label": label, "query": query}

	def save(self, client, view=None, *, doctype=LISTED, **extra):
		body = {"doctype": doctype, "view": view or self.view(filter="status", value="Open"), **extra}
		return self.send(client, "POST", "save_saved_view", body=body)

	def remove(self, client, view_id, *, doctype=LISTED):
		return self.send(client, "POST", "save_saved_view", body={"doctype": doctype, "delete": view_id})

	def read(self, client, doctype=LISTED):
		return self.send(client, "GET", "get_saved_views", query={"doctype": doctype})

	def views(self, response):
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
		return response.json["message"]["views"]

	# --- security gate pairs ---

	def test_get_saved_views_guest_denied(self):
		self.assertEqual(self.read(self.anonymous()).status_code, 403)

	def test_get_saved_views_foreign_data_denied(self):
		"""The other user cannot see the owner's views. They read their own empty list."""
		self.views(self.save(self.login(OWNER), self.view(label="Secret view")))

		response = self.read(self.login(OTHER))

		self.assertEqual(self.views(response), [])
		self.assertNotIn("Secret view", response.get_data(as_text=True))

	def test_save_saved_view_guest_denied(self):
		self.assertEqual(self.save(self.anonymous()).status_code, 403)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"reference_doctype": LISTED}))

	def test_save_saved_view_foreign_data_denied(self):
		"""Another user can neither name the owner, nor change or delete the owner's view."""
		owner = self.login(OWNER)
		view_id = self.views(self.save(owner))[0]["id"]
		other = self.login(OTHER)

		self.assertEqual(self.save(other, user=OWNER).status_code, 417)
		changed = self.save(other, {"id": view_id, **self.view(label="Taken over")})
		self.assertEqual(changed.status_code, 404)
		self.assertEqual(self.remove(other, view_id).status_code, 404)

		self.assertEqual([saved["label"] for saved in self.views(self.read(owner))], ["Open tickets"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, view_id, "user"), OWNER)

	# --- behaviour ---

	def test_website_users_reach_the_list_view_endpoints(self):
		"""Panel users are Website Users. Both endpoints must be on their method allow list."""
		allowed = frappe.get_hooks("website_user_allowed_methods")
		for name in ("get_saved_views", "save_saved_view"):
			self.assertIn(f"platform_core.api.list_view.{name}", allowed)

	def test_a_doctype_the_user_cannot_read_gets_403(self):
		owner = self.login(OWNER)
		self.assertEqual(self.read(owner, CLOSED).status_code, 403)
		self.assertEqual(self.save(owner, doctype=CLOSED).status_code, 403)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"reference_doctype": CLOSED}))

	def test_a_saved_view_is_stored_and_read_back(self):
		owner = self.login(OWNER)
		saved = self.views(
			self.save(
				owner,
				self.view(search="printer", sort="amount", direction="desc", filter="status", value="Open"),
			)
		)

		self.assertEqual(len(saved), 1)
		self.assertTrue(saved[0]["id"])
		self.assertEqual(
			saved[0]["query"],
			{"search": "printer", "sort": "amount", "direction": "desc", "filter": "status", "value": "Open"},
		)
		self.assertEqual(self.views(self.read(owner)), saved)
		self.assertEqual(frappe.db.get_value(DOCTYPE, saved[0]["id"], "user"), OWNER)

	def test_a_view_is_renamed_and_deleted_by_its_owner(self):
		owner = self.login(OWNER)
		view_id = self.views(self.save(owner))[0]["id"]

		renamed = self.views(self.save(owner, {"id": view_id, **self.view(label="Renamed", sort="amount")}))
		self.assertEqual([(saved["id"], saved["label"]) for saved in renamed], [(view_id, "Renamed")])

		self.assertEqual(self.views(self.remove(owner, view_id)), [])
		self.assertFalse(frappe.db.exists(DOCTYPE, view_id))

	def test_fields_that_are_not_list_fields_are_refused(self):
		owner = self.login(OWNER)
		for view in (
			self.view(sort="notes"),
			self.view(filter="amount", value="5"),
			self.view(filter="notes", value="x"),
			self.view(filter="status", value="Unknown"),
		):
			with self.subTest(view=view):
				self.assertEqual(self.save(owner, view).status_code, 417)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"reference_doctype": LISTED}))

	def test_views_are_kept_per_doctype(self):
		owner = self.login(OWNER)
		self.views(self.save(owner))
		frappe.db.set_value(DOCTYPE, {"user": OWNER}, "reference_doctype", CLOSED)
		self.assertEqual(self.views(self.read(owner)), [])

	def test_deleting_the_user_deletes_their_views(self):
		self.views(self.save(self.login(OTHER)))
		self.assertTrue(frappe.db.exists(DOCTYPE, {"user": OTHER}))
		frappe.delete_doc("User", OTHER, force=True, ignore_permissions=True)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"user": OTHER}))
		frappe.db.rollback()
