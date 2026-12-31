# SPDX-License-Identifier: MIT
"""CC-P372: Flow calls the gateway through one Responses endpoint.

Flow is the agent tool that comes from inside Frappe. Its model can point to a custom address.
The tests call the product's HTTP function `platform_core.api.model.responses`, as Frappe does.
The request then runs the real route check, quota, masking and usage log steps of the gateway.
The test site is "cc-p372.test". Only storage, locks and the model provider are fakes here.
No request leaves the process. Fake key values are not real secrets.
"""

import base64
import importlib
import json
import tempfile
import unittest
from contextlib import ExitStack, suppress
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock, patch

import frappe
from platform_core.api import model as model_http
from platform_core.model_gateway import (
	adapters,
	api,
	gateway,
	ledger,
	plan_quota,
	policy,
	providers,
	responses_auth,
	responses_bridge,
	responses_format,
	spending_limit,
)
from platform_core.model_gateway.policy import Denied
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

SITE = "cc-p372.test"
FLOW_USER = "flow.agent@cc-p372.test"
# A user whose key the site has not set aside for Flow.
OTHER_USER = "other.user@cc-p372.test"
ROUTE = "flow-assistant"
ROLE = "Flow Assistant User"
BASE_URL = "https://model.cc-p372.test/v1"
FAKE_ADAPTER = "cc_p372_fake"
# A Frappe user key pair of the test site. The provider key is never part of a Flow request.
USER_KEYS = {
	"fixture-flow-key": ("fixture-flow-secret", FLOW_USER),
	"fixture-other-key": ("fixture-other-secret", OTHER_USER),
}
PATH = responses_auth.ENDPOINT + "/responses"
# The contract names the dotted method. The client appends /responses to it.
CONTRACT_PATH = responses_auth.ENDPOINT
# The registered auth hook that runs the bearer key check. hooks.py stays as reviewed.
AUTH_HOOK = "platform_core.ai.oauth.authenticate_request"


def run_auth_hook():
	"""Run the auth hook as Frappe does: by its dotted name from hooks.py."""
	frappe.get_attr(AUTH_HOOK)()


class FakeProvider(providers.ModelProvider):
	"""Fake model provider of the test site. It answers without any network call."""

	capabilities = frozenset({providers.TEXT, providers.TOOLS, providers.JSON_SCHEMA})
	sent: ClassVar[list] = []
	# True when the fake provider stops at the output limit, as finish_reason=length does.
	truncated: ClassVar[bool] = False

	def send(self, model, request, **options):
		type(self).sent.append(request)
		return {"text": "Fixture moons: three.", "input": 21, "output": 6, "truncated": type(self).truncated}

	def to_result(self, model, raw):
		return providers.ModelResult(
			api=self.endpoint.api,
			model=model,
			text=raw["text"],
			input_tokens=raw["input"],
			output_tokens=raw["output"],
			truncated=raw["truncated"],
		)


class FakeLedger:
	"""Usage log of the test site. Each attempt opens a pending row and closes it."""

	def __init__(self):
		self.rows = {}

	def begin(self, route, api, account, provider, model, **fields):
		name = f"usage-{len(self.rows) + 1}"
		self.rows[name] = {
			"route": route,
			"api": api.name,
			"user": frappe.session.user,
			"result": "pending",
			"tokens": fields["tokens"],
		}
		return name

	def is_pending(self, name):
		return self.rows[name]["result"] == "pending"

	def finish(self, name, model, outcome, duration, usage, **fields):
		self.rows[name].update(result=outcome, usage=usage)


class FakePlanQuota:
	"""Monthly plan quota of the test site, counted in tokens."""

	def __init__(self, monthly_tokens):
		self.remaining = monthly_tokens

	def reserve(self, tokens):
		if tokens > self.remaining:
			raise Denied(429, "quota_exceeded")
		self.remaining -= tokens


class FakeDatabase:
	def __init__(self, users):
		self.users = users
		self.transaction_writes = 0
		self.rollbacks = 0

	def get_value(self, doctype, name, field=None, *args, **kwargs):
		if doctype == "User" and field == "enabled":
			return 1 if name in self.users else None
		return None

	def get_singles_dict(self, doctype, *args, **kwargs):
		return {}

	def get_default(self, key, *args, **kwargs):
		return None

	def commit(self, *args, **kwargs):
		pass

	def rollback(self, *args, **kwargs):
		self.rollbacks += 1


def fake_validate_api_key_secret(api_key, api_secret, frappe_authorization_source=None):
	"""Mirror of `frappe.auth.validate_api_key_secret` on the fake user store."""
	secret, user = USER_KEYS.get(api_key, (None, None))
	if not api_secret or secret != api_secret:
		raise frappe.AuthenticationError
	frappe.local.session = frappe._dict(user=user, sid=user)


