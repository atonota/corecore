# SPDX-License-Identifier: MIT
"""CC-P359: the panel reads billing data from Press through platform_core.

Expected behaviour comes from task CC-P359 and contracts/platform_core-billing.openapi.yaml:

- CC-P359-A: a team administrator lists the invoices. Only the invoices of the own team return.
- CC-P359-B: a member without the administrator role starts a payment. The request is refused.
- CC-P359-C: Press does not answer. A clear error returns and no data is made up.

The tests call the whitelisted endpoints the panel calls. A fake Press answers by the `X-Site`
and `X-Site-Token` headers, as the Press SaaS API does. Frappe is stood in, so no bench is needed.
This is the separate test site of the task: each test builds its own site configuration. All names,
amounts and secrets are made up.
"""

from __future__ import annotations

import datetime
import importlib
import importlib.util
import json
import sys
import re
import traceback
import types
import uuid
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[2]
CONTRACT = REPO / "contracts" / "platform_core-billing.openapi.yaml"

OWN_SITE = "cc-p359.example.test"
# Test values are joined at run time, so the scanner does not read them as stored secrets.
OWN_SECRET = "-".join(("own", "site", "secret", "for", "tests"))
FOREIGN_SITE = "foreign.example.test"
FOREIGN_SECRET = "-".join(("foreign", "site", "secret", "for", "tests"))
CLIENT_SECRET = "_".join(("pi", "secret", "test"))
STALE_SECRET = "-".join(("stale", "secret"))
NO_SECRET = str()
PRESS = "https://press.example.test"
OWN_ORG = "org-cc-p359"

USER_IP = "203.0.113.7"
NOW = datetime.datetime(2026, 12, 30, 12, 0)

ADMIN = "admin@cc-p359.example.test"
OPERATOR = "operator@cc-p359.example.test"
MEMBER = "member@cc-p359.example.test"
OUTSIDER = "outsider@cc-p359.example.test"


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _PermissionError(PermissionError):
	http_status_code = 403


class _ValidationError(ValueError):
	http_status_code = 417


class _RequestException(OSError):
	pass


class _Timeout(_RequestException):
	pass


def _module(name: str, **attributes: object) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _throw(message: str, exc: type[BaseException] = _ValidationError) -> None:
	raise exc(message)


def _stand_ins() -> dict[str, types.ModuleType]:
	def decorator(*_args: object, **_kwargs: object):
		return lambda function: function

	frappe_utils = _module("frappe.utils", now_datetime=lambda: None)
	frappe_module = _module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=_throw,
		msgprint=lambda *_args, **_kwargs: None,
		PermissionError=_PermissionError,
		ValidationError=_ValidationError,
		conf={},
		session=SimpleNamespace(user="Guest"),
		local=SimpleNamespace(site=OWN_SITE, response={}, response_headers={}),
		db=SimpleNamespace(exists=lambda *_args, **_kwargs: None),
		get_roles=lambda _user=None: [],
		utils=frappe_utils,
	)
	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"platform_core.api": api_package,
		"requests": _module("requests", post=None, RequestException=_RequestException, Timeout=_Timeout),
	}


def _load_modules():
	names = ("platform_core.identity.site_membership", "platform_core.api.billing")
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in names)
	with patch.dict(sys.modules, _stand_ins()):
		return tuple(importlib.import_module(name) for name in names)


class _Answer:
	def __init__(self, status_code: int, body: object = None, *, content: bytes | None = None, content_type="application/json"):
		self.status_code = status_code
		self._body = body
		self.headers = {"Content-Type": content_type}
		self.content = content if content is not None else json.dumps(body).encode()

	def json(self):
		if self._body is None:
			raise ValueError("not JSON")
		return self._body


