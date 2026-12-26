# SPDX-License-Identifier: AGPL-3.0
"""CC-P195: the monitoring system sees failed and unfinished company site setups.

The tests call the product endpoint `press_tr.api.site_setup.site_setup_metrics` the way Frappe
does. First the real auth hook `press_tr.press_identity.service.authorize_identity_sync` reads the
request. Then the endpoint runs. The real `SetupMetrics` reads a small in-memory
"PTR Site Setup Request" table with made-up setup rows.

No bench is needed. `frappe`, Werkzeug and the token checker `oidc_verify` are stand-ins. The
stand-in token checker keeps the real rule: a token counts only for its own Keycloak client.
No live Keycloak and no live Press are used.
"""

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
REQUEST_DOCTYPE = "PTR Site Setup Request"
METRICS_ROUTE = "/api/method/press_tr.api.site_setup.site_setup_metrics"
INVENTORY_ROUTE = "/api/method/press_tr.api.identity.list_identities"
METRICS_USER = "metrics@example.test"
SYNC_USER = "sync@example.test"
NOW = datetime(2026, 12, 26, 12, 0, 0)


def expect(condition: bool, message: str) -> None:
	"""Stop the test when a stand-in gets a call that the product code must never make."""
	if not condition:
		raise AssertionError(message)


def signed(client: str) -> str:
	"""A made-up token of one Keycloak client. The stand-in checker reads the client from it."""
	return "signed-" + client


class Flags(dict):
	"""Frappe's `frappe.local.flags`: a missing flag reads as None."""

	__getattr__ = dict.get

	def __setattr__(self, name, flag):
		self[name] = flag


class SetupTable:
	"""Committed made-up rows of "PTR Site Setup Request". The endpoint may only read them."""

	def __init__(self, rows):
		self.rows = rows
		self.reads = 0

	def count(self, doctype, filters):
		expect(doctype == REQUEST_DOCTYPE, doctype)
		self.reads += 1
		return sum(all(row[key] == wanted for key, wanted in filters.items()) for row in self.rows)

	def get_value(self, doctype, filters, fieldname, order_by=None, **options):
		if doctype == "User":
			return self.users.get(filters)
		expect(doctype == REQUEST_DOCTYPE, doctype)
		expect(order_by == "creation asc", order_by)
		self.reads += 1
		matches = sorted(
			(row for row in self.rows if all(row[key] == wanted for key, wanted in filters.items())),
			key=lambda row: row["creation"],
		)
		return matches[0][fieldname] if matches else None


def setup_row(status, minutes_ago, number):
	return {
		"name": f"setup-{number}",
		"team": f"team-{number}",
		"company_name": f"Örnek Şirket {number} A.Ş.",
		"owner": f"owner-{number}@example.test",
		"site": f"ornek-{number}.example.test",
		"status": status,
		"creation": NOW - timedelta(minutes=minutes_ago),
	}