class FlowResponsesSite:
	"""One isolated test site with a Flow route, a plan quota and a fake provider."""

	def __init__(self, monthly_tokens=100_000):
		self.ledger = FakeLedger()
		self.quota = FakePlanQuota(monthly_tokens)
		self.db = FakeDatabase({FLOW_USER, OTHER_USER})
		self.route = SimpleNamespace(
			name=ROUTE,
			enabled=1,
			required_role=ROLE,
			data_policy="masked",
			selection_mode="priority",
			required_capabilities=None,
			targets=[SimpleNamespace(api="fixture-api", model="fixture-model")],
			task="completion",
		)
		account = SimpleNamespace(name="fixture-account", enabled=1, has_monthly_budget=0, currency="USD")
		api = SimpleNamespace(
			name="fixture-api",
			account=account.name,
			modified="fixture-version",
			enabled=1,
			base_url=BASE_URL,
			auth_type="none",
			oauth_client_id="",
			priority=1,
			weight=1,
			health_status="healthy",
			requests_per_minute=0,
			tokens_per_minute=0,
		)
		provider = SimpleNamespace(name="fixture-provider", enabled=1, adapter=FAKE_ADAPTER, default_url="")
		model = SimpleNamespace(
			name="fixture-model",
			model_id="fixture-model-id",
			enabled=1,
			context_size=256,
			prices_known=0,
			capabilities=json.dumps(sorted(FakeProvider.capabilities)),
			speech_locales=None,
			output_tokens_per_second=30,
			cost_currency="USD",
		)
		self.target = gateway.Target(api, account, provider, model)
		self.rows = {"PLT AI Account": account, "PLT AI API": api, "User": SimpleNamespace(enabled=1)}
		# Users whose own User record they may read. The endpoint checks this right explicitly.
		self.readable_users = {FLOW_USER, OTHER_USER}
		self.permission_checks = []

	def has_permission(self, doctype, ptype="read", doc=None, user=None, *args, **kwargs):
		self.permission_checks.append((doctype, ptype, doc, user))
		return doctype == "User" and ptype == "read" and doc == user and user in self.readable_users

	def get_doc(self, doctype, name=None, *args, **kwargs):
		if doctype == "PLT AI Route" and name == ROUTE:
			return self.route
		raise frappe.DoesNotExistError

	def __enter__(self):
		FakeProvider.sent = []
		FakeProvider.truncated = False
		cache = Mock()
		cache.get.return_value = None
		cache.make_key.side_effect = lambda key: key
		cache.lock.return_value.acquire.return_value = True
		self.stack = ExitStack()
		for owner, attribute, replacement in (
			(frappe, "get_doc", self.get_doc),
			(frappe, "has_permission", self.has_permission),
			(frappe, "get_roles", lambda *args: [ROLE] if frappe.session.user == FLOW_USER else []),
			(frappe, "get_hooks", lambda *args, **kwargs: []),
			# Frappe resolves a hook by name only for an installed app.
			(frappe, "get_installed_apps", lambda *args, **kwargs: ["frappe", "platform_core"]),
			(frappe, "_", lambda text, *args, **kwargs: text),
			(frappe, "cache", cache),
			(gateway, "_route_targets", lambda items: [self.target]),
			(gateway, "_target", lambda api, model: self.target),
			(gateway, "lock_row", lambda doctype, name, fields: self.rows[doctype]),
			(ledger, "price", lambda *args: None),
			(ledger, "remaining", lambda account: None),
			(ledger, "api_quota", lambda api, tokens: True),
			(ledger, "site_quota", lambda user: True),
			(ledger, "begin", self.ledger.begin),
			(ledger, "is_pending", self.ledger.is_pending),
			(ledger, "finish", self.ledger.finish),
			(plan_quota, "applies", lambda: True),
			(plan_quota, "reserve", self.quota.reserve),
			(spending_limit, "for_current_site", lambda: Mock(applies=Mock(return_value=False))),
			(responses_auth, "validate_api_key_secret", fake_validate_api_key_secret),
		):
			self.stack.enter_context(patch.object(owner, attribute, replacement))
		self.stack.enter_context(patch.dict(providers.BUILT_IN, {FAKE_ADAPTER: FakeProvider}))
		site_path = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-p372-"))
		with open(f"{site_path}/site_config.json", "w", encoding="utf-8") as config:
			config.write("{}")
		frappe.local.site = SITE
		frappe.local.site_path = site_path
		# The trial site opens the endpoint and sets one user aside for Flow.
		frappe.local.conf = frappe._dict(
			model_gateway_endpoints={BASE_URL: "external"},
			**{responses_auth.SETTING: True, responses_auth.USERS_SETTING: [FLOW_USER]},
		)
		frappe.local.db = self.db
		frappe.local.lang = "en"
		return self

	def __exit__(self, *exc):
		self.stack.close()
		for name in (
			"site",
			"site_path",
			"conf",
			"db",
			"lang",
			"request",
			"session",
			"flags",
			"response",
			"message_log",
			"form_dict",
		):
			with suppress(AttributeError):
				delattr(frappe.local, name)

	def post(self, body, authorization=None, cookie_sid=None, query=None, form=None):
		"""Send one request as Frappe does: auth hooks first, then the whitelisted function."""
		headers = {"Content-Type": "application/json"}
		if authorization is not None:
			headers["Authorization"] = authorization
		payload = {"data": json.dumps(body)} if form is None else {"data": form}
		builder = EnvironBuilder(method="POST", path=PATH, headers=headers, query_string=query, **payload)
		if form is not None:
			builder.content_type = "application/x-www-form-urlencoded"
		if cookie_sid:
			builder.headers["Cookie"] = f"sid={cookie_sid}"
		frappe.local.request = Request(builder.get_environ())
		# Frappe reads a JSON or form body into form_dict before the auth hooks run. Query values stay out.
		frappe.local.form_dict = frappe._dict(body if form is None else form)
		frappe.local.flags = frappe._dict()
		frappe.local.response = frappe._dict()
		frappe.local.message_log = []
		frappe.local.session = frappe._dict(user="Guest", sid="Guest")
		try:
			run_auth_hook()
		except frappe.AuthenticationError:
			# Frappe answers 401 before the endpoint runs.
			return SimpleNamespace(
				status_code=401, json={"exc_type": "AuthenticationError"}, endpoint_ran=False
			)
		reply = model_http.responses(**body)
		text = reply.get_data(as_text=True)
		parsed = json.loads(text) if reply.mimetype == "application/json" else text
		return SimpleNamespace(
			status_code=reply.status_code, json=parsed, mimetype=reply.mimetype, endpoint_ran=True
		)


