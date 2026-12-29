# SPDX-License-Identifier: MIT
"""Shared setup and request helpers for the model gateway HTTP checks."""

import unittest
from time import time
from urllib.parse import quote
from uuid import uuid4

import frappe
from frappe.utils.password import set_encrypted_password

from platform_core.identity import helpers, step_up

# G-163: these methods call `step_up.require` before any other check.
STEP_UP_ENDPOINTS = ("purge_usage", "clear_api_credential", "save_connection")
# Sessions that carry a token instead of a cookie.
TOKEN_ACTORS = {"oauth", "api_key", "manager_key"}



class ModelHTTPSupport:
	"""Mixin for `platform_core.api.test_model.TestModelHTTP`."""

	@classmethod
	def setUpClass(cls):
		if cls.fixture is None:
			raise unittest.SkipTest("Run the disposable Frappe HTTP fixture")
		from platform_core.model_gateway.tests.contract_validation import GatewayContract

		cls.gateway_contract = GatewayContract()

	def setUp(self):
		self.fixture["provider_payloads"].clear()
		for api in (self.fixture["first_api"], self.fixture["second_api"]):
			frappe.cache.delete(self._cooldown_key(api))
			frappe.db.delete("PLT AI Usage Log", {"api": api})
		# Connection form endpoints count requests per user. Each test starts with fresh counters.
		frappe.cache.delete_keys("rl:platform_core.model_gateway.connections.")
		frappe.db.commit()
		self.fixture["provider_status"]["/first/api/chat"] = 429
		# The password form opens a session without a Keycloak sign-in. Most tests here check other rules,
		# so every cookie session gets a fresh `admin` sign-in. The step-up tests below change it.
		for actor in self.fixture["sessions"]:
			self._record_sign_in(actor)

	def _record_sign_in(self, actor, *, acr=helpers.ADMIN_ACR, age=0):
		"""Write the values that the Keycloak callback stores (`sign_in.py`) into the actor's session."""
		if actor in TOKEN_ACTORS:
			return
		sid = self.fixture["sessions"][actor].cookies.get("sid")
		session = frappe.cache.hget("session", sid) if sid and sid != "Guest" else None
		if not session:
			return
		for key in ("keycloak_acr", "keycloak_auth_time"):
			session["data"].pop(key, None)
		if acr is not None:
			session["data"].update(keycloak_acr=acr, keycloak_auth_time=int(time()) - age)
		frappe.cache.hset("session", sid, session)

	def _cooldown_key(self, api):
		return frappe.cache.make_key(f"model_gateway:cooldown:{api}")

	def request(self, actor, method, path, **kwargs):
		session = self.fixture["sessions"][actor]
		if actor in {"oauth", "api_key", "manager_key"}:
			session.cookies.clear()
		response = session.request(
			method, self.fixture["base"] + path, timeout=15, allow_redirects=False, **kwargs
		)
		if path in self.gateway_contract.spec["paths"]:
			self.gateway_contract.validate_response(path, method, response.status_code, response.json())
		return response

	def resource(self, doctype, name=""):
		path = "/api/resource/" + quote(doctype, safe="")
		if name:
			path += "/" + quote(name, safe="")
		return path

	def complete(self, actor, route=None, *, limit=12, headers=None):
		return self.request(
			actor,
			"POST",
			"/api/method/platform_core.api.model.complete",
			headers=headers,
			json={
				"route": route or self.fixture["route"],
				"messages": [{"role": "user", "content": "fixture message for failover"}],
				"limit": limit,
			},
		)

	def _test_api_request(self, actor, headers=None):
		return self.request(
			actor,
			"POST",
			"/api/method/platform_core.api.model.test_api",
			headers=headers,
			json={"api": self.fixture["second_api"], "model": self.fixture["model"]},
		)

	def _usage_rows(self):
		frappe.db.rollback()
		return frappe.get_all("PLT AI Usage Log", filters={"api": self.fixture["second_api"]}, fields=["*"])

	def _assert_reauthentication_required(self, response):
		self.assertEqual(response.status_code, 403, response.text[:300])
		body = response.json()
		self.assertEqual(body["error"], step_up.ERROR_CODE)
		self.assertEqual(body["exc_type"], "ReauthenticationRequired")
		self.assertIn("prompt=login", body["reauthentication_url"])
		self.assertIn(f"acr_values={helpers.ADMIN_ACR}", body["reauthentication_url"])

	def _disabled_credential(self, api_name):
		frappe.db.set_value("PLT AI API", api_name, "enabled", 0)
		set_encrypted_password("PLT AI API", api_name, self.fixture["credential"], "api_key")
		frappe.db.commit()

	def _maintenance(self, actor, endpoint, payload):
		return self.request(actor, "POST", f"/api/method/platform_core.api.model.{endpoint}", json=payload)

	def _assert_d6_access(self, operation, request, *, allowed=("manager", "system_manager")):
		for actor in self.D6_ACTORS:
			with self.subTest(operation=operation, actor=actor):
				response = request(actor)
				print(f"D6 {operation} {actor} {response.status_code}", flush=True)
				expected = 200 if actor in allowed else 403
				self.assertEqual(response.status_code, expected, response.json().get("exc_type"))
				if expected == 403:
					self.assertEqual(response.json().get("exc_type"), "PermissionError")

	def _connection_payload(self, provider="ollama", fields=None):
		return {
			"provider": provider,
			"account_name": f"HTTP connection account {uuid4().hex[:8]}",
			"api_name": f"HTTP connection {uuid4().hex[:8]}",
			"fields": {"base_url": self.fixture["provider_url"]} if fields is None else fields,
		}

	def _probe_log(self):
		self.assertEqual(self._test_api_request("manager").status_code, 200)
		frappe.db.rollback()
		return frappe.db.get_value(
			"PLT AI Usage Log", {"api": self.fixture["second_api"]}, "name", order_by="attempted_at desc"
		)

	def _delete_activity_log(self, name):
		frappe.db.delete("Activity Log", {"name": name})
		frappe.db.commit()

	def _restore_fields(self, doctype, name, fields):
		frappe.db.set_value(doctype, name, fields)
		frappe.db.commit()

	def delete_provider(self, name):
		response = self.request("manager", "DELETE", self.resource("PLT AI Provider", name))
		self.assertEqual(response.status_code, 202)
