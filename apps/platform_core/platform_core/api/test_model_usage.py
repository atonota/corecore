# SPDX-License-Identifier: MIT
"""Model gateway HTTP checks for routing, usage records, budgets and provider failures."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from hashlib import sha256
from threading import Event
from time import time
from types import SimpleNamespace
from unittest.mock import patch

import frappe
import requests
from frappe.installer import update_site_config
from frappe.utils import add_days, now_datetime

from platform_core.model_gateway import adapters, plan_quota, policy, responses_auth


class ModelHTTPUsageCases:
	"""Mixin for `platform_core.api.test_model.TestModelHTTP`."""

	def test_usage_log_reference_is_indexed_by_conversation_digest(self):
		from platform_core.model_gateway.api import audit_references

		self.enterContext(
			patch("platform_core.model_gateway.trace_storage.trace_url", return_value=frappe.conf.redis_cache)
		)
		# A made-up value shaped like a credential. A client may send one by mistake.
		raw = "fsat_" + "x1" * 20
		response = self.complete(
			"authorized", self.fixture["role_route"], headers={"Mcp-Conversation-Id": raw}
		)
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		rows = self._usage_rows()
		self.assertEqual(len(rows), 1)
		self.assertIn(rows[0].session_id, audit_references(sha256(raw.encode()).hexdigest(), "PLT AI Usage Log"))
		self.assertNotIn(raw, json.dumps(rows, default=str))

	def test_usage_log_has_no_session_without_the_conversation_header(self):
		response = self.complete("authorized", self.fixture["role_route"])
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual([row.session_id for row in self._usage_rows()], [None])

	def test_api_test_has_no_session_even_with_the_conversation_header(self):
		response = self._test_api_request("manager", headers={"Mcp-Conversation-Id": "conversation-1"})
		self.assertEqual(response.status_code, 200)
		self.assertEqual([row.session_id for row in self._usage_rows()], [None])

	def test_route_falls_back_to_another_account_and_api(self):
		count = len(self.fixture["attempts"])
		route = self.fixture["route"]
		response = self.complete("manager")
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json()["message"]["api"], self.fixture["second_api"])
		self.assertEqual(self.fixture["attempts"][count:], ["/first/api/chat", "/second/api/chat"])
		usage = self.request(
			"manager",
			"GET",
			self.resource("PLT AI Usage Log"),
			params={"filters": json.dumps({"route": route}), "fields": '["*"]'},
		)
		self.assertEqual(usage.status_code, 200)
		records = usage.json()["data"]
		self.assertEqual(len(records), 2)
		self.assertNotIn("fixture message for failover", usage.text)
		attempts = {(record["api"], record["account"]) for record in records}
		expected = {
			(self.fixture["first_api"], self.fixture["first_account"]),
			(self.fixture["second_api"], self.fixture["second_account"]),
		}
		self.assertEqual(attempts, expected)

	def test_authentication_failure_is_recorded_and_skipped(self):
		api = self.fixture["first_api"]
		count = len(self.fixture["attempts"])
		self.fixture["provider_status"]["/first/api/chat"] = 401
		try:
			failed_over = self.complete("manager")
			self.assertEqual(failed_over.status_code, 200)
			doc = self.request("manager", "GET", self.resource("PLT AI API", api)).json()["data"]
			self.assertEqual(doc["health_status"], "auth_failed")
			second = self.complete("manager")
			self.assertEqual(second.status_code, 200)
			self.assertEqual(
				self.fixture["attempts"][count:],
				[
					"/first/api/chat",
					"/second/api/chat",
					"/second/api/chat",
				],
			)
		finally:
			frappe.db.rollback()
			frappe.db.set_value("PLT AI API", api, "health_status", "healthy", update_modified=False)
			frappe.db.commit()

	def test_provider_forbidden_does_not_disable_connection(self):
		api = self.fixture["first_api"]
		count = len(self.fixture["attempts"])
		self.fixture["provider_status"]["/first/api/chat"] = 403
		self.assertEqual(self.complete("manager").json()["message"]["api"], self.fixture["second_api"])
		document = self.request("manager", "GET", self.resource("PLT AI API", api)).json()["data"]
		self.assertNotEqual(document["health_status"], "auth_failed")
		self.fixture["provider_status"]["/first/api/chat"] = 200
		self.assertEqual(self.complete("manager").json()["message"]["api"], api)
		self.assertEqual(
			self.fixture["attempts"][count:],
			[
				"/first/api/chat",
				"/second/api/chat",
				"/first/api/chat",
			],
		)

	def test_expired_cooldown_allows_candidate_again(self):
		api = self.fixture["first_api"]
		key = self._cooldown_key(api)
		count = len(self.fixture["attempts"])
		self.fixture["provider_status"]["/first/api/chat"] = 200
		frappe.cache.set(key, time() + 60, ex=60)
		self.assertEqual(self.complete("manager").json()["message"]["api"], self.fixture["second_api"])
		frappe.cache.set(key, time() - 1, ex=60)
		self.assertEqual(self.complete("manager").json()["message"]["api"], api)
		self.assertEqual(self.fixture["attempts"][count:], ["/second/api/chat", "/first/api/chat"])

	def test_locked_account_rejects_probe_without_dispatch(self):
		key = frappe.cache.make_key("model_gateway:account:" + self.fixture["second_account"])
		count = len(self.fixture["attempts"])
		with frappe.cache.lock(key, timeout=30, blocking=False):
			response = self._test_api_request("manager")
		self.assertEqual(response.status_code, 429)
		self.assertEqual(response.json()["message"]["error"], "gateway_busy")
		self.assertEqual(len(self.fixture["attempts"]), count)

	def test_external_policy_masks_without_per_message_approval(self):
		base = "https://provider.example.test"
		route = SimpleNamespace(name="fixture-route", data_policy="masked")
		identifiers = (
			"111 111 111 11",
			"1023456789",
			"TR33 0006 1005 1978 6457 8413 26",
			"4111 1111 1111 1111",
			"+90 200 000 00 00",
			"fixture@example.test",
		)
		message = " | ".join((*identifiers, "Order 12345678901234567890"))
		inbound = policy.Request([{"role": "user", "content": message}], [], None, 12)
		with patch.dict(frappe.conf, {"model_gateway_endpoints": {base: "external"}}):
			outbound = policy.outbound(base, "", route, inbound)
		adapters.complete(
			adapters.Endpoint(
				"fixture-api",
				"ollama",
				self.fixture["provider_url"],
				kind="local",
				addresses=("127.0.0.1",),
			),
			"fixture-model",
			outbound.messages,
			outbound.limit,
			tools=outbound.tools,
			schema=outbound.schema,
		)
		self.assertEqual(len(self.fixture["provider_payloads"]), 1)
		wire_payload = self.fixture["provider_payloads"][0].decode()
		self.assertEqual(wire_payload.count("[REDACTED]"), len(identifiers))
		for identifier in identifiers:
			self.assertTrue(identifier not in wire_payload)
		self.assertIn("Order 12345678901234567890", wire_payload)
		self.assertEqual(inbound.messages[0]["content"], message)

	def test_outbound_rejects_unsafe_endpoint_configurations(self):
		route = SimpleNamespace(name="fixture-route", data_policy="masked")
		request = policy.Request([{"role": "user", "content": "Fixture"}], [], None, 12)
		base = "https://provider.example.test"
		oauth_url = "https://oauth.example.test"
		cases = (
			(base, "", {}),
			("http://provider.example.test", "", {"http://provider.example.test": "external"}),
			(base, oauth_url, {base: "external", oauth_url: "local"}),
		)
		for url, token_url, settings in cases:
			with self.subTest(url=url, token_url=token_url):
				with patch.dict(frappe.conf, {"model_gateway_endpoints": settings}):
					with self.assertRaises(policy.Denied) as failure:
						policy.outbound(url, token_url, route, request)
				self.assertEqual(
					(failure.exception.status, failure.exception.code), (503, "endpoint_unavailable")
				)

	def test_manager_can_reconcile_a_stale_pending_reservation(self):
		log = self._probe_log()
		frappe.db.set_value(
			"PLT AI Usage Log",
			log,
			{
				"result": "pending",
				"attempted_at": add_days(now_datetime(), -1),
				"reservation_known": 1,
				"reserved_cost": "0.125",
			},
		)
		frappe.db.commit()
		response = self._maintenance("manager", "reconcile_stale_pending", {})
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual(response.json()["message"], {"closed": 1, "targets": [log]})
		frappe.db.rollback()
		record = frappe.get_doc("PLT AI Usage Log", log)
		self.assertEqual(
			(record.result, record.failure_code, record.reserved_cost), ("unknown", "pending_recovery", 0.125)
		)

	def test_second_api_quota_stops_attempt_before_provider_call(self):
		self.assertEqual(self._test_api_request("manager").status_code, 200)
		response = self.request(
			"manager",
			"PUT",
			self.resource("PLT AI API", self.fixture["second_api"]),
			json={"requests_per_minute": 1},
		)
		self.assertEqual(response.status_code, 200)
		count = len(self.fixture["attempts"])
		self.assertEqual(self._test_api_request("manager").status_code, 429)
		self.assertEqual(len(self.fixture["attempts"]), count)
		self.assertEqual(
			self.request(
				"manager",
				"PUT",
				self.resource("PLT AI API", self.fixture["second_api"]),
				json={"requests_per_minute": 0},
			).status_code,
			200,
		)

	def test_manager_can_resolve_an_unknown_attempt(self):
		log = self._probe_log()
		frappe.db.set_value("PLT AI Usage Log", log, {"result": "unknown", "cost_known": 0})
		frappe.db.commit()
		note = "Verified using a fixture invoice."
		request = {"log": log, "cost": "0.125000001", "currency": "USD", "note": note}
		for changes, error in (
			({"cost": 0.125}, "invalid_cost"),
			({"cost": "1e-3"}, "invalid_cost"),
			({"cost": "0.0000000001"}, "invalid_cost"),
			({"currency": "usd"}, "invalid_currency"),
			({"currency": "EUR"}, "currency_mismatch"),
		):
			with self.subTest(error=error, changes=changes):
				response = self._maintenance("manager", "resolve_usage", {**request, **changes})
				self.assertEqual(response.status_code, 400)
				self.assertEqual(response.json()["message"]["error"], error)
		response = self._maintenance("manager", "resolve_usage", request)
		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		self.assertEqual(
			response.json()["message"],
			{"name": log, "result": "resolved", "cost": "0.125000001", "currency": "USD"},
		)
		frappe.db.rollback()
		record = frappe.get_doc("PLT AI Usage Log", log)
		self.assertEqual(record.result, "resolved")
		self.assertEqual(record.cost_known, 1)
		self.assertEqual(str(record.cost), "0.125000001")
		self.assertEqual(record.resolved_by, self.fixture["users"]["manager"])
		self.assertTrue(record.resolved_at)
		self.assertEqual(record.resolution_note, note)
		self.assertEqual(record.previous_result, "unknown")

	def test_zero_budget_stops_probe_before_provider_call(self):
		api = self.resource("PLT AI API", self.fixture["second_api"])
		account = self.resource("PLT AI Account", self.fixture["second_account"])
		self.addCleanup(
			self._restore_fields,
			"PLT AI Account",
			self.fixture["second_account"],
			{
				"has_monthly_budget": 0,
				"monthly_budget": 0,
			},
		)
		self.assertEqual(
			self.request("manager", "PUT", api, json={"requests_per_minute": 0}).status_code, 200
		)
		self.assertEqual(
			self.request(
				"manager",
				"PUT",
				account,
				json={"has_monthly_budget": 1, "monthly_budget": 0},
			).status_code,
			200,
		)
		count = len(self.fixture["attempts"])
		self.assertEqual(self._test_api_request("manager").status_code, 503)
		self.assertEqual(len(self.fixture["attempts"]), count)

	def test_output_limit_that_cannot_fit_is_rejected_before_reservation(self):
		count = len(self.fixture["attempts"])
		response = self.complete("manager", self.fixture["role_route"], limit=4096)
		self.assertEqual(response.status_code, 400)
		self.assertEqual(response.json()["message"]["error"], "output_limit_exceeds_deadline")
		self.assertEqual(len(self.fixture["attempts"]), count)
		frappe.db.rollback()
		self.assertEqual(frappe.db.count("PLT AI Usage Log", {"api": self.fixture["second_api"]}), 0)

	def test_successful_model_call_records_actor_and_measured_cost(self):
		model = self.fixture["model"]
		prices = {"prices_known": 1, "input_price": 1000, "output_price": 2000}
		original = frappe.db.get_value("PLT AI Model", model, list(prices), as_dict=True)
		self.addCleanup(self._restore_fields, "PLT AI Model", model, original)
		self._restore_fields("PLT AI Model", model, prices)

		response = self.complete("manager", self.fixture["role_route"])

		self.assertEqual(response.status_code, 200)
		frappe.db.rollback()
		logs = frappe.get_all("PLT AI Usage Log", filters={"api": self.fixture["second_api"]}, fields=["*"])
		self.assertEqual(len(logs), 1)
		log = logs[0]
		self.assertEqual(log.user, self.fixture["users"]["manager"])
		self.assertEqual((log.model, log.route, log.result), (model, self.fixture["role_route"], "success"))
		self.assertEqual((log.input_tokens, log.output_tokens), (4, 3))
		self.assertEqual((log.cost_known, log.currency), (1, "USD"))
		self.assertEqual(Decimal(str(log.cost)), Decimal("0.01"))

	def test_responses_bearer_key_answer_is_logged_against_the_quota(self):
		# CC-P372-A on a real site: Flow sends the user key as a bearer value to <base>/responses.
		# The trial site opens the endpoint with JSON true and sets the key's user aside for Flow.
		for setting, trial_value in (
			(responses_auth.SETTING, True),
			(responses_auth.USERS_SETTING, [self.fixture["users"]["manager"]]),
		):
			previous = frappe.conf.get(setting)
			update_site_config(setting, trial_value)
			self.addCleanup(update_site_config, setting, "None" if previous is None else previous)
		month = plan_quota._month_start(now_datetime())
		before = plan_quota.month_usage(month)
		key = self.fixture["sessions"]["manager_key"].headers["Authorization"].partition(" ")[2]

		# A new client without cookies, as Flow's server sends it. Host names the test site.
		flow = requests.Session()
		flow.trust_env = False
		self.addCleanup(flow.close)
		response = flow.post(
			self.fixture["base"] + responses_auth.ENDPOINT + "/responses",
			json={"model": self.fixture["role_route"], "input": "Fixture question", "max_output_tokens": 12},
			headers={"Host": frappe.local.site, "Authorization": f"Bearer {key}"},
			timeout=15,
		)

		self.assertEqual(response.status_code, 200, response.json().get("exc_type"))
		body = response.json()
		self.assertEqual((body["object"], body["status"]), ("response", "completed"))
		self.assertEqual(body["output_text"], "Fixture reply")
		self.assertEqual(body["usage"]["total_tokens"], 7)
		frappe.db.rollback()
		[log] = self._usage_rows()
		self.assertEqual(log.user, self.fixture["users"]["manager"])
		self.assertEqual((log.route, log.result), (self.fixture["role_route"], "success"))
		self.assertEqual((log.input_tokens, log.output_tokens), (4, 3))
		# The plan quota counts the logged call: one more message and its seven tokens.
		after = plan_quota.month_usage(month)
		self.assertEqual(after["messages"], before["messages"] + 1)
		self.assertEqual(after["tokens"], before["tokens"] + 7)

	def _complete_concurrently(self, *, budget, expected_second_status):
		account = self.fixture["second_account"]
		model = self.fixture["model"]
		self.addCleanup(
			self._restore_fields,
			"PLT AI Account",
			account,
			{"has_monthly_budget": 0, "monthly_budget": 0},
		)
		self.addCleanup(
			self._restore_fields,
			"PLT AI Model",
			model,
			{"prices_known": 0, "input_price": 0, "output_price": 0},
		)
		frappe.db.set_value("PLT AI Account", account, {"has_monthly_budget": 1, "monthly_budget": budget})
		frappe.db.set_value(
			"PLT AI Model", model, {"prices_known": 1, "input_price": 0, "output_price": 1000}
		)
		frappe.db.commit()

		first_dispatched, release_first, second_dispatched = Event(), Event(), Event()

		def gate(path):
			if path != "/second/api/chat":
				return
			if first_dispatched.is_set():
				second_dispatched.set()
			else:
				first_dispatched.set()
				release_first.wait(8)

		server = self.fixture["provider_server"]
		server.provider_gate = gate
		try:
			with ThreadPoolExecutor(2) as pool:
				first = pool.submit(self.complete, "manager", self.fixture["role_route"])
				try:
					self.assertTrue(first_dispatched.wait(5), "First request never reached the provider")
					second = pool.submit(self.complete, "authorized", self.fixture["role_route"])
					second_response = second.result(timeout=5)
					self.assertEqual(second_response.status_code, expected_second_status)
					self.assertEqual(second_dispatched.is_set(), expected_second_status == 200)
					if expected_second_status == 503:
						self.assertEqual(second_response.json()["message"]["error"], "provider_unavailable")
				finally:
					release_first.set()
				self.assertEqual(first.result(timeout=5).status_code, 200)
		finally:
			server.provider_gate = None

	def test_same_account_can_dispatch_two_concurrent_calls_with_sufficient_budget(self):
		# Each 12-token reservation costs USD 0.012 at USD 1000 per million output tokens.
		self._complete_concurrently(budget=0.024, expected_second_status=200)

	def test_same_account_rejects_second_concurrent_call_when_budget_is_reserved(self):
		self._complete_concurrently(budget=0.012, expected_second_status=503)