def question(**extra):
	return {
		"model": ROUTE,
		"instructions": "Answer briefly.",
		"input": [
			{
				"role": "user",
				"content": [{"type": "input_text", "text": "How many fixture moons? Mail ayse@example.com."}],
			}
		],
		"max_output_tokens": 64,
		**extra,
	}


FLOW_KEY = "Bearer fixture-flow-key:fixture-flow-secret"
# Tool names of Flow's built-in assistant: frappe/flow/tools/builtins.py, BUILTIN_TOOLS, Frappe 16.68.0.
FLOW_TOOL_NAMES = (
	"find_doctypes describe find_apis describe_api read_records run_report read grep subagent web_fetch "
	"web_search search_docs search_knowledge search_attachments read_attachment update_memory load_skill "
	"create update delete run_action call_api execute read_screen request_secret"
).split()


def flow_assistant_request():
	"""The body flow_harness 0.1.31 ResponsesModel._payload builds for the built-in assistant."""
	tools = [
		{
			"type": "function",
			"name": name,
			"description": f"Fixture description of {name}.",
			"parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
			"strict": False,
		}
		for name in FLOW_TOOL_NAMES
	]
	return {
		"model": ROUTE,
		"input": [
			{"role": "developer", "content": "You are a Frappe assistant."},
			{"role": "user", "content": [{"type": "input_text", "text": "How many fixture moons?"}]},
		],
		"store": False,
		"stream": True,
		"tools": tools,
		"max_output_tokens": 64,
	}