class SiteSetupMetricsTest(unittest.TestCase):
	def setUp(self):
		framework = ModuleType("frappe")
		framework.__path__ = []
		framework._ = lambda text, context=None: text
		framework.ValidationError = type("ValidationError", (Exception,), {"http_status_code": 417})
		framework.PermissionError = type("PermissionError", (Exception,), {"http_status_code": 403})
		framework.DoesNotExistError = type(
			"DoesNotExistError", (framework.ValidationError,), {"http_status_code": 404}
		)

		def throw(message, exception=framework.ValidationError, title=None):
			raise exception(message)

		framework.throw = throw
		framework.whitelist = lambda **kwargs: lambda function: function
		self.table = SetupTable([])
		self.table.users = {
			METRICS_USER: ("1", "Website User"),
			SYNC_USER: ("1", "Website User"),
		}
		framework.db = SimpleNamespace(count=self.table.count, get_value=self.table.get_value)
		framework.conf = Flags(
			keycloak_public_url="http://keycloak.example.test",
			keycloak_realm="platform",
			keycloak_client_id="press",
			press_metrics_user=METRICS_USER,
			press_identity_sync_user=SYNC_USER,
		)
		framework.session = SimpleNamespace(user="Guest")
		framework.set_user = lambda user: setattr(framework.session, "user", user)
		self.framework = framework

		date_helpers = ModuleType("frappe.utils")
		date_helpers.now_datetime = lambda: NOW
		date_helpers.get_datetime = lambda moment: moment
		date_helpers.add_to_date = lambda date, seconds=0: date + timedelta(seconds=seconds)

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

		modules = {
			"frappe": framework,
			"frappe.utils": date_helpers,
			"werkzeug": werkzeug,
			"werkzeug.exceptions": werkzeug_exceptions,
			"werkzeug.wrappers": werkzeug_wrappers,
			"oidc_verify": token_checker,
		}
		# The packages without their __init__ files: those import the whole bench.
		for package, folder in (
			("press_tr", APP),
			("press_tr.api", APP / "api"),
			("press_tr.press_identity", APP / "press_identity"),
		):
			module = ModuleType(package)
			module.__path__ = [str(folder)]
			modules[package] = module
		# api/site_setup.py imports the team check. These tests never reach it.
		customer = ModuleType("press_tr.press_identity.customer")
		customer.team_admin = lambda fields: self.fail("the metrics endpoint must not read a team")
		modules["press_tr.press_identity.customer"] = customer
		stand_ins = patch.dict(sys.modules, modules)
		stand_ins.start()
		self.addCleanup(stand_ins.stop)
		for name in (
			"press_tr.press_identity.oidc",
			"press_tr.press_identity.service",
			"press_tr.site_setup",
			"press_tr.site_setup_metrics",
			"press_tr.api.site_setup",
		):
			spec = importlib.util.find_spec(name)
			module = importlib.util.module_from_spec(spec)
			sys.modules[name] = module
			spec.loader.exec_module(module)
		self.service = sys.modules["press_tr.press_identity.service"]
		self.api = sys.modules["press_tr.api.site_setup"]

	def send(self, path=METRICS_ROUTE, *, bearer=None, cookie_sid=None, query=None):
		"""Run one GET request like Frappe: a fresh request, the auth hook, then the endpoint.

		Return the HTTP status and the response. A PermissionError becomes its HTTP status 403.
		"""
		framework = self.framework
		headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
		framework.request = SimpleNamespace(
			path=path, method="GET", cookies={"sid": cookie_sid} if cookie_sid else {}, get_data=lambda: b""
		)
		framework.get_request_header = lambda name, default=None: headers.get(name, default)
		framework.form_dict = Flags(query or {})
		framework.local = SimpleNamespace(
			flags=Flags(),
			form_dict=framework.form_dict,
			session_obj=SimpleNamespace(sid=cookie_sid, user="owner-1@example.test") if cookie_sid else None,
		)
		framework.session = SimpleNamespace(user="Guest")
		try:
			self.service.authorize_identity_sync()
			response = self.api.site_setup_metrics()
		except framework.PermissionError as error:
			return error.http_status_code, None
		return response.status_code, response

	def test_cc_p195_a_two_failed_setups_are_counted(self):
		# Two made-up setups failed. One still runs since 10 minutes, one finished.
		self.table.rows = [
			setup_row("Failed", 90, 1),
			setup_row("Failed", 45, 2),
			setup_row("Processing", 10, 3),
			setup_row("Done", 200, 4),
		]

		status, response = self.send(bearer=signed("press-metrics"))

		self.assertEqual(status, 200)
		self.assertEqual(response.headers["Content-Type"], "text/plain; version=0.0.4; charset=utf-8")
		self.assertEqual(response.headers["Cache-Control"], "no-store")
		lines = response.body.splitlines()
		self.assertIn('press_tr_site_setup_requests{status="Failed"} 2', lines)
		self.assertIn('press_tr_site_setup_requests{status="Processing"} 1', lines)
		self.assertIn('press_tr_site_setup_requests{status="Done"} 1', lines)
		self.assertIn("press_tr_site_setup_oldest_open_age_seconds 600", lines)
		self.assertIn("# TYPE press_tr_site_setup_requests gauge", lines)
		# The text names no team, company, owner e-mail or site.
		for row in self.table.rows:
			for field in ("name", "team", "company_name", "owner", "site"):
				self.assertNotIn(row[field], response.body)
		self.assertNotIn("@", response.body)
		self.assertEqual(self.framework.session.user, METRICS_USER)

	def test_cc_p195_b_request_without_token_gets_403(self):
		self.table.rows = [setup_row("Failed", 30, 1)]

		status, response = self.send()

		self.assertEqual(status, 403)
		self.assertIsNone(response)
		self.assertEqual(self.table.reads, 0, "a refused request reads no setup row")

	def test_cc_p195_other_callers_get_403(self):
		self.table.rows = [setup_row("Failed", 30, 1)]
		refused = {
			# A token of another Keycloak client.
			"identity-sync token": {"bearer": signed("identity-sync")},
			# A forged or unsigned token.
			"unsigned token": {"bearer": "press-metrics"},
			# A signed-in browser session, with and without the metrics token.
			"browser session": {"cookie_sid": "browser-session"},
			"browser session with token": {
				"bearer": signed("press-metrics"),
				"cookie_sid": "browser-session",
			},
			# The endpoint accepts no query field, so no caller can ask for one team.
			"foreign field": {"bearer": signed("press-metrics"), "query": {"team": "team-1"}},
		}
		for case, request in refused.items():
			with self.subTest(case=case):
				self.assertEqual(self.send(**request)[0], 403)
		self.assertEqual(self.table.reads, 0)

	def test_cc_p195_metrics_token_opens_no_identity_method(self):
		# The metrics token counts only for the metrics endpoint. It cannot read the identity list.
		with self.assertRaises(self.framework.PermissionError):
			self.framework.request = SimpleNamespace(
				path=INVENTORY_ROUTE, method="GET", cookies={}, get_data=lambda: b""
			)
			self.framework.get_request_header = lambda name, default=None: (
				f"Bearer {signed('press-metrics')}" if name == "Authorization" else default
			)
			self.framework.form_dict = Flags()
			self.framework.local = SimpleNamespace(flags=Flags(), form_dict=self.framework.form_dict)
			self.service.authorize_identity_sync()
		self.assertIsNone(self.framework.local.flags.press_identity_sync)

	def test_cc_p195_metrics_user_must_be_a_website_user(self):
		for user in (None, "Guest", "Administrator"):
			with self.subTest(user=user):
				self.framework.conf.press_metrics_user = user
				self.assertEqual(self.send(bearer=signed("press-metrics"))[0], 403)
		self.framework.conf.press_metrics_user = METRICS_USER
		self.table.users[METRICS_USER] = ("1", "System User")
		self.assertEqual(self.send(bearer=signed("press-metrics"))[0], 403)

	def test_cc_p195_no_open_setup_gives_age_0_and_every_status(self):
		self.table.rows = [setup_row("Done", 30, 1)]

		status, response = self.send(bearer=signed("press-metrics"))

		self.assertEqual(status, 200)
		lines = response.body.splitlines()
		self.assertIn("press_tr_site_setup_oldest_open_age_seconds 0", lines)
		self.assertIn('press_tr_site_setup_requests{status="Failed"} 0', lines)
		self.assertIn('press_tr_site_setup_requests{status="Processing"} 0', lines)


if __name__ == "__main__":
	unittest.main()
