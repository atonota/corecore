# SPDX-License-Identifier: AGPL-3.0
"""CC-P352: the monitoring system sees payments that wait too long.

The tests call the product endpoint ``press_tr.api.billing.pending_payment_metrics`` the way
Frappe does. First the real auth hook ``press_tr.press_identity.service.authorize_identity_sync``
reads the request. Then the endpoint runs. The payment is opened with the real
``press_tr.iyzico.start_checkout`` and closed with a real signed notification.

No bench is needed. ``frappe`` is the in-memory stand-in of ``iyzico_stubs``. iyzico is the fake
server of ``iyzico_stubs``, so no request reaches the real payment provider. Werkzeug and the token
checker ``oidc_verify`` are stand-ins too. The stand-in token checker keeps the real rule: a token
counts only for its own Keycloak client.
"""

import json
import sys
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from iyzico_stubs import NOW, FakeFrappe, FakeIyzico, load, load_file
from test_iyzico_webhook import BASE_URL, CONF, REQUEST_ID, notification, sign

# The access tests sit next to the endpoint, where the endpoint inventory looks for them.
PendingPaymentMetricsAccessTests = load_file("press_tr/api/test_billing.py").PendingPaymentMetricsAccessTests

PAYMENT = "PTR Iyzico Payment Record"
METRICS_ROUTE = "/api/method/press_tr.api.billing.pending_payment_metrics"
METRICS_USER = "metrics@example.test"
SYNC_USER = "sync@example.test"
KEYCLOAK_CONF = {
	"keycloak_public_url": "http://keycloak.example.test",
	"keycloak_realm": "platform",
	"keycloak_client_id": "press",
	"press_metrics_user": METRICS_USER,
	"press_identity_sync_user": SYNC_USER,
}


def signed(client: str) -> str:
	"""A made-up token of one Keycloak client. The stand-in checker reads the client from it."""
	return "signed-" + client


class Flags(dict):
	"""Frappe's ``frappe.local.flags``: a missing flag reads as None."""

	__getattr__ = dict.get

	def __setattr__(self, name, flag):
		self[name] = flag


def stand_in_modules():
	"""Werkzeug and the token checker without their packages."""
	werkzeug = ModuleType("werkzeug")
	werkzeug.__path__ = []
	werkzeug_exceptions = ModuleType("werkzeug.exceptions")
	werkzeug_exceptions.ServiceUnavailable = type("ServiceUnavailable", (Exception,), {"code": 503})
	werkzeug_wrappers = ModuleType("werkzeug.wrappers")

	class Response:
		def __init__(self, body, status=200, headers=None):
			self.body, self.status_code, self.headers = body, status, dict(headers or {})

	werkzeug_wrappers.Response = Response

	token_checker = ModuleType("oidc_verify")
	token_checker.TokenError = type("TokenError", (Exception,), {})
	token_checker.JwksUnavailable = type("JwksUnavailable", (Exception,), {})
	token_checker.JwksCache = lambda url, ttl_seconds: url

	def verify_access_token(token, *, cache, issuer, leeway, audience, allowed_azp):
		# A made-up token is "signed-<client>". The real checker reads azp from a signed JWT.
		client = token.removeprefix("signed-")
		if not token.startswith("signed-") or client not in allowed_azp or audience != "press":
			raise token_checker.TokenError("rejected")
		return {"azp": client}

	token_checker.verify_access_token = verify_access_token
	return {
		"werkzeug": werkzeug,
		"werkzeug.exceptions": werkzeug_exceptions,
		"werkzeug.wrappers": werkzeug_wrappers,
		"oidc_verify": token_checker,
	}