class FlowResponsesTests(unittest.TestCase):
	def test_cc_p372_a_flow_answer_is_logged_and_counted_against_the_quota(self):
		with FlowResponsesSite(monthly_tokens=100_000) as site:
			response = site.post(question(), FLOW_KEY)
		self.assertEqual(response.status_code, 200, response.json)
		body = response.json
		self.assertEqual(body["object"], "response")
		self.assertEqual(body["status"], "completed")
		self.assertEqual(body["model"], ROUTE)
		self.assertEqual(body["output"][0]["content"][0]["text"], "Fixture moons: three.")
		self.assertEqual(body["usage"]["total_tokens"], 27)
		# The model call is in the gateway's usage log, for the Flow user and the route.
		[row] = site.ledger.rows.values()
		self.assertEqual((row["route"], row["user"], row["result"]), (ROUTE, FLOW_USER, "success"))
		self.assertEqual(row["usage"], {"input": 21, "output": 6})
		# The reserved tokens were taken from the plan quota.
		self.assertEqual(site.quota.remaining, 100_000 - row["tokens"])
		self.assertGreater(row["tokens"], 0)
		# The external provider received the masked text only.
		[sent] = FakeProvider.sent
		self.assertNotIn("ayse@example.com", json.dumps(sent.messages))
		self.assertEqual(sent.messages[0], {"role": "system", "content": "Answer briefly."})

	def test_cc_p372_a_streaming_flow_answer_ends_with_the_completed_response(self):
		with FlowResponsesSite() as site:
			response = site.post(question(stream=True), FLOW_KEY)
		self.assertEqual((response.status_code, response.mimetype), (200, "text/event-stream"))
		events = [json.loads(line[6:]) for line in response.json.splitlines() if line.startswith("data: ")]
		self.assertEqual(events[0]["type"], "response.created")
		self.assertIn("response.output_text.delta", [event["type"] for event in events])
		self.assertEqual(events[-1]["type"], "response.completed")
		self.assertEqual(events[-1]["response"]["output_text"], "Fixture moons: three.")
		self.assertEqual(len(site.ledger.rows), 1)

	def test_answer_cut_at_the_output_limit_is_reported_incomplete(self):
		with FlowResponsesSite() as site:
			FakeProvider.truncated = True
			answer = site.post(question(), FLOW_KEY).json
			streamed = site.post(question(stream=True), FLOW_KEY).json
		self.assertEqual(answer["status"], "incomplete")
		self.assertEqual(answer["incomplete_details"], {"reason": "max_output_tokens"})
		self.assertEqual(answer["output"][0]["status"], "incomplete")
		events = [json.loads(line[6:]) for line in streamed.splitlines() if line.startswith("data: ")]
		self.assertEqual(events[-1]["type"], "response.incomplete")
		self.assertEqual(events[-1]["response"]["status"], "incomplete")
		self.assertNotIn("response.completed", [event["type"] for event in events])

	def test_flow_assistant_request_with_its_25_tools_is_answered(self):
		with FlowResponsesSite() as site:
			response = site.post(flow_assistant_request(), FLOW_KEY)
		self.assertEqual(response.status_code, 200, response.json)
		[sent] = FakeProvider.sent
		self.assertEqual([tool["name"] for tool in sent.tools], FLOW_TOOL_NAMES)
		self.assertEqual(sent.messages[0], {"role": "system", "content": "You are a Frappe assistant."})
		self.assertEqual(len(site.ledger.rows), 1)

	def test_tool_limit_is_raised_only_for_the_responses_path(self):
		many = [{"name": f"tool_{index}", "parameters": {"type": "object"}} for index in range(13)]
		with self.assertRaises(Denied):
			policy.parse([{"role": "user", "content": "hi"}], many, None, 64)
		body = flow_assistant_request()
		body["tools"] = body["tools"] * 3
		with FlowResponsesSite() as site:
			response = site.post(body, FLOW_KEY)
		self.assertEqual((response.status_code, response.json["error"]["code"]), (400, "invalid_request"))
		self.assertEqual(FakeProvider.sent, [])

	def test_cc_p372_b_spent_quota_refuses_the_call_with_a_clear_error(self):
		with FlowResponsesSite(monthly_tokens=10) as site:
			response = site.post(question(), FLOW_KEY)
		self.assertEqual(response.status_code, 429)
		error = response.json["error"]
		self.assertEqual((error["code"], error["type"]), ("quota_exceeded", "insufficient_quota"))
		self.assertIn("quota", error["message"])
		# The call never reached the provider, and no usage row was opened.
		self.assertEqual(FakeProvider.sent, [])
		self.assertEqual(site.ledger.rows, {})
		self.assertEqual(site.quota.remaining, 10)
		self.assertGreaterEqual(site.db.rollbacks, 1)

	def test_cc_p372_c_request_without_a_valid_identity_is_refused(self):
		cases = {
			"no credential": None,
			"wrong secret": "Bearer fixture-flow-key:wrong-secret",
			"unknown key": "Bearer unknown-key:fixture-flow-secret",
			"provider style key": "Bearer fixture-provider-key",
		}
		for label, authorization in cases.items():
			with self.subTest(label), FlowResponsesSite() as site:
				response = site.post(question(), authorization)
				self.assertEqual(response.status_code, 401)
				if response.endpoint_ran:
					self.assertEqual(response.json["error"]["code"], "authentication_required")
				self.assertEqual(FakeProvider.sent, [])
				self.assertEqual(site.ledger.rows, {})

	def test_cc_p372_c_cookie_and_bearer_key_together_are_refused(self):
		with FlowResponsesSite() as site:
			response = site.post(question(), FLOW_KEY, cookie_sid="fixture-session")
		self.assertEqual(response.status_code, 401)
		self.assertEqual(FakeProvider.sent, [])

	def test_cc_p372_c_bearer_key_with_a_cmd_value_is_refused(self):
		# A cmd value lets Frappe run another method under the key's user. The hook refuses it.
		cases = {
			"cmd in the body": ({"cmd": "frappe.client.get_list"}, None),
			"cmd in the query": ({}, "cmd=x"),
			"cmd in a form body": ({}, None),
		}
		for label, (extra, query) in cases.items():
			with self.subTest(label), FlowResponsesSite() as site:
				form = {"cmd": "frappe.client.get_list"} if label == "cmd in a form body" else None
				response = site.post(question(**extra), FLOW_KEY, query=query, form=form)
				self.assertEqual(response.status_code, 401)
				self.assertFalse(response.endpoint_ran)
				self.assertFalse(responses_auth.bearer_key_used())
				self.assertEqual(FakeProvider.sent, [])
				self.assertEqual(site.ledger.rows, {})

	def test_flow_user_with_a_cmd_value_is_refused_under_any_scheme(self):
		# Frappe names the user from a token, basic or cookie credential before the hooks run.
		basic = "Basic " + base64.b64encode(b"fixture-flow-key:fixture-flow-secret").decode()
		cases = {
			"token": ("token fixture-flow-key:fixture-flow-secret", True),
			"basic": (basic, True),
			"cookie": (None, True),
			"closed endpoint": ("token fixture-flow-key:fixture-flow-secret", False),
		}
		for label, (authorization, opened) in cases.items():
			with self.subTest(label), FlowResponsesSite():
				frappe.local.conf[responses_auth.SETTING] = opened
				headers = {"Authorization": authorization} if authorization else {}
				body = {**question(), "cmd": "frappe.client.get_list"}
				builder = EnvironBuilder(method="POST", path=PATH, headers=headers, json=body)
				frappe.local.request = Request(builder.get_environ())
				frappe.local.form_dict = frappe._dict(body)
				frappe.local.flags = frappe._dict()
				frappe.local.session = frappe._dict(user=FLOW_USER, sid=FLOW_USER)
				with self.assertRaises(frappe.AuthenticationError):
					run_auth_hook()
				self.assertFalse(responses_auth.bearer_key_used())

	def test_endpoint_is_closed_unless_the_site_setting_opens_it(self):
		cases = {"missing": None, "off": 0, "number one": 1, "text one": "1", "text true": "true"}
		for label, configured in cases.items():
			with self.subTest(label), FlowResponsesSite() as site:
				frappe.local.conf.pop(responses_auth.SETTING)
				if configured is not None:
					frappe.local.conf[responses_auth.SETTING] = configured
				response = site.post(question(), FLOW_KEY)
				self.assertEqual(response.status_code, 403)
				self.assertEqual(response.json["error"]["code"], "responses_disabled")
				# The bearer key is not even read, so the key does not name a user here.
				self.assertFalse(responses_auth.bearer_key_used())
				self.assertEqual(FakeProvider.sent, [])
				self.assertEqual(site.ledger.rows, {})
				self.assertEqual(site.quota.remaining, 100_000)

	def test_user_without_the_route_role_is_refused(self):
		with FlowResponsesSite() as site:
			site.route.required_role = "Another Role"
			response = site.post(question(), FLOW_KEY)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.json["error"]["code"], "permission_denied")
		self.assertEqual(site.ledger.rows, {})

	def test_user_who_may_not_read_its_own_user_record_is_refused(self):
		with FlowResponsesSite() as site:
			site.readable_users = set()
			response = site.post(question(), FLOW_KEY)
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.json["error"]["code"], "permission_denied")
		self.assertIn(("User", "read", FLOW_USER, FLOW_USER), site.permission_checks)
		# The refusal happens before the gateway: no provider call, no usage row, no quota use.
		self.assertEqual(FakeProvider.sent, [])
		self.assertEqual(site.ledger.rows, {})
		self.assertEqual(site.quota.remaining, 100_000)

	def test_bearer_key_of_a_user_not_set_aside_for_flow_is_refused(self):
		with FlowResponsesSite() as site:
			response = site.post(question(), "Bearer fixture-other-key:fixture-other-secret")
		self.assertEqual(response.status_code, 401)
		self.assertFalse(response.endpoint_ran)
		self.assertEqual(FakeProvider.sent, [])

	def test_flow_user_is_refused_on_every_other_path(self):
		# Frappe accepts the same pair as "token key:secret" and names the user before the hooks run.
		cases = {
			"token on the resource api": ("GET", "/api/resource/User", "token " + FLOW_KEY.removeprefix("Bearer ")),
			"token on another method": ("POST", "/api/method/frappe.client.get_list", "token x:y"),
			"cookie on the desk": ("GET", "/app/user", None),
		}
		for label, (method, path, authorization) in cases.items():
			with self.subTest(label), FlowResponsesSite():
				headers = {"Authorization": authorization} if authorization else {}
				builder = EnvironBuilder(method=method, path=path, headers=headers)
				frappe.local.request = Request(builder.get_environ())
				frappe.local.form_dict = frappe._dict()
				frappe.local.flags = frappe._dict()
				frappe.local.session = frappe._dict(user=FLOW_USER, sid=FLOW_USER)
				with self.assertRaises(frappe.AuthenticationError):
					run_auth_hook()
		# Any other user keeps its key on the other paths.
		with FlowResponsesSite():
			builder = EnvironBuilder(method="GET", path="/api/resource/User")
			frappe.local.request = Request(builder.get_environ())
			frappe.local.form_dict = frappe._dict()
			frappe.local.flags = frappe._dict()
			frappe.local.session = frappe._dict(user=OTHER_USER, sid=OTHER_USER)
			run_auth_hook()
			self.assertEqual(frappe.session.user, OTHER_USER)

	def test_bearer_key_check_runs_once_from_a_registered_auth_hook(self):
		hooks = importlib.import_module("platform_core.hooks")
		self.assertEqual(hooks.auth_hooks.count(AUTH_HOOK), 1)
		self.assertNotIn("platform_core.model_gateway.responses_auth.authenticate_request", hooks.auth_hooks)
		# The bearer key check follows the hooks that name a user from another credential.
		self.assertGreater(
			hooks.auth_hooks.index(AUTH_HOOK),
			hooks.auth_hooks.index("platform_core.access.service_keys.authenticate_request"),
		)

	def test_bearer_key_hook_ignores_other_paths(self):
		with FlowResponsesSite():
			builder = EnvironBuilder(
				method="POST",
				path="/api/method/platform_core.api.model.complete",
				headers={"Authorization": FLOW_KEY},
			)
			frappe.local.request = Request(builder.get_environ())
			frappe.local.flags = frappe._dict()
			frappe.local.session = frappe._dict(user="Guest", sid="Guest")
			run_auth_hook()
			self.assertEqual(frappe.session.user, "Guest")
			self.assertFalse(responses_auth.bearer_key_used())


