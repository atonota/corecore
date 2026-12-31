# SPDX-License-Identifier: AGPL-3.0
"""CC-P359: a site starts a credit payment only after the contract acceptance.

A stood-in Frappe and a stood-in Press SaaS check run the endpoint, so no bench is needed:
`python3 -B -m unittest press_tr.api.test_site_billing` from `apps/press_tr`. The site check
behaves like Press v0.154.1 `press.saas.api.whitelist_saas_api`: a wrong site token is refused and
a proven site sets the team. All names, secrets and addresses are made up.
"""

import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2]
SITE = "cc-p359.example.test"
TOKEN = "-".join(("site", "token", "for", "tests"))
INTENT_SECRET = "_".join(("pi", "test"))
USER_IP = "203.0.113.7"
SERVER_IP = "192.0.2.10"
TEXTS = {
	"press_distance_sales_contract_url": "https://texts.example.test/sales/",
	"press_distance_sales_contract_version": "2026-12-01",
	"press_preliminary_information_url": "https://texts.example.test/info/",
	"press_preliminary_information_version": "2026-12-02",
	"press_privacy_notice_url": "https://texts.example.test/privacy/",
	"press_privacy_notice_version": "2026-12-03",
}


class _ValidationError(Exception):
	http_status_code = 417


class _PermissionError(Exception):
	http_status_code = 403


class _AuthenticationError(Exception):
	http_status_code = 401


def _throw(message, exc=_ValidationError):
	raise exc(message)


class SiteCreditPaymentTest(unittest.TestCase):
	def setUp(self):
		self.headers = {"x-site": SITE, "x-site-token": TOKEN}
		self.teams = {"team-own": {"currency": "TRY", "user": "owner@example.test"}}
		self.saved = {}
		self.intents = []
		self.session = SimpleNamespace(user="Guest")
		local = SimpleNamespace(request_ip=SERVER_IP)
		frappe = types.ModuleType("frappe")
		frappe.__dict__.update(
			_=lambda text, context=None: text,
			whitelist=lambda **_kw: lambda function: function,
			throw=_throw,
			ValidationError=_ValidationError,
			PermissionError=_PermissionError,
			conf=SimpleNamespace(**TEXTS),
			local=local,
			session=self.session,
			request=SimpleNamespace(headers=self.headers),
			utils=SimpleNamespace(now_datetime=lambda: "2026-12-30 12:00:00"),
			has_permission=lambda doctype, ptype, doc=None: doctype == "Team"
			and self.session.user == self.teams.get(doc, {}).get("user"),
			db=SimpleNamespace(
				get_value=lambda doctype, name, field: self.teams.get(name, {}).get(field),
				set_value=lambda doctype, name, values: self.saved.setdefault(name, {}).update(values),
			),
		)

		def whitelist_saas_api(func):
			def auth_wrapper(*args, **kwargs):
				if self.headers.get("x-site") != SITE or self.headers.get("x-site-token") != TOKEN:
					raise _AuthenticationError("Invalid x-site-token provided")
				local.team_name = "team-own"
				self.session.user = self.teams["team-own"]["user"]
				return func(*args, **kwargs)

			return auth_wrapper

		def create_payment_intent_for_buying_credits(amount):
			self.intents.append((amount, dict(self.saved)))
			return {"client_secret": INTENT_SECRET, "publishable_key": "pk_test"}

		press_tr_api = types.ModuleType("press_tr.api")
		press_tr_api.__path__ = [str(APP / "press_tr" / "api")]
		modules = {
			"frappe": frappe,
			"frappe.rate_limiter": SimpleNamespace(rate_limit=lambda **_kw: lambda function: function),
			"press": types.ModuleType("press"),
			"press.saas": types.ModuleType("press.saas"),
			"press.saas.api": SimpleNamespace(whitelist_saas_api=whitelist_saas_api),
			"press.api": types.ModuleType("press.api"),
			"press.api.billing": SimpleNamespace(
				create_payment_intent_for_buying_credits=create_payment_intent_for_buying_credits
			),
			"press_tr.api": press_tr_api,
		}
		for name in ("press_tr.terms", "press_tr.api.site_billing"):
			modules[name] = None
		self.enterContext(patch.dict(sys.modules, modules))
		for name in ("press_tr.terms", "press_tr.api.site_billing"):
			del sys.modules[name]
		if str(APP) not in sys.path:
			sys.path.insert(0, str(APP))
		import press_tr.api.site_billing as site_billing

		self.site_billing = site_billing

	def start(self, **arguments):
		values = {"amount": 250.0, "terms_accepted": True, "marketing_consent": False, "client_ip": USER_IP}
		return self.site_billing.start_credit_payment(**{**values, **arguments})

	def test_start_credit_payment_guest_denied(self):
		# A caller without the site token is refused before the acceptance or the intent.
		self.headers["x-site-token"] = "wrong"
		with self.assertRaises(_AuthenticationError):
			self.start()
		self.assertEqual((self.saved, self.intents), ({}, []))

	def test_start_credit_payment_foreign_data_denied(self):
		# The team comes from the proven site. A user who may not read the team gets nothing.
		self.teams["team-own"]["user"] = "owner@example.test"
		self.site_billing.frappe.has_permission = lambda *_args, **_kw: False
		with self.assertRaises(_PermissionError):
			self.start()
		self.assertEqual((self.saved, self.intents), ({}, []))

	def test_payment_without_acceptance_opens_no_intent(self):
		for accepted in (None, False, "true", 1):
			with self.subTest(terms_accepted=accepted), self.assertRaises(_ValidationError):
				self.start(terms_accepted=accepted)
		for address in (None, "", "not-an-address"):
			with self.subTest(client_ip=address), self.assertRaises(_ValidationError):
				self.start(client_ip=address)
		self.assertEqual((self.saved, self.intents), ({}, []))

	def test_acceptance_is_kept_before_the_intent_with_the_user_address(self):
		answer = self.start()
		self.assertEqual(answer, {"client_secret": INTENT_SECRET, "publishable_key": "pk_test", "currency": "TRY"})
		self.assertEqual(len(self.intents), 1)
		amount, kept_before_intent = self.intents[0]
		self.assertEqual(amount, 250.0)
		team = kept_before_intent["team-own"]
		self.assertEqual(team["custom_ptr_distance_sales_contract_version"], "2026-12-01")
		self.assertEqual(team["custom_ptr_privacy_notice_accepted_ip"], USER_IP)
		self.assertEqual(team["custom_ptr_marketing_consent"], 0)
		self.assertNotIn(SERVER_IP, repr(team))

	def test_team_without_currency_opens_no_intent(self):
		self.teams["team-own"]["currency"] = None
		with self.assertRaises(self.site_billing.CurrencyMissingError):
			self.start()
		self.assertEqual((self.saved, self.intents), ({}, []))


if __name__ == "__main__":
	unittest.main()
