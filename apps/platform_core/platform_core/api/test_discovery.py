# SPDX-License-Identifier: MIT
"""G-140 discovery endpoints over the Frappe request path.

The expected results come from requirement G-140 and `contracts/platform_core-discovery.openapi.yaml`:
no suggestion for a task the user may not do; a dismissed suggestion never returns;
a guest gets 403; only a System Manager reads the activation report.
"""

import json
import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client

from platform_core.shell.discovery_rules import MAX_SUGGESTIONS, normalize_rule

API = "/api/method/platform_core.api.discovery."
DOCTYPE = "PLT Discovery State"
PANEL = "discovery-panel@example.test"
MANAGER = "discovery-manager@example.test"
OTHER = "discovery-other@example.test"
RULE_ID = "test-write-a-note"
RULE = normalize_rule(
	{
		"id": RULE_ID,
		"app": "platform_core",
		"title": "Write a note",
		"description": "Notes keep the team informed.",
		"route": "/panel/note/new",
		"doctype": "Note",
		"ptype": "create",
		"condition": {"type": "no_records", "doctype": "Note"},
	}
)


class TestDiscoveryEndpoints(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		for email, user_type in ((PANEL, "Website User"), (MANAGER, "System User"), (OTHER, "System User")):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": user_type,
					"send_welcome_email": 0,
					"new_password": cls.password,
				}
			).insert()
			if user_type == "System User":
				user.add_roles("System Manager")
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"rule_id": RULE_ID})
		for email in (PANEL, MANAGER, OTHER):
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete(DOCTYPE, {"rule_id": RULE_ID})
		frappe.db.commit()
		rules = patch("platform_core.shell.discovery.declared_rules", return_value=[RULE])
		# The condition is fixed here. The right on the task is the real Frappe check.
		needed = patch("platform_core.shell.discovery._needed", return_value=True)
		self.declared = rules.start()
		self.needed = needed.start()
		self.addCleanup(rules.stop)
		self.addCleanup(needed.stop)

	def send(self, client, method, endpoint, *, body=None, query=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": API + endpoint, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		if query:
			kwargs["query_string"] = query
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()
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

	def suggestions(self, client):
		return self.send(client, "POST", "list_suggestions", body={})

	def ids(self, response):
		self.assertEqual(response.status_code, 200)
		return [suggestion["id"] for suggestion in response.json["message"]]

	# --- security gate pairs ---

	def test_list_suggestions_guest_denied(self):
		self.assertEqual(self.suggestions(self.anonymous()).status_code, 403)

	def test_list_suggestions_foreign_data_denied(self):
		"""Another user's dismissal stays theirs. The other user still gets the suggestion."""
		owner = self.login(MANAGER)
		self.assertEqual(
			self.send(owner, "POST", "dismiss_suggestion", body={"rule_id": RULE_ID}).status_code, 200
		)

		response = self.suggestions(self.login(OTHER))

		self.assertEqual(self.ids(response), [RULE_ID])
		self.assertNotIn(MANAGER, response.get_data(as_text=True))
		self.assertEqual(self.ids(self.suggestions(owner)), [])

	def test_no_suggestion_for_a_task_the_user_may_not_do(self):
		"""A panel user has no right to create a Note, so the Note task is not suggested."""
		self.assertEqual(self.ids(self.suggestions(self.login(PANEL))), [])
		self.needed.assert_not_called()

	def test_dismiss_suggestion_guest_denied(self):
		response = self.send(self.anonymous(), "POST", "dismiss_suggestion", body={"rule_id": RULE_ID})
		self.assertEqual(response.status_code, 403)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"rule_id": RULE_ID}))

	def test_dismiss_refuses_an_unknown_rule(self):
		response = self.send(
			self.login(MANAGER), "POST", "dismiss_suggestion", body={"rule_id": "no-such-rule"}
		)
		self.assertEqual(response.status_code, 417)

	def test_dismiss_suggestion_foreign_data_denied(self):
		"""A body naming another user is refused. The other user's suggestion stays open."""
		response = self.send(
			self.login(OTHER), "POST", "dismiss_suggestion", body={"rule_id": RULE_ID, "user": MANAGER}
		)
		self.assertEqual(response.status_code, 417)
		self.assertFalse(frappe.db.exists(DOCTYPE, {"rule_id": RULE_ID, "user": MANAGER}))
		self.assertEqual(self.ids(self.suggestions(self.login(MANAGER))), [RULE_ID])

	def test_get_activation_report_guest_denied(self):
		self.assertEqual(self.send(self.anonymous(), "GET", "get_activation_report").status_code, 403)

	def test_get_activation_report_foreign_data_denied(self):
		"""Counts of other users stay with the System Manager. A panel user gets 403."""
		self.suggestions(self.login(MANAGER))
		response = self.send(self.login(PANEL), "GET", "get_activation_report")
		self.assertEqual(response.status_code, 403)
		self.assertNotIn(RULE_ID, response.get_data(as_text=True))

	# --- behaviour ---

	def test_website_users_reach_the_user_endpoints(self):
		allowed = frappe.get_hooks("website_user_allowed_methods")
		for name in ("list_suggestions", "dismiss_suggestion"):
			self.assertIn(f"platform_core.api.discovery.{name}", allowed)
		self.assertNotIn("platform_core.api.discovery.get_activation_report", allowed)

	def test_suggests_a_needed_task_the_user_may_do(self):
		response = self.suggestions(self.login(MANAGER))
		self.assertEqual(self.ids(response), [RULE_ID])
		self.assertEqual(
			response.json["message"][0],
			{
				"id": RULE_ID,
				"app": "platform_core",
				"title": "Write a note",
				"description": "Notes keep the team informed.",
				"route": "/panel/note/new",
			},
		)
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, {"rule_id": RULE_ID, "user": MANAGER}, "impressions"), 1
		)

	def test_two_answers_on_one_day_count_one_impression(self):
		manager_client = self.login(MANAGER)
		self.suggestions(manager_client)
		self.suggestions(manager_client)
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, {"rule_id": RULE_ID, "user": MANAGER}, "impressions"), 1
		)

	def test_parallel_first_impression_and_dismissal(self):
		from concurrent.futures import ThreadPoolExecutor
		from threading import Barrier

		client = self.login(MANAGER)
		site = frappe.local.site
		barrier = Barrier(2)
		frappe.db.commit()

		def post(endpoint, body):
			environ = {"path": API + endpoint, "method": "POST", "json": body, "headers": {"Accept": "application/json"}}
			barrier.wait(timeout=15)
			return make_request(client.open, args=(), kwargs=environ, site=site).status_code

		with ThreadPoolExecutor(max_workers=2) as pool:
			show = pool.submit(post, "list_suggestions", {})
			dismiss = pool.submit(post, "dismiss_suggestion", {"rule_id": RULE_ID})
			self.assertEqual((show.result(), dismiss.result()), (200, 200))
		self.assertEqual(self.ids(self.suggestions(client)), [])

	def test_a_dismissed_suggestion_never_returns(self):
		manager_client = self.login(MANAGER)
		self.assertEqual(self.ids(self.suggestions(manager_client)), [RULE_ID])

		response = self.send(manager_client, "POST", "dismiss_suggestion", body={"rule_id": RULE_ID})

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"], {"rule_id": RULE_ID, "dismissed": True})
		self.assertEqual(self.ids(self.suggestions(manager_client)), [])

	def test_doing_the_task_counts_as_activation(self):
		manager_client = self.login(MANAGER)
		self.suggestions(manager_client)
		self.needed.return_value = False

		self.assertEqual(self.ids(self.suggestions(manager_client)), [])

		self.assertEqual(frappe.db.get_value(DOCTYPE, {"rule_id": RULE_ID, "user": MANAGER}, "completed"), 1)
		report = self.send(manager_client, "GET", "get_activation_report")
		self.assertEqual(report.status_code, 200)
		row = next(r for r in report.json["message"]["rules"] if r["rule_id"] == RULE_ID)
		self.assertEqual((row["shown"], row["completed"], row["activation_rate"]), (1, 1, 1.0))
		self.assertNotIn(MANAGER, report.get_data(as_text=True))

	def test_answer_holds_at_most_the_limit(self):
		rules = [{**RULE, "id": f"{RULE_ID}-{n}"} for n in range(MAX_SUGGESTIONS + 1)]
		self.declared.return_value = rules
		try:
			self.assertEqual(len(self.ids(self.suggestions(self.login(MANAGER)))), MAX_SUGGESTIONS)
		finally:
			frappe.db.delete(DOCTYPE, {"rule_id": ["like", f"{RULE_ID}-%"]})
			frappe.db.commit()