@unittest.skipIf(
	any(find_spec(module) is None for module in ("jsonschema", "referencing", "yaml")),
	"Install dev/requirements-contract-tests.txt for contract tests",
)
class FlowResponsesContractTests(unittest.TestCase):
	def test_answer_and_quota_error_match_the_published_contract(self):
		from platform_core.model_gateway.tests.contract_validation import GatewayContract

		contract = GatewayContract()
		with FlowResponsesSite() as site:
			answer = site.post(question(), FLOW_KEY)
		with FlowResponsesSite(monthly_tokens=10) as site:
			refused = site.post(question(), FLOW_KEY)
		contract.validate_request(CONTRACT_PATH, "post", question())
		contract.validate_response(CONTRACT_PATH, "post", 200, answer.json)
		contract.validate_response(CONTRACT_PATH, "post", 429, refused.json)
		with FlowResponsesSite() as site:
			FakeProvider.truncated = True
			incomplete = site.post(question(), FLOW_KEY)
		contract.validate_response(CONTRACT_PATH, "post", 200, incomplete.json)


class ProviderStopReasonTests(unittest.TestCase):
	def test_each_provider_output_limit_stop_marks_the_answer_truncated(self):
		bodies = {
			"openai": {"choices": [{"finish_reason": "length", "message": {"content": "Cut"}}]},
			"anthropic": {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "Cut"}]},
			"gemini": {
				"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "Cut"}]}}]
			},
		}
		for adapter, body in bodies.items():
			with self.subTest(adapter):
				self.assertTrue(adapters.cut_at_limit(adapter, body))

				def provider_call(*args, adapter=adapter, body=body, **options):
					# The real complete() normalizes the provider body before it answers.
					adapters._normalize(adapter, body)
					return {"text": "Cut"}

				with patch.object(adapters, "complete", side_effect=provider_call):
					self.assertIs(adapters.complete_answer(None, "fixture-model", [], 64)["truncated"], True)
				# The next attempt starts clean, so a finished answer is never marked.
				with patch.object(adapters, "complete", return_value={"text": "Done"}):
					self.assertEqual(adapters.complete_answer(None, "fixture-model", [], 64), {"text": "Done"})
		finished = {"choices": [{"finish_reason": "stop", "message": {"content": "Done"}}]}
		self.assertFalse(adapters.cut_at_limit("openai", finished))
		raw = {"api": "fixture-api", "text": "Cut", "tool_calls": [], "usage": {}, "truncated": True}
		provider_answer = providers.HttpProvider(None).to_result("fixture-model", raw)
		self.assertTrue(provider_answer.as_dict()["truncated"])