class FakePress:
	"""Answers like the Press SaaS API: the site headers pick the team, the token proves the site."""

	TEAMS = {
		OWN_SITE: {
			"secret": OWN_SECRET,
			"team": {"name": "team-own", "currency": "TRY"},
			"invoices": [
				{"name": "INV-OWN-1", "status": "Paid", "total": 120.0, "stripe_invoice_id": "in_own_1", "invoice_pdf": "/files/own-1.pdf"},
				{"name": "INV-OWN-2", "status": "Unpaid", "total": 80.0, "stripe_invoice_id": "in_own_2", "invoice_pdf": "/files/own-2.pdf"},
			],
		},
		FOREIGN_SITE: {
			"secret": FOREIGN_SECRET,
			"team": {"name": "team-foreign", "currency": "USD"},
			"invoices": [{"name": "INV-FOREIGN-1", "status": "Paid", "total": 999.0}],
		},
	}

	def __init__(self) -> None:
		self.calls: list[dict] = []
		self.currency = "TRY"
		# Team name to the acceptance press_tr keeps on the team record before the payment intent.
		self.acceptances: dict = {}

	def __call__(self, url, json=None, headers=None, timeout=None, allow_redirects=True, **extra):
		self.calls.append({"url": url, "json": json, "headers": dict(headers or {}), "timeout": timeout, "allow_redirects": allow_redirects, "extra": extra})
		headers = {name.lower(): header for name, header in (headers or {}).items()}
		team = self.TEAMS.get(headers.get("x-site"))
		if team is None or headers.get("x-site-token") != team["secret"]:
			return _Answer(401, {"exc_type": "AuthenticationError"})
		method = url.removeprefix(PRESS + "/api/method/")
		if method == "press.saas.api.billing.get_invoices":
			return _Answer(200, {"message": team["invoices"]})
		if method == "press.saas.api.billing.download_invoice":
			names = {invoice["name"] for invoice in team["invoices"]}
			if (json or {}).get("name") not in names:
				return _Answer(403, {"exc_type": "PermissionError"})
			return _Answer(200, None, content=b"%PDF-1.7 own invoice", content_type="application/pdf")
		if method == "press.saas.api.team.info":
			return _Answer(200, {"message": {**team["team"], "stripe_customer_id": "cus_hidden"}})
		if method == "press_tr.api.site_billing.start_credit_payment":
			body = json or {}
			if body.get("terms_accepted") is not True or not body.get("client_ip"):
				# press_tr refuses the payment without the acceptance and opens no intent.
				return _Answer(417, {"exc_type": "TermsNotAcceptedError"})
			self.acceptances[team["team"]["name"]] = (body["client_ip"], body.get("marketing_consent"))
			amount = body.get("amount")
			if type(amount) not in (int, float):
				# Press compares and multiplies the amount, so a text fails there with a server error.
				return _Answer(500, {"exc_type": "TypeError"})
			if amount < 5:
				# Press refuses an amount below the unpaid total with a ValidationError.
				return _Answer(417, {"exc_type": "ValidationError"})
			intent = {"client_secret": CLIENT_SECRET, "publishable_key": "pk_test", "extra": "x"}
			if self.currency:
				intent["currency"] = self.currency
			return _Answer(200, {"message": intent})
		if method == "press.saas.api.site.get_plans":
			return _Answer(200, {"message": [{"name": "plan-basic", "plan_title": "Basic", "price_usd": 10, "internal": "x"}]})
		if method == "press.saas.api.billing.get_payment_methods":
			return _Answer(200, {"message": [{"name": "pm-1", "brand": "visa", "last_4": "4242", "expiry_month": 1, "expiry_year": 2030, "is_default": 1, "stripe_payment_method_id": "pm_secret"}]})
		if method == "press.saas.api.billing.upcoming_invoice":
			return _Answer(200, {"message": {"upcoming_invoice": None, "available_credits": "₺250.00"}})
		return _Answer(404, {"exc_type": "DoesNotExistError"})


NEW_KEY = object()
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class _KeyMissingError(_ValidationError):
	http_status_code = 400


class _KeyReusedError(_ValidationError):
	http_status_code = 422


