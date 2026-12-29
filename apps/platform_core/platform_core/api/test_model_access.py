# SPDX-License-Identifier: MIT
"""Model gateway HTTP checks for roles, credentials, sign-in strength and D-6 access."""

import json
from uuid import uuid4

import frappe
from frappe.utils import add_days, now_datetime
from frappe.utils.password import get_decrypted_password

from platform_core.api.test_model_support import STEP_UP_ENDPOINTS
from platform_core.identity import helpers, step_up
from platform_core.model_gateway import gateway, policy


class ModelHTTPAccessCases:
	"""Mixin for `platform_core.api.test_model.TestModelHTTP`."""

	def test_usage_summary_manager_reads_local_totals(self):
		self.assertEqual(self.complete("manager").status_code, 200)
		response = self._maintenance("manager", "usage_summary", {})
		self.assertEqual(response.status_code, 200)
		summary = response.json()["message"]
		self.assertGreater(sum(row["requests"] for row in summary["team"]), 0)
		self.assertTrue(summary["users"])
		self.assertTrue(summary["accounts"])

	def test_usage_summary_respects_manager_account_permissions(self):
		self.assertEqual(self.complete("manager").status_code, 200)
		user = self.fixture["users"]["manager"]
		permission = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "PLT AI Account",
				"for_value": self.fixture["first_account"],
				"apply_to_all_doctypes": 1,
			}
		).insert()
		frappe.db.commit()
		try:
			response = self._maintenance("manager", "usage_summary", {})
			self.assertEqual(response.status_code, 200)
			summary = response.json()["message"]
			self.assertEqual({row["account"] for row in summary["accounts"]}, {self.fixture["first_account"]})
			self.assertEqual(sum(row["requests"] for row in summary["team"]), 1)
		finally:
			frappe.delete_doc("User Permission", permission.name)
			frappe.clear_cache(user=user)
			frappe.db.commit()

	def test_usage_summary_denies_a_hidden_cost_field(self):
		setting = frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocField",
				"doc_type": "PLT AI Usage Log",
				"field_name": "cost",
				"property": "permlevel",
				"property_type": "Int",
				"value": "1",
			}
		).insert()
		frappe.clear_cache(doctype="PLT AI Usage Log")
		frappe.db.commit()
		try:
			response = self._maintenance("manager", "usage_summary", {})
			self.assertEqual(response.status_code, 403)
			self.assertNotIn("team", response.json())
		finally:
			frappe.delete_doc("Property Setter", setting.name)
			frappe.clear_cache(doctype="PLT AI Usage Log")
			frappe.db.commit()

	def test_non_manager_desk_user_receives_native_permission_error(self):
		response = self._test_api_request("authorized")
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.json().get("exc_type"), "PermissionError")

	def test_regular_user_cannot_list_or_read_provider_credentials(self):
		for name in ("", self.fixture["credential_api"]):
			with self.subTest(detail=bool(name)):
				response = self.request("regular", "GET", self.resource("PLT AI API", name))
				self.assertEqual(response.status_code, 403)

	def test_manager_can_read_api_without_getting_secret(self):
		name = self.fixture["credential_api"]
		detail = self.request("manager", "GET", self.resource("PLT AI API", name))
		self.assertEqual(detail.status_code, 200)
		self.assertEqual(detail.json()["data"]["name"], name)
		self.assertNotIn("api_key", detail.json()["data"])
		listing = self.request(
			"manager",
			"GET",
			self.resource("PLT AI API"),
			params={"fields": json.dumps(["name", "api_key"]), "filters": json.dumps({"name": name})},
		)
		self.assertEqual(listing.status_code, 200)
		self.assertNotIn("api_key", listing.json()["data"][0])
		document = self.request(
			"manager",
			"GET",
			"/api/method/frappe.client.get",
			params={"doctype": "PLT AI API", "name": name},
		)
		self.assertEqual(document.status_code, 200)
		self.assertEqual(document.json()["message"]["name"], name)
		self.assertNotIn("api_key", document.json()["message"])
		for response in (detail, listing, document):
			self.assertTrue(self.fixture["credential"] not in response.text)

	def test_manager_can_test_one_api(self):
		count = len(self.fixture["attempts"])
		response = self._test_api_request("manager")
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json()["message"]["api"], self.fixture["second_api"])
		self.assertEqual(self.fixture["attempts"][count:], ["/second/api/chat"])

	def test_route_rejects_native_oauth_bearer_after_authentication(self):
		identity = self.request("oauth", "GET", "/api/method/frappe.auth.get_logged_user")
		self.assertEqual(identity.status_code, 200)
		self.assertEqual(identity.json()["message"], self.fixture["users"]["manager"])
		count = len(self.fixture["attempts"])
		for response in (self.complete("oauth"), self._test_api_request("oauth")):
			self.assertEqual(response.status_code, 401)
			self.assertEqual(response.json()["message"]["error"], "authentication_required")
		self.assertEqual(len(self.fixture["attempts"]), count)

	def test_manager_operations_reject_native_api_key(self):
		identity = self.request("manager_key", "GET", "/api/method/frappe.auth.get_logged_user")
		self.assertEqual(identity.status_code, 200)
		self.assertEqual(identity.json()["message"], self.fixture["users"]["manager"])
		checks = {
			"test_api": {"api": self.fixture["second_api"], "model": self.fixture["model"]},
			"resolve_usage": {"log": "missing-fixture-log", "cost": "0", "currency": "USD"},
			"purge_usage": {"dry_run": True},
			"clear_api_credential": {"api": self.fixture["clearable_api"]},
			"provider_catalog": {},
			"save_connection": self._connection_payload(),
			"check_connection": {"api": self.fixture["second_api"]},
		}
		for endpoint, payload in checks.items():
			with self.subTest(endpoint=endpoint):
				response = self._maintenance("manager_key", endpoint, payload)
				if endpoint in STEP_UP_ENDPOINTS:
					# A token carries no sign-in time, so the step-up check stops it first (G-163).
					self._assert_reauthentication_required(response)
				else:
					self.assertEqual(response.status_code, 401)
					self.assertEqual(response.json()["message"]["error"], "authentication_required")

	def test_token_request_needs_reauthentication_for_sensitive_operations(self):
		api_name = self.fixture["d6_clearable_api"]
		self._disabled_credential(api_name)
		log = self._probe_log()
		frappe.db.set_value("PLT AI Usage Log", log, "attempted_at", add_days(now_datetime(), -366))
		frappe.db.commit()
		payloads = {
			"purge_usage": {"dry_run": True},
			"clear_api_credential": {"api": api_name},
			"save_connection": self._connection_payload(),
		}
		for actor in ("manager_key", "oauth"):
			for endpoint, payload in payloads.items():
				with self.subTest(actor=actor, endpoint=endpoint):
					self._assert_reauthentication_required(self._maintenance(actor, endpoint, payload))
		frappe.db.rollback()
		self.assertEqual(
			get_decrypted_password("PLT AI API", api_name, "api_key", raise_exception=False),
			self.fixture["credential"],
		)
		self.assertTrue(frappe.db.exists("PLT AI Usage Log", log))
		self.assertFalse(
			frappe.db.exists("PLT AI API", {"api_name": payloads["save_connection"]["api_name"]})
		)

	def test_sensitive_operations_need_a_fresh_strong_sign_in(self):
		api_name = self.fixture["d6_clearable_api"]
		max_age = step_up.SENSITIVE_OPERATIONS["platform_core.api.model.purge_usage"].max_age
		sign_ins = {
			"password only": {"acr": None},
			"employee level": {"acr": helpers.EMPLOYEE_ACR},
			"older than the limit": {"age": max_age + step_up.CLOCK_LEEWAY + 60},
		}
		for case, sign_in in sign_ins.items():
			self._disabled_credential(api_name)
			self._record_sign_in("system_manager", **sign_in)
			for endpoint, payload in (
				("purge_usage", {"dry_run": True}),
				("clear_api_credential", {"api": api_name}),
				("save_connection", self._connection_payload()),
			):
				with self.subTest(sign_in=case, endpoint=endpoint):
					self._assert_reauthentication_required(
						self._maintenance("system_manager", endpoint, payload)
					)
			frappe.db.rollback()
			self.assertEqual(
				get_decrypted_password("PLT AI API", api_name, "api_key", raise_exception=False),
				self.fixture["credential"],
			)

	def test_system_manager_with_fresh_sign_in_purges_and_clears(self):
		self._record_sign_in("system_manager")
		api_name = self.fixture["d6_clearable_api"]
		self._disabled_credential(api_name)
		cleared = self._maintenance("system_manager", "clear_api_credential", {"api": api_name})
		self.assertEqual(cleared.status_code, 200, cleared.text[:300])
		frappe.db.rollback()
		self.assertFalse(get_decrypted_password("PLT AI API", api_name, "api_key", raise_exception=False))
		log = self._probe_log()
		frappe.db.set_value(
			"PLT AI Usage Log", log, {"attempted_at": add_days(now_datetime(), -366), "result": "success"}
		)
		frappe.db.commit()
		preview = self._maintenance("system_manager", "purge_usage", {"dry_run": True})
		self.assertEqual(preview.status_code, 200, preview.text[:300])
		self.assertEqual(preview.json()["message"]["targets"], [log])
		purged = self._maintenance(
			"system_manager",
			"purge_usage",
			{"dry_run": False, "preview_token": preview.json()["message"]["preview_token"]},
		)
		self.assertEqual(purged.status_code, 200, purged.text[:300])
		self.assertEqual(purged.json()["message"]["deleted"], 1)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("PLT AI Usage Log", log))
		audit = frappe.db.exists(
			"Activity Log",
			{"subject": "Model gateway usage logs purged", "user": self.fixture["users"]["system_manager"]},
		)
		if audit:
			self.addCleanup(self._delete_activity_log, audit)

	def test_ordinary_user_with_matching_role_can_complete(self):
		count = len(self.fixture["attempts"])
		response = self.complete("authorized", self.fixture["role_route"])
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual(response.json()["message"]["api"], self.fixture["second_api"])
		self.assertEqual(self.fixture["attempts"][count:], ["/second/api/chat"])

	def test_native_api_key_authenticates_model_completion(self):
		count = len(self.fixture["attempts"])
		response = self.complete("api_key", self.fixture["role_route"])
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual(response.json()["message"]["api"], self.fixture["second_api"])
		self.assertEqual(self.fixture["attempts"][count:], ["/second/api/chat"])

	def test_system_manager_cannot_read_api_password(self):
		response = self.request(
			"system_manager",
			"POST",
			"/api/method/frappe.client.get_password",
			json={"doctype": "PLT AI API", "name": self.fixture["credential_api"], "fieldname": "api_key"},
		)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn(self.fixture["credential"], response.text)

	def test_desk_save_preserves_hidden_credentials(self):
		name = self.fixture["editable_api"]
		for enabled in (0, 1):
			with self.subTest(enabled=enabled):
				loaded = self.request(
					"manager",
					"GET",
					"/api/method/frappe.desk.form.load.getdoc",
					params={"doctype": "PLT AI API", "name": name},
				)
				self.assertEqual(loaded.status_code, 200)
				document = next(row for row in loaded.json()["docs"] if row["name"] == name)
				self.assertNotIn("api_key", document)
				document.update(enabled=enabled, priority=10 + enabled)
				saved = self.request(
					"manager",
					"POST",
					"/api/method/frappe.desk.form.save.savedocs",
					json={"doc": json.dumps(document), "action": "Save"},
				)
				self.assertEqual(saved.status_code, 200, saved.json().get("exc_type"))
				self.assertNotIn(self.fixture["credential"], saved.text)
				frappe.db.rollback()
				actual = get_decrypted_password("PLT AI API", name, "api_key", raise_exception=False)
				self.assertTrue(actual == self.fixture["credential"])

	def test_only_ai_manager_can_change_route_data_policy(self):
		route = self.resource("PLT AI Route", self.fixture["role_route"])
		denied = self.request("system_manager", "PUT", route, json={"data_policy": "masked"})
		self.assertEqual(denied.status_code, 403, denied.json().get("exc_type"))
		allowed = self.request("manager", "PUT", route, json={"data_policy": "masked"})
		self.assertEqual(allowed.status_code, 200, allowed.json().get("exc_type"))
		self.assertEqual(allowed.json()["data"]["data_policy"], "masked")
		restored = self.request("manager", "PUT", route, json={"data_policy": "local_only"})
		self.assertEqual(restored.status_code, 200, restored.json().get("exc_type"))

	def test_d6_fixture_identities(self):
		users = self.fixture["users"]
		actor_types = {
			"desk_no_gateway_role": "System User",
			"regular": "Website User",
			"manager": "System User",
			"system_manager": "System User",
		}
		for actor, user_type in actor_types.items():
			with self.subTest(actor=actor):
				self.assertEqual(frappe.db.get_value("User", users[actor], "user_type"), user_type)
		route_role = frappe.db.get_value("PLT AI Route", self.fixture["role_route"], "required_role")
		desk_roles = set(frappe.get_roles(users["desk_no_gateway_role"]))
		self.assertTrue(desk_roles.isdisjoint({route_role, "PLT AI Manager", "System Manager"}))
		self.assertIn("PLT AI Manager", frappe.get_roles(users["manager"]))
		self.assertNotIn("System Manager", frappe.get_roles(users["manager"]))
		self.assertIn("System Manager", frappe.get_roles(users["system_manager"]))

	def test_d6_complete(self):
		self._assert_d6_access("complete", lambda actor: self.complete(actor, self.fixture["role_route"]))

	def test_d6_test_api(self):
		self._assert_d6_access("test_api", self._test_api_request)

	def test_d6_resolve_usage(self):
		def request(actor):
			log = self._probe_log()
			frappe.db.set_value("PLT AI Usage Log", log, {"result": "unknown", "cost_known": 0})
			frappe.db.commit()
			return self._maintenance(actor, "resolve_usage", {"log": log, "cost": "0.125", "currency": "USD"})

		self._assert_d6_access("resolve_usage", request)

	def test_d6_reconcile_stale_pending(self):
		def request(actor):
			log = self._probe_log()
			frappe.db.set_value(
				"PLT AI Usage Log", log, {"result": "pending", "attempted_at": add_days(now_datetime(), -1)}
			)
			frappe.db.commit()
			return self._maintenance(actor, "reconcile_stale_pending", {})

		self._assert_d6_access("reconcile_stale_pending", request)

	def test_d6_purge_preview(self):
		self._assert_d6_access(
			"purge_usage_preview",
			lambda actor: self._maintenance(actor, "purge_usage", {"dry_run": True}),
			allowed=("system_manager",),
		)

	def test_d6_purge_execute(self):
		log = self._probe_log()
		frappe.db.set_value("PLT AI Usage Log", log, "attempted_at", add_days(now_datetime(), -366))
		frappe.db.commit()
		preview = self._maintenance("system_manager", "purge_usage", {"dry_run": True}).json()["message"]
		self.assertEqual(preview["targets"], [log])
		self._assert_d6_access(
			"purge_usage_execute",
			lambda actor: self._maintenance(
				actor, "purge_usage", {"dry_run": False, "preview_token": preview["preview_token"]}
			),
			allowed=("system_manager",),
		)
		frappe.db.rollback()
		audit = frappe.db.exists(
			"Activity Log",
			{"subject": "Model gateway usage logs purged", "user": self.fixture["users"]["system_manager"]},
		)
		if audit:
			self.addCleanup(self._delete_activity_log, audit)

	def test_d6_clear_api_credential(self):
		api_name = self.fixture["d6_clearable_api"]

		def request(actor):
			self._disabled_credential(api_name)
			return self._maintenance(actor, "clear_api_credential", {"api": api_name})

		self._assert_d6_access("clear_api_credential", request)

	def test_purge_rejects_an_ai_manager_for_preview_and_execution(self):
		for dry_run in (True, False):
			with self.subTest(dry_run=dry_run):
				response = self._maintenance("manager", "purge_usage", {"dry_run": dry_run})
				self.assertEqual(response.status_code, 403)
				self.assertEqual(response.json().get("exc_type"), "PermissionError")

	def test_background_user_can_complete_and_guest_cannot(self):
		route = self.fixture["role_route"]
		messages = [{"role": "user", "content": "Background fixture"}]
		count = len(self.fixture["attempts"])
		current_user = frappe.session.user
		try:
			frappe.set_user(self.fixture["users"]["authorized"])
			completion = gateway.complete(route, messages, [], None, 12)
			self.assertEqual(completion["api"], self.fixture["second_api"])
			frappe.set_user("Guest")
			with self.assertRaises(policy.Denied):
				gateway.complete(route, messages, [], None, 12)
		finally:
			frappe.set_user(current_user)
		self.assertEqual(self.fixture["attempts"][count:], ["/second/api/chat"])

	def test_manager_can_explicitly_clear_disabled_credential(self):
		name = self.fixture["clearable_api"]
		denied = self._maintenance("manager", "clear_api_credential", {"api": name})
		self.assertEqual(denied.status_code, 417)
		self.assertEqual(
			self.request(
				"manager", "PUT", self.resource("PLT AI API", name), json={"enabled": 0}
			).status_code,
			200,
		)
		cleared = self._maintenance("manager", "clear_api_credential", {"api": name})
		self.assertEqual(cleared.status_code, 200)
		self.assertNotIn(self.fixture["credential"], cleared.text)
		frappe.db.rollback()
		self.assertFalse(get_decrypted_password("PLT AI API", name, "api_key", raise_exception=False))
		comment = frappe.db.get_value(
			"Comment",
			{
				"reference_doctype": "PLT AI API",
				"reference_name": name,
				"comment_type": "Info",
				"owner": self.fixture["users"]["manager"],
			},
			"content",
			order_by="creation desc",
		)
		self.assertTrue(comment)
		self.assertNotIn(self.fixture["credential"], comment)

	def test_tenant_manager_can_create_multiple_providers(self):
		resource = self.resource("PLT AI Provider")
		names = []
		for adapter in ("openai", "ollama"):
			response = self.request(
				"manager",
				"POST",
				resource,
				json={"provider_name": f"HTTP fixture {uuid4().hex}", "adapter": adapter, "enabled": 0},
			)
			self.assertEqual(response.status_code, 200)
			names.append(response.json()["data"]["name"])
			self.addCleanup(self.delete_provider, names[-1])
		self.assertNotEqual(*names)