class TruncatedProviderAnswerTests(unittest.TestCase):
	"""A provider answer cut at the output limit may hold a half tool call or no parts."""

	ENDPOINT = adapters.Endpoint("fixture-api", "openai", BASE_URL, kind="external")
	TOOLS = ({"name": "read", "description": "Fixture tool.", "parameters": {"type": "object"}},)

	def send(self, adapter, body):
		endpoint = adapters.Endpoint("fixture-api", adapter, BASE_URL, kind="external")
		with patch.object(adapters, "_post_json", return_value=(200, body)):
			return adapters.complete_answer(endpoint, "fixture-model", [], 64, tools=self.TOOLS)

	def test_half_tool_call_is_dropped_and_the_answer_is_truncated(self):
		calls = [
			{"id": "call-a", "function": {"name": "read", "arguments": '{"query": "moons"}'}},
			{"id": "call-b", "function": {"name": "read", "arguments": '{"query": "fixt'}},
		]
		message = {"content": "Partial", "tool_calls": calls}
		answer = self.send("openai", {"choices": [{"finish_reason": "length", "message": message}]})
		self.assertIs(answer["truncated"], True)
		self.assertEqual(answer["text"], "Partial")
		self.assertEqual(answer["tool_calls"], [{"id": "call-a", "name": "read", "arguments": {"query": "moons"}}])

	def test_missing_parts_count_as_an_empty_truncated_answer(self):
		body = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"role": "model"}}]}
		answer = self.send("gemini", body)
		self.assertEqual((answer["text"], answer["tool_calls"], answer["truncated"]), ("", [], True))

	def test_half_tool_call_of_a_finished_answer_stays_invalid(self):
		calls = [{"id": "call-b", "function": {"name": "read", "arguments": '{"query": "fixt'}}]
		body = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": calls}}]}
		with self.assertRaises(adapters.GatewayError) as caught:
			self.send("openai", body)
		self.assertEqual(caught.exception.code, "invalid_response")

	def test_result_schema_names_the_truncated_field(self):
		raw = {"api": "fixture-api", "text": "Cut", "tool_calls": [], "usage": {}, "truncated": True}
		payload = providers.HttpProvider(None).to_result("fixture-model", raw).as_dict()
		contract = Path(__file__).resolve().parents[5] / "contracts" / "platform_core-model-gateway.openapi.yaml"
		if not contract.is_file():
			self.skipTest("The contract file is outside this install")
		text = contract.read_text(encoding="utf-8")
		result_schema = text.split("\n    Result:\n      type: object\n", 1)[1].split("\n    FieldDefinition:", 1)[0]
		self.assertIn("\n        truncated:\n          type: boolean\n", result_schema)
		self.assertIn("truncated", payload)