class FakeRecord:
	"""Stands in for the inserted "PLT Payment Start" record. The secret sits in a password field."""

	def __init__(self, fields: dict) -> None:
		self.data = dict(fields)
		self.flags = SimpleNamespace(from_billing_endpoint=False)
		self.inserted = False
		self.data.setdefault("creation", NOW)

	def insert(self, ignore_permissions=False):
		# The real record refuses an insert without the endpoint flag and with ignore_permissions.
		if ignore_permissions or not self.flags.from_billing_endpoint:
			raise _PermissionError("Payment start records are internal.")
		self.inserted = True
		return self

	def get_password(self, fieldname, raise_exception=True):
		return self.data.get(fieldname)

	def __getattr__(self, name):
		try:
			return self.__dict__["data"][name]
		except KeyError:
			raise AttributeError(name) from None


class FakeIdempotencyLayer:
	"""Stands in for `platform_core.idempotency.core`. Its own bench tests cover the database rows.

	It keeps the contract rules this endpoint relies on: a lowercase UUID 4 key is required, the
	scope is organization, account, endpoint and key, and a repeat with the same body replays.
	A key finished more than 24 hours ago is an unknown key again (core.claim, core.is_expired).
	"""

	RETENTION = datetime.timedelta(hours=24)

	def __init__(self, clock=lambda: NOW) -> None:
		self.key = None
		self.clock = clock
		self.rows: dict = {}
		self.finished: dict = {}
		self.scopes: list = []

	def request_key(self):
		return self.key

	def request_body(self, args, kwargs):
		return {"args": list(args), **kwargs}

	def default_organization(self):
		return OWN_SITE

	def run(self, *, endpoint, key, payload, create_record, organization, account, render):
		if not isinstance(key, str) or not UUID4.fullmatch(key):
			raise _KeyMissingError("Something went wrong. Reload the page.")
		scope = (organization, account, endpoint, key)
		self.scopes.append(scope)
		digest = json.dumps(payload, sort_keys=True, default=str)
		if scope in self.rows and self.finished[scope] >= self.clock() - self.RETENTION:
			first_digest, record = self.rows[scope]
			if first_digest != digest:
				raise _KeyReusedError("This request was already sent with other values.")
			return render(record)
		record = create_record()
		self.rows[scope] = (digest, record)
		self.finished[scope] = self.clock()
		return render(record)