class PendingPaymentMetricsCase(PendingPaymentMetricsAccessTests, unittest.TestCase):
	PAYMENT = PAYMENT
	LONG_WAIT = timedelta(hours=2)

	def setUp(self):
		self.start_with({})

	def start_with(self, settings):
		"""Load the product modules with the given extra site settings."""
		self.fake = FakeFrappe({**CONF, **KEYCLOAK_CONF, **settings})
		self.fake.records["User"] = {
			METRICS_USER: {"enabled": 1, "user_type": "Website User"},
			SYNC_USER: {"enabled": 1, "user_type": "Website User"},
		}
		self.fake.commit()
		self.server = FakeIyzico(BASE_URL)
		stand_ins = patch.dict(sys.modules, stand_in_modules())
		stand_ins.start()
		self.addCleanup(stand_ins.stop)
		for name in (
			"press_tr.press_identity.oidc",
			"press_tr.press_identity.service",
			"press_tr.payment_metrics",
		):
			sys.modules.pop(name, None)
		self.iyzico, self.billing, self.service = load(
			self,
			self.fake,
			self.server,
			"press_tr.iyzico",
			"press_tr.api.billing",
			"press_tr.press_identity.service",
		)
		self.frappe = sys.modules["frappe"]
		# Frappe's site settings read a missing key as None.
		self.frappe.conf = Flags(self.fake.conf)
		self.frappe.session = SimpleNamespace(user="Guest")
		self.frappe.set_user = lambda user: setattr(self.frappe.session, "user", user)

	def checkout(self):
		return self.iyzico.start_checkout("team-a", REQUEST_ID, Decimal("100.00"), terms_accepted=True)

	def wait(self, conversation_id, delay):
		"""Make one payment record older by the given time."""
		self.fake.records[PAYMENT][conversation_id]["creation"] = NOW - delay
		self.fake.commit()

	def deliver(self, body):
		return self.iyzico.handle_notification(json.dumps(body).encode(), sign(body))

	def send(self, *, bearer=None, cookie_sid=None, query=None, auth_hook=True):
		"""Run one GET request like Frappe: a fresh request, the auth hook, then the endpoint.

		Return the HTTP status and the response. A PermissionError becomes its HTTP status 403.
		"""
		request = self.fake.request
		request.path, request.method = METRICS_ROUTE, "GET"
		request.cookies = {"sid": cookie_sid} if cookie_sid else {}
		request.body = b""
		request.headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
		self.frappe.form_dict = Flags(query or {})
		self.frappe.local = SimpleNamespace(
			flags=Flags(),
			form_dict=self.frappe.form_dict,
			response={},
			session_obj=SimpleNamespace(sid=cookie_sid, user="owner@example.test") if cookie_sid else None,
		)
		self.frappe.session = SimpleNamespace(user="Guest")
		try:
			if auth_hook:
				self.service.authorize_identity_sync()
			response = self.billing.pending_payment_metrics()
		except PermissionError:
			return 403, None
		return response.status_code, response

	def lines(self, **request):
		status, response = self.send(bearer=signed("press-metrics"), **request)
		self.assertEqual(status, 200)
		return response.body.splitlines()

	def test_cc_p352_a_payment_waiting_2_hours_counts_1(self):
		form = self.checkout()
		self.wait(form["conversation_id"], timedelta(hours=2))

		status, response = self.send(bearer=signed("press-metrics"))

		self.assertEqual(status, 200)
		self.assertEqual(response.headers["Content-Type"], "text/plain; version=0.0.4; charset=utf-8")
		self.assertEqual(response.headers["Cache-Control"], "no-store")
		lines = response.body.splitlines()
		self.assertIn("press_tr_pending_payments 1", lines)
		self.assertIn("# TYPE press_tr_pending_payments gauge", lines)
		# The default age is 60 minutes and the default alert threshold is 0 payments.
		self.assertIn("press_tr_pending_payments_age_seconds 3600", lines)
		self.assertIn("press_tr_pending_payments_alert_threshold 0", lines)
		# The text names no team, payment, token or amount.
		for secret in ("team-a", form["conversation_id"], form["token"], "100.00", "@"):
			self.assertNotIn(secret, response.body)
		self.assertEqual(self.frappe.session.user, METRICS_USER)
		# Reading the metric changes no payment and asks iyzico nothing.
		self.assertEqual(self.fake.records[PAYMENT][form["conversation_id"]]["status"], "Pending")
		self.assertEqual(len(self.server.calls), 1)

	def test_cc_p352_b_completed_payment_returns_the_count_to_0(self):
		form = self.checkout()
		self.wait(form["conversation_id"], timedelta(hours=2))
		self.assertIn("press_tr_pending_payments 1", self.lines())

		self.deliver(notification(form["token"], form["conversation_id"]))

		self.assertEqual(self.fake.records[PAYMENT][form["conversation_id"]]["status"], "SUCCESS")
		self.assertIn("press_tr_pending_payments 0", self.lines())

	def test_cc_p352_a_new_payment_does_not_count(self):
		form = self.checkout()
		self.wait(form["conversation_id"], timedelta(minutes=59))

		self.assertIn("press_tr_pending_payments 0", self.lines())

	def test_cc_p352_failed_and_review_payments_do_not_count(self):
		form = self.checkout()
		self.wait(form["conversation_id"], timedelta(hours=2))
		for status in ("Failed", "Review"):
			with self.subTest(status=status):
				self.fake.records[PAYMENT][form["conversation_id"]]["status"] = status
				self.assertIn("press_tr_pending_payments 0", self.lines())

	def test_cc_p352_age_and_threshold_come_from_the_site_settings(self):
		self.start_with({"press_pending_payment_alert_minutes": 180, "press_pending_payment_alert_count": 3})
		form = self.checkout()
		self.wait(form["conversation_id"], timedelta(hours=2))

		lines = self.lines()

		self.assertIn("press_tr_pending_payments 0", lines)
		self.assertIn("press_tr_pending_payments_age_seconds 10800", lines)
		self.assertIn("press_tr_pending_payments_alert_threshold 3", lines)

	def test_cc_p352_wrong_settings_fall_back_to_the_defaults(self):
		for minutes, count in ((0, -1), ("many", "x"), (True, 2.5), (None, None)):
			with self.subTest(minutes=minutes, count=count):
				self.start_with(
					{
						"press_pending_payment_alert_minutes": minutes,
						"press_pending_payment_alert_count": count,
					}
				)
				lines = self.lines()
				self.assertIn("press_tr_pending_payments_age_seconds 3600", lines)
				self.assertIn("press_tr_pending_payments_alert_threshold 0", lines)

	def test_cc_p352_number_settings_written_as_text_are_read(self):
		# Frappe's set-config command may store a number as text.
		self.start_with(
			{"press_pending_payment_alert_minutes": "90", "press_pending_payment_alert_count": "2"}
		)

		lines = self.lines()

		self.assertIn("press_tr_pending_payments_age_seconds 5400", lines)
		self.assertIn("press_tr_pending_payments_alert_threshold 2", lines)


if __name__ == "__main__":
	unittest.main()