class ResponsesFormatTests(unittest.TestCase):
	def test_tool_conversation_is_translated_and_tool_calls_return_as_function_calls(self):
		call = responses_format.read_request(
			{
				"model": ROUTE,
				"input": [
					{"role": "user", "content": "Count records."},
					{"type": "function_call", "call_id": "call-1", "name": "count", "arguments": "{}"},
					{"type": "function_call_output", "call_id": "call-1", "output": "3"},
				],
				"tools": [{"type": "function", "name": "count", "parameters": {"type": "object"}}],
				"text": {"format": {"type": "json_schema", "name": "answer", "schema": {"type": "object"}}},
			}
		)
		self.assertEqual([message["role"] for message in call.messages], ["user", "assistant", "user"])
		self.assertEqual(call.tools, [{"name": "count", "parameters": {"type": "object"}}])
		self.assertEqual((call.schema, call.limit, call.stream), ({"type": "object"}, 1024, False))
		answer = responses_format.write_response(
			call,
			{
				"text": "",
				"tool_calls": [{"id": "call-2", "name": "count", "arguments": {"a": 1}}],
				"usage": {},
			},
		)
		[function_call] = answer["output"]
		self.assertEqual(
			(function_call["type"], function_call["call_id"], function_call["arguments"]),
			("function_call", "call-2", '{"a": 1}'),
		)
		self.assertIsNone(answer["usage"])

	def test_requests_the_gateway_cannot_serve_are_refused(self):
		for body, code in (
			(
				{"model": ROUTE, "input": "hi", "previous_response_id": "resp_1"},
				"previous_response_not_supported",
			),
			({"model": ROUTE, "input": "hi", "tools": [{"type": "web_search"}]}, "unsupported_tool"),
			(
				{"model": ROUTE, "input": [{"type": "input_image", "image_url": "https://x.test/a.png"}]},
				"invalid_request",
			),
			({"input": "hi"}, "invalid_request"),
		):
			with self.subTest(code=code), self.assertRaises(Denied) as failure:
				responses_format.read_request(body)
			self.assertEqual(failure.exception.code, code)