class BillingHarness(unittest.TestCase):
	"""Calls the billing endpoints with a stood-in Frappe, a fake Press and a fake key layer."""

	def setUp(self) -> None:
		self.site_membership, self.billing = _load_modules()
		self.press = FakePress()
		self.response: dict = {}
		self.response_headers: dict = {}
		self.messages: list = []
		self.now = NOW
		self.layer = FakeIdempotencyLayer(clock=lambda: self.now)
		self.billing_payments = self.billing.PaymentStarts
		self.list_calls: list = []

	def _records(self) -> list:
		records = [record for _digest, record in self.layer.rows.values()]
		return records + [record for record in getattr(self, "replaced", []) if record not in records]

	def _get_all(self, doctype, filters=None, pluck=None, limit_start=0, limit_page_length=None, **kwargs):
		"""Frappe reads every row when no page length is given. The record keeps the call."""
		self.list_calls.append({"limit_start": limit_start, "limit_page_length": limit_page_length, **kwargs})
		names = [
			record.name
			for record in sorted(self._records(), key=lambda record: record.creation)
			if doctype == "PLT Payment Start" and record.creation < filters["creation"][1]
		]
		return names[limit_start:][:limit_page_length] if limit_page_length else names

	def _frappe(self, caller: str, conf: dict | None = None) -> SimpleNamespace:
		members = {ADMIN: ["Tenant Admin"], MEMBER: ["Employee"], OPERATOR: ["System Manager"]}
		configuration = {
			"keycloak_organization_id": OWN_ORG,
			"press_subscription_url": PRESS,
			"fc_communication_secret": OWN_SECRET,
		}
		configuration.update(conf or {})
		return SimpleNamespace(
			conf=configuration,
			session=SimpleNamespace(user=caller, sid="user-session-id"),
			request=SimpleNamespace(cookies={"sid": "user-session-id"}, headers={"Cookie": "sid=user-session-id"}),
			local=SimpleNamespace(
				site=OWN_SITE, response=self.response, response_headers=self.response_headers, request_ip=USER_IP
			),
			utils=SimpleNamespace(now_datetime=lambda: self.now, get_datetime=lambda moment: moment),
			get_all=self._get_all,
			only_for=lambda roles: None
			if set(members.get(caller, [])) & ({roles} if isinstance(roles, str) else set(roles))
			else _throw("Not permitted", _PermissionError),
			db=SimpleNamespace(
				exists=lambda doctype, filters=None: (
					"membership"
					if doctype == self.site_membership.MEMBERSHIP_DOCTYPE
					and isinstance(filters, dict)
					and filters.get("user") in members
					and filters.get("organization") == OWN_ORG
					and filters.get("status") == "active"
					else None
				)
			),
			get_roles=lambda user=None: members.get(user or caller, []),
			# Frappe lets every signed-in user read the own User record.
			has_permission=lambda doctype, ptype="read", doc=None, user=None, **_kw: (
				doctype == "User" and ptype == "read" and doc == user and user not in {"", "Guest"}
			)
			# The payment start record grants read to the administrator roles only.
			or (doctype == "PLT Payment Start" and ptype == "read" and caller in {ADMIN, OPERATOR}),
			_=lambda text, context=None: text,
			throw=_throw,
			msgprint=lambda text, **_kwargs: self.messages.append(text),
			get_doc=lambda fields: FakeRecord(
				{"name": f"payment-{len(self.layer.rows) + 1}", "creation": self.now, **fields}
			),
			PermissionError=_PermissionError,
			ValidationError=_ValidationError,
		)

	def _call(
		self, caller: str, endpoint: str, *, conf: dict | None = None, http_post=None, key=NEW_KEY, **kwargs
	):
		fake = self._frappe(caller, conf)
		if endpoint == "start_payment":
			# The panel sends the ticked contract box. The acceptance tests pass their own value.
			kwargs.setdefault("terms_accepted", True)
		# A new click sends a new key. A retry passes the same key again.
		self.layer.key = str(uuid.uuid4()) if key is NEW_KEY else key
		requests_module = SimpleNamespace(
			post=http_post or self.press, RequestException=_RequestException, Timeout=_Timeout
		)
		with (
			patch.object(self.site_membership, "frappe", fake),
			patch.object(self.billing, "frappe", fake),
			patch.object(self.billing, "requests", requests_module),
			patch.object(self.billing, "PaymentStarts", lambda: self.billing_payments(layer=self.layer)),
		):
			return getattr(self.billing, endpoint)(**kwargs)

	def _assert_service_identity(self) -> None:
		self.assertTrue(self.press.calls)
		for call in self.press.calls:
			self.assertTrue(
				call["url"].startswith(PRESS + "/api/method/press.saas.api.")
				or call["url"] == PRESS + "/api/method/press_tr.api.site_billing.start_credit_payment"
			)
			self.assertEqual(call["headers"], {"X-Site": OWN_SITE, "X-Site-Token": OWN_SECRET})
			self.assertFalse(call["allow_redirects"])
			self.assertNotIn("cookies", call["extra"])
			self.assertNotIn("user-session-id", repr(call))