class ResponsesUsageTests(unittest.TestCase):
	def test_fresh_usage_respects_the_quota_even_when_an_answer_is_cached(self):
		with (
			FlowResponsesSite(monthly_tokens=10) as site,
			patch.object(gateway.response_cache, "Slot") as cache_slot,
		):
			frappe.local.session = frappe._dict(user=FLOW_USER)
			frappe.local.flags = frappe._dict()
			cache_slot.return_value.read.return_value = {"text": "Cached answer"}
			with self.assertRaises(Denied) as failure:
				api.complete_responses(ROUTE, {"input": "How many fixture moons?"}, require_new_usage=True)
			self.assertEqual((failure.exception.status, failure.exception.code), (429, "quota_exceeded"))
			self.assertEqual(FakeProvider.sent, [])
			self.assertEqual(site.ledger.rows, {})
			self.assertEqual(site.quota.remaining, 10)

	def test_request_body_cannot_set_the_usage_policy(self):
		with self.assertRaises(Denied) as failure:
			api.complete_responses(ROUTE, {"input": "How many fixture moons?", "require_new_usage": True})
		self.assertEqual((failure.exception.status, failure.exception.code), (400, "invalid_request"))

	def test_fresh_usage_bypasses_cached_answer_and_charges_the_quota(self):
		body = {"input": "How many fixture moons?", "max_output_tokens": 32}
		with (
			FlowResponsesSite(monthly_tokens=100_000) as site,
			patch.object(gateway.response_cache, "Slot") as cache_slot,
		):
			frappe.local.session = frappe._dict(user=FLOW_USER)
			frappe.local.flags = frappe._dict()
			cache_slot.return_value.read.return_value = {"text": "Cached answer"}
			cached = api.complete_responses(ROUTE, body)
			self.assertEqual(cached["output_text"], "Cached answer")
			self.assertEqual(site.ledger.rows, {})
			self.assertEqual(site.quota.remaining, 100_000)

			fresh = api.complete_responses(ROUTE, body, require_new_usage=True)
			self.assertEqual(fresh["output_text"], "Fixture moons: three.")
			cache_slot.assert_called_once()
			cache_slot.return_value.write.assert_not_called()
			[recorded] = site.ledger.rows.values()
			self.assertEqual((recorded["user"], recorded["result"]), (FLOW_USER, "success"))
			self.assertGreater(recorded["tokens"], 0)
			self.assertEqual(site.quota.remaining, 100_000 - recorded["tokens"])


class AskAlyfBridgeTruncatedAnswerTests(unittest.TestCase):
	"""The Ask ALYF Responses bridge reports an answer cut at the output limit as incomplete."""

	@staticmethod
	def bridge_answer(truncated):
		def completer(route, messages, tools=None, schema=None, limit=1024):
			# The adapter already dropped the tool call that the output limit cut in half.
			answer = {"text": "Sales Invoice", "tool_calls": [], "usage": {"input": 5, "output": 8}}
			if truncated:
				answer["truncated"] = True
			return answer

		translator = responses_bridge.ResponsesTranslator(completer, allowed_tools={"get_list"})
		body = {
			"model": "ask-alyf-default",
			"input": "Which invoices are unpaid?",
			"tools": [{"type": "function", "name": "get_list", "parameters": {"type": "object"}}],
			"max_output_tokens": 8,
		}
		return translator.complete("ask-alyf-default", body)

	def test_bridge_answer_cut_at_the_output_limit_is_incomplete(self):
		answer = self.bridge_answer(truncated=True)
		self.assertEqual(answer["status"], "incomplete")
		self.assertEqual(answer["incomplete_details"], {"reason": "max_output_tokens"})
		self.assertEqual([entry["status"] for entry in answer["output"]], ["incomplete"])

	def test_bridge_answer_within_the_limit_stays_completed(self):
		answer = self.bridge_answer(truncated=False)
		self.assertEqual(answer["status"], "completed")
		self.assertIsNone(answer["incomplete_details"])
		self.assertEqual([entry["status"] for entry in answer["output"]], ["completed"])


if __name__ == "__main__":
	unittest.main()