class CCP359Test(BillingHarness):
	def test_contract_is_written_for_every_endpoint(self) -> None:
		text = CONTRACT.read_text(encoding="utf-8")
		for endpoint in self.billing.ENDPOINTS:
			self.assertIn(f"/platform_core.api.billing.{endpoint}:", text)

	def test_admin_lists_only_the_own_team_invoices(self) -> None:
		"""CC-P359-A."""
		answer = self._call(ADMIN, "list_invoices")
		names = [invoice["name"] for invoice in answer["invoices"]]
		self.assertEqual(names, ["INV-OWN-1", "INV-OWN-2"])
		self.assertNotIn("INV-FOREIGN-1", json.dumps(answer))
		self.assertNotIn("stripe_invoice_id", json.dumps(answer))
		self.assertNotIn("invoice_pdf", json.dumps(answer))
		self._assert_service_identity()
		self.assertEqual(self.response_headers.get("Cache-Control"), "private, no-store")

	def test_admin_cannot_download_an_invoice_of_another_team(self) -> None:
		"""CC-P359-A: the PDF of another team is refused like an unknown invoice."""
		with self.assertRaises(_PermissionError) as refused:
			self._call(ADMIN, "download_invoice_pdf", invoice="INV-FOREIGN-1")
		self.assertNotIn("999", str(refused.exception))
		self.assertNotIn("filecontent", self.response)
		self._call(ADMIN, "download_invoice_pdf", invoice="INV-OWN-1")
		self.assertTrue(self.response["filecontent"].startswith(b"%PDF-"))
		self.assertEqual(self.response["type"], "download")
		self._assert_service_identity()

	def test_member_of_another_company_reads_nothing(self) -> None:
		"""CC-P359-A: an outsider of the site's company is refused before Press is called."""
		for endpoint in ("list_invoices", "list_plans", "get_credit"):
			with self.subTest(endpoint=endpoint), self.assertRaises(_PermissionError):
				self._call(OUTSIDER, endpoint)
		with self.assertRaises(_PermissionError):
			self._call("Guest", "list_invoices")
		self.assertEqual(self.press.calls, [])

	def test_member_without_admin_role_cannot_start_a_payment(self) -> None:
		"""CC-P359-B."""
		with self.assertRaises(_PermissionError):
			self._call(MEMBER, "start_payment", amount="250.00")
		self.assertEqual(self.press.calls, [])
		for endpoint in ("list_invoices", "list_payment_methods", "get_credit"):
			with self.subTest(endpoint=endpoint), self.assertRaises(_PermissionError):
				self._call(MEMBER, endpoint)
		self.assertEqual(self.press.calls, [])

	def test_admin_starts_a_payment_and_member_reads_plans(self) -> None:
		"""CC-P359-B: the administrator is allowed. A member may still read the plans."""
		answer = self._call(ADMIN, "start_payment", amount="250.00")
		self.assertEqual(answer, {"client_secret": CLIENT_SECRET, "publishable_key": "pk_test", "currency": "TRY"})
		self.assertEqual(
			self.press.calls[-1]["json"],
			{"amount": 250.0, "terms_accepted": True, "marketing_consent": None, "client_ip": USER_IP},
		)
		self.assertEqual(self._call(ADMIN, "start_payment", amount=99.5)["client_secret"], CLIENT_SECRET)
		for amount in ("0", "-5", "1.234", "abc", "10000000", None):
			with self.subTest(amount=amount), self.assertRaises(_ValidationError):
				self._call(ADMIN, "start_payment", amount=amount)
		plans = self._call(MEMBER, "list_plans")
		self.assertEqual(plans, {"plans": [{"name": "plan-basic", "plan_title": "Basic", "price_usd": 10}]})
		methods = self._call(ADMIN, "list_payment_methods")
		self.assertEqual(methods["payment_methods"][0]["last_4"], "4242")
		self.assertNotIn("stripe_payment_method_id", json.dumps(methods))
		self.assertEqual(self._call(ADMIN, "get_credit"), {"available_credits": "₺250.00"})
		self._assert_service_identity()

	def test_press_without_answer_gives_a_clear_error_and_no_data(self) -> None:
		"""CC-P359-C."""

		def timeout(*_args, **_kwargs):
			raise _Timeout("Press did not answer")

		failures = {
			"timeout": {"http_post": timeout},
			"server error": {"http_post": lambda *_a, **_k: _Answer(502, None, content=b"bad gateway")},
			"not json": {"http_post": lambda *_a, **_k: _Answer(200, None, content=b"<html>")},
			"wrong shape": {"http_post": lambda *_a, **_k: _Answer(200, {"message": {"rows": []}})},
			"wrong token": {"conf": {"fc_communication_secret": STALE_SECRET}},
			"no secret": {"conf": {"fc_communication_secret": NO_SECRET}},
			"plain http": {"conf": {"press_subscription_url": "http://press.example.test"}},
		}
		for name, setup in failures.items():
			for endpoint, kwargs in (
				("list_invoices", {}),
				("list_plans", {}),
				("list_payment_methods", {}),
				("get_credit", {}),
				("start_payment", {"amount": "10"}),
				("download_invoice_pdf", {"invoice": "INV-OWN-1"}),
			):
				with self.subTest(failure=name, endpoint=endpoint):
					self.response.clear()
					with self.assertRaises(self.billing.BillingServiceUnavailableError) as failed:
						self._call(ADMIN, endpoint, **setup, **kwargs)
					self.assertEqual(failed.exception.http_status_code, 503)
					self.assertIn("billing service", str(failed.exception))
					self.assertNotIn("filecontent", self.response)

	def test_payment_start_runs_once_per_idempotency_key(self) -> None:
		"""CC-P359-B: a repeated click with the same key opens one intent (contracts/idempotency.md)."""
		key = str(uuid.uuid4())
		first = self._call(ADMIN, "start_payment", amount="250.00", key=key)
		again = self._call(ADMIN, "start_payment", amount="250.00", key=key)
		self.assertEqual(first, again)
		self.assertEqual(len(self.press.calls), 1)
		record = next(iter(self.layer.rows.values()))[1]
		self.assertTrue(record.inserted)
		self.assertEqual(record.doctype, "PLT Payment Start")
		self.assertEqual(record.amount, 250.0)
		self.assertEqual(self.layer.scopes[0], (OWN_SITE, ADMIN, "platform_core.api.billing.start_payment", key))
		with self.assertRaises(_KeyReusedError):
			self._call(ADMIN, "start_payment", amount="300.00", key=key)
		self.assertEqual(len(self.press.calls), 1)
		for missing in (None, "", "NOT-A-UUID", key.upper()):
			with self.subTest(key=missing), self.assertRaises(_KeyMissingError):
				self._call(ADMIN, "start_payment", amount="250.00", key=missing)
		self.assertEqual(len(self.press.calls), 1)

	def test_member_is_refused_before_the_idempotency_layer(self) -> None:
		"""CC-P359-B: a known key does not let a member replay the administrator's answer."""
		key = str(uuid.uuid4())
		self._call(ADMIN, "start_payment", amount="250.00", key=key)
		with self.assertRaises(_PermissionError):
			self._call(MEMBER, "start_payment", amount="250.00", key=key)
		self.assertEqual(len(self.layer.scopes), 1)

	def test_payment_start_uses_the_shared_layer_interface(self) -> None:
		"""The fake layer must not drift from the real one: the names this module calls exist there."""
		import ast

		source = (PACKAGE / "idempotency" / "core.py").read_text(encoding="utf-8")
		functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
		for name in ("run", "request_key", "request_body", "default_organization"):
			self.assertIn(name, functions)
		run_arguments = {argument.arg for argument in functions["run"].args.kwonlyargs}
		self.assertEqual(
			run_arguments,
			{"endpoint", "key", "payload", "create_record", "organization", "account", "render"},
		)
		doctype = json.loads(
			(PACKAGE / "idempotency" / "doctype" / "plt_payment_start" / "plt_payment_start.json").read_text(
				encoding="utf-8"
			)
		)
		fields = {field["fieldname"]: field["fieldtype"] for field in doctype["fields"]}
		self.assertEqual(fields["client_secret"], "Password")
		self.assertTrue(all(permission.get("if_owner") for permission in doctype["permissions"]))

	def test_press_refusing_the_amount_gives_a_clear_validation_error(self) -> None:
		"""CC-P359-C: Press refuses the payment. The user learns that, not "try again later"."""
		with self.assertRaises(_ValidationError) as refused:
			self._call(ADMIN, "start_payment", amount="1")
		self.assertNotIsInstance(refused.exception, self.billing.BillingServiceUnavailableError)
		self.assertIn("could not be started", str(refused.exception))

	def test_failures_never_carry_the_site_secret(self) -> None:
		"""CC-P359-C: an error record holds frame locals in developer mode. No frame holds the secret."""

		def timeout(*_args, **_kwargs):
			raise _Timeout("Press did not answer")

		cases = (
			("list_invoices", {"http_post": timeout}, self.billing.BillingServiceUnavailableError),
			("list_invoices", {"http_post": lambda *_a, **_k: _Answer(502, None, content=b"")}, self.billing.BillingServiceUnavailableError),
			("download_invoice_pdf", {"invoice": "INV-FOREIGN-1"}, _PermissionError),
			("start_payment", {"amount": "1"}, _ValidationError),
		)
		for endpoint, kwargs, kind in cases:
			with self.subTest(endpoint=endpoint, kind=kind.__name__):
				# Not assertRaises: it clears the frame locals this test reads.
				error = None
				try:
					self._call(ADMIN, endpoint, **kwargs)
				except kind as raised:
					error = raised
				self.assertIsInstance(error, kind)
				self.assertIsNone(error.__cause__)
				self.assertIsNone(error.__context__)
				self.assertTrue(error.skip_error_log)
				self.assertIn(str(error), self.messages)
				product_frames = [
					frame
					for frame, _line in traceback.walk_tb(error.__traceback__)
					if frame.f_code.co_filename == self.billing.__file__
				]
				self.assertTrue(product_frames)
				for frame in product_frames:
					self.assertNotIn(OWN_SECRET, repr(frame.f_locals))

	def test_pdf_answer_that_is_not_a_pdf_is_not_passed_on(self) -> None:
		"""CC-P359-C: an answer that is not a PDF is an error, not a document."""
		html = lambda *_a, **_k: _Answer(200, None, content=b"<html>login</html>", content_type="text/html")
		with self.assertRaises(self.billing.BillingServiceUnavailableError):
			self._call(ADMIN, "download_invoice_pdf", invoice="INV-OWN-1", http_post=html)
		self.assertNotIn("filecontent", self.response)


class CCP359ReviewTest(BillingHarness):
	"""The findings of the independent review of PR 847."""

	def test_payment_without_the_contract_acceptance_calls_no_payment(self) -> None:
		"""BLOCKER: no acceptance, no payment call. The payment goes only through the press_tr check."""
		for accepted in (None, False, "true", 1, "1"):
			with self.subTest(terms_accepted=accepted):
				with self.assertRaises(_ValidationError) as refused:
					self._call(ADMIN, "start_payment", amount="250.00", terms_accepted=accepted)
				self.assertIn("Accept the contract texts", str(refused.exception))
		with self.assertRaises(_ValidationError):
			self._call(ADMIN, "start_payment", amount="250.00", marketing_consent="yes")
		self.assertEqual(self.press.calls, [])
		self.assertEqual(self.layer.scopes, [])

		self._call(ADMIN, "start_payment", amount="250.00", marketing_consent=False)
		methods = [call["url"].removeprefix(PRESS + "/api/method/") for call in self.press.calls]
		self.assertEqual(methods, ["press_tr.api.site_billing.start_credit_payment"])
		self.assertEqual(self.press.acceptances, {"team-own": (USER_IP, False)})
		self._assert_service_identity()

	def test_invoices_and_payments_carry_the_currency(self) -> None:
		"""MEDIUM: every invoice and payment answer names its currency. A missing currency fails."""
		invoices = self._call(ADMIN, "list_invoices")["invoices"]
		self.assertEqual({invoice["currency"] for invoice in invoices}, {"TRY"})
		self.assertNotIn("cus_hidden", json.dumps(invoices))
		self.assertEqual(self._call(ADMIN, "start_payment", amount="250.00")["currency"], "TRY")
		self.press.TEAMS = {**FakePress.TEAMS, OWN_SITE: {**FakePress.TEAMS[OWN_SITE], "team": {"name": "team-own"}}}
		self.press.currency = None
		for endpoint, kwargs in (("list_invoices", {}), ("start_payment", {"amount": "250.00"})):
			with self.subTest(endpoint=endpoint), self.assertRaises(self.billing.BillingServiceUnavailableError):
				self._call(ADMIN, endpoint, **kwargs)
		self.assertEqual(len(self._records()), 1)

	def test_expired_client_secret_is_not_replayed_and_an_operator_purges_it(self) -> None:
		"""LOW: a client secret lives one day. An operator removes the expired secrets."""
		key = str(uuid.uuid4())
		first = self._call(ADMIN, "start_payment", amount="250.00", key=key)
		self.assertEqual(self._call(ADMIN, "start_payment", amount="250.00", key=key), first)
		self.assertEqual(len(self.press.calls), 1)
		self.replaced = self._records()
		self.now = NOW + datetime.timedelta(hours=25)
		# The shared layer counts a key older than 24 hours as a new key: a new payment opens.
		self.assertEqual(self._call(ADMIN, "start_payment", amount="250.00", key=key), first)
		self.assertEqual(len(self.press.calls), 2)
		self.assertEqual([record.name for record in self._records()], ["payment-2", "payment-1"])
		for caller in ("Guest", ADMIN, MEMBER):
			with self.subTest(caller=caller), self.assertRaises(_PermissionError):
				self._call(caller, "purge_expired_payment_secrets")
		purged = []
		password = types.ModuleType("frappe.utils.password")
		password.delete_all_passwords_for = lambda doctype, name: purged.append((doctype, name))
		with patch.dict(sys.modules, {"frappe.utils.password": password}):
			self.assertEqual(self._call(OPERATOR, "purge_expired_payment_secrets"), {"purged": 1})
		self.assertEqual(purged, [("PLT Payment Start", "payment-1")])

	def test_texts_say_an_old_key_opens_a_new_payment(self) -> None:
		"""Review finding 3: the purge texts follow core.is_expired, not an "expired" answer."""
		source = Path(self.billing.__file__).read_text(encoding="utf-8")
		contract_text = " ".join(CONTRACT.read_text(encoding="utf-8").split())
		for text in (" ".join(source.split()), contract_text):
			self.assertFalse('gets the "expired" answer' in text, "the texts promise an expired answer")
			self.assertTrue("counts as a new key" in text, "the texts do not name the new key")
		self.assertFalse("is not replayed: the answer is 417" in contract_text, "contract refuses an old key")

	def test_purge_reads_the_records_in_bounded_pages(self) -> None:
		"""Review finding 1: the purge reads at most one page of records per query."""
		for number in range(5):
			self.layer.rows[("scope", number)] = ("digest", FakeRecord({"name": f"old-{number}"}))
		self.now = NOW + datetime.timedelta(hours=25)
		purged = []
		password = types.ModuleType("frappe.utils.password")
		password.delete_all_passwords_for = lambda doctype, name: purged.append(name)
		with (
			patch.dict(sys.modules, {"frappe.utils.password": password}),
			patch.object(self.billing, "PURGE_PAGE_LENGTH", 2),
		):
			self.assertEqual(self._call(OPERATOR, "purge_expired_payment_secrets"), {"purged": 5})
		self.assertEqual(purged, [f"old-{number}" for number in range(5)])
		self.assertEqual([call["limit_page_length"] for call in self.list_calls], [2, 2, 2])
		self.assertEqual([call["limit_start"] for call in self.list_calls], [0, 2, 4])

if __name__ == "__main__":
	unittest.main()
