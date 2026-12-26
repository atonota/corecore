# SPDX-License-Identifier: AGPL-3.0
"""CC-P214 (G-23): a payment keeps the acceptance of the three binding texts on the team record.

Expected behaviour comes from the CC-P214 acceptance criteria:
- CC-P214-A: a team that accepts the texts starts a payment. The team record shows the version,
  the moment and the IP address of each text.
- CC-P214-B: a payment without the acceptance is refused. The server does not open the payment.
- CC-P214-C: an empty marketing box is kept as "No".

The first tests call the product endpoint ``press_tr.api.billing.start_plan_checkout``, the
endpoint the panel calls to pay for a plan or to change it. The other tests call
``press_tr.iyzico.start_checkout``, the server step behind every card and plan payment. A fake
iyzico server stands in for iyzico. The texts and their versions are made up.
"""

import sys
import unittest
from decimal import Decimal

from iyzico_stubs import NOW, TERMS_CONF, FakeFrappe, FakeIyzico, load
from test_cc_p173 import PlanCheckoutCase
from test_iyzico_webhook import BASE_URL, CONF

REQUEST_ID = "5b2c7d1e-3f4a-4b5c-9d6e-7f8a9b0c1d2e"
PAYMENT = "PTR Iyzico Payment Record"
PLAN = "press-tr-starter"
PRICE = "16000.00"
IP = "203.0.113.24"
TEXTS = {
	**TERMS_CONF,
	"press_marketing_consent_url": "https://texts.example.test/ileti-izni/",
	"press_marketing_consent_version": "2026-12-04",
}
VERSIONS = {
	"distance_sales_contract": "2026-12-01",
	"preliminary_information": "2026-12-02",
	"privacy_notice": "2026-12-03",
}


# The documentation address the fake frappe gives every request (iyzico_stubs).
ENDPOINT_IP = "192.0.2.10"


class EndpointCase(PlanCheckoutCase):
	"""The plan payment endpoint of the panel, with the marketing text in the site config."""

	def setUp(self):
		super().setUp()
		self.fake.conf.update(TEXTS)
		(self.billing,) = load(self, self.fake, self.server, "press_tr.api.billing")
		self.fake_frappe = sys.modules["frappe"]
		self.iyzico = sys.modules["press_tr.iyzico"]
		self.terms = sys.modules["press_tr.terms"]

	def start_payment(self, **consent):
		# PlanCheckoutCase.start ticks the contract box by default. These tests set it themselves.
		self.customer.form = {"plan": PLAN, **consent}
		self.fake.request.headers = {"Idempotency-Key": REQUEST_ID}
		return self.billing.start_plan_checkout(plan=PLAN, **consent)

	def team(self):
		return self.fake.committed["Team"]["team-a"]


class EndpointAcceptedPayment(EndpointCase):
	"""CC-P214-A at the endpoint: the team accepts the texts and starts a plan payment."""

	def test_panel_payment_with_acceptance_keeps_version_moment_and_ip(self):
		form = self.start_payment(terms_accepted=True, marketing_consent=True)

		self.assertTrue(form["token"])
		team = self.team()
		for kind, version in VERSIONS.items():
			with self.subTest(text=kind):
				self.assertEqual(team[f"custom_ptr_{kind}_version"], version)
				self.assertEqual(team[f"custom_ptr_{kind}_accepted_at"], NOW)
				self.assertEqual(team[f"custom_ptr_{kind}_accepted_ip"], ENDPOINT_IP)
		self.assertEqual(team["custom_ptr_marketing_consent"], 1)


class EndpointPaymentWithoutAcceptance(EndpointCase):
	"""CC-P214-B at the endpoint: without the acceptance the server does not open the payment."""

	def test_panel_payment_without_acceptance_opens_nothing(self):
		for consent in ({}, {"terms_accepted": False}, {"terms_accepted": "true"}):
			with self.subTest(consent=consent):
				with self.assertRaises(self.terms.TermsNotAcceptedError):
					self.start_payment(**consent)
				self.assertEqual(self.server.calls, [])
				self.assertEqual(self.fake.committed.get(PAYMENT, {}), {})
				self.assertNotIn("custom_ptr_distance_sales_contract_version", self.team())


class EndpointEmptyMarketingBox(EndpointCase):
	"""CC-P214-C at the endpoint: an empty marketing box is kept as "No"."""

	def test_panel_payment_with_empty_marketing_box_keeps_no(self):
		self.start_payment(terms_accepted=True)

		team = self.team()
		self.assertEqual(team["custom_ptr_marketing_consent"], 0)
		self.assertEqual(team["custom_ptr_marketing_consent_at"], NOW)
		self.assertEqual(team["custom_ptr_marketing_consent_ip"], ENDPOINT_IP)


class TermsCase(unittest.TestCase):
	conf = {**CONF, **TEXTS}

	def setUp(self):
		self.fake = FakeFrappe(self.conf)
		self.server = FakeIyzico(BASE_URL)
		self.reload()

	def reload(self):
		"""Import again: the fake ``frappe.conf`` is a copy of ``self.fake.conf`` at import time."""
		self.terms, self.iyzico = load(self, self.fake, self.server, "press_tr.terms", "press_tr.iyzico")
		sys.modules["frappe"].local.request_ip = IP

	def checkout(self, **consent):
		return self.iyzico.start_checkout("team-a", REQUEST_ID, Decimal(PRICE), plan=PLAN, **consent)

	def team(self):
		return self.fake.committed["Team"]["team-a"]

	def assert_not_opened(self):
		self.assertEqual(self.server.count(FakeIyzico.INITIALIZE), 0)
		self.assertEqual(self.fake.committed.get(PAYMENT, {}), {})
		self.assertNotIn("custom_ptr_distance_sales_contract_version", self.team())


class AcceptedPayment(TermsCase):
	"""CC-P214-A: the team accepts the texts and starts a payment."""

	def test_accepted_payment_keeps_version_moment_and_ip_on_the_team(self):
		form = self.checkout(terms_accepted=True, marketing_consent=True)

		self.assertTrue(form["token"])
		team = self.team()
		for kind, version in VERSIONS.items():
			with self.subTest(text=kind):
				self.assertEqual(team[f"custom_ptr_{kind}_version"], version)
				self.assertEqual(team[f"custom_ptr_{kind}_accepted_at"], NOW)
				self.assertEqual(team[f"custom_ptr_{kind}_accepted_ip"], IP)
		self.assertEqual(team["custom_ptr_marketing_consent"], 1)
		self.assertEqual(team["custom_ptr_marketing_consent_version"], "2026-12-04")
		self.assertEqual(team["custom_ptr_marketing_consent_at"], NOW)
		self.assertEqual(team["custom_ptr_marketing_consent_ip"], IP)


class PaymentWithoutAcceptance(TermsCase):
	"""CC-P214-B: without the acceptance the server does not open the payment."""

	def test_missing_or_false_acceptance_opens_no_payment(self):
		for consent in ({}, {"terms_accepted": False}, {"terms_accepted": "true"}, {"terms_accepted": 1}):
			with self.subTest(consent=consent):
				with self.assertRaises(self.terms.TermsNotAcceptedError):
					self.checkout(**consent)
				self.assert_not_opened()

	def test_payment_without_a_web_request_address_is_refused(self):
		sys.modules["frappe"].local.request_ip = None
		with self.assertRaises(self.terms.TermsNotAcceptedError):
			self.checkout(terms_accepted=True)
		self.assert_not_opened()

	def test_marketing_yes_without_a_marketing_text_is_refused(self):
		for key in ("press_marketing_consent_url", "press_marketing_consent_version"):
			with self.subTest(missing=key):
				self.fake.conf.pop(key)
				self.reload()
				with self.assertRaises(self.terms.TermsNotAcceptedError):
					self.checkout(terms_accepted=True, marketing_consent=True)
				self.assert_not_opened()
				self.fake.conf[key] = TEXTS[key]


class TextsNotConfigured(TermsCase):
	"""CC-P214-B: a text without an address or a version closes the payment."""

	def test_each_missing_text_setting_closes_the_payment(self):
		required = [key for key in TEXTS if not key.startswith("press_marketing")]
		for key in required:
			with self.subTest(missing=key):
				self.fake.conf = {**self.conf}
				self.fake.conf.pop(key)
				self.reload()
				with self.assertRaises(self.terms.TermsUnavailableError):
					self.checkout(terms_accepted=True)
				self.assert_not_opened()

	def test_the_old_trial_notice_address_still_names_the_privacy_notice(self):
		self.fake.conf = {**self.conf, "press_trial_privacy_notice_url": TEXTS["press_privacy_notice_url"]}
		self.fake.conf.pop("press_privacy_notice_url")
		self.reload()

		self.checkout(terms_accepted=True)

		self.assertEqual(self.team()["custom_ptr_privacy_notice_version"], "2026-12-03")


class EmptyMarketingBox(TermsCase):
	"""CC-P214-C: an empty marketing box is kept as "No" with its own fields."""

	def test_missing_or_false_marketing_box_is_kept_as_no(self):
		for consent in ({"terms_accepted": True}, {"terms_accepted": True, "marketing_consent": False}):
			with self.subTest(consent=consent):
				# CC-P213: a payment also needs the team's billing address in the team country.
				self.fake.records["Team"]["team-a"] = {
					"user": "owner@example.test",
					"billing_address": "address-a",
					"country": "Türkiye",
				}
				self.fake.records.pop(PAYMENT, None)
				self.fake.commit()

				self.checkout(**consent)

				team = self.team()
				self.assertEqual(team["custom_ptr_marketing_consent"], 0)
				self.assertEqual(team["custom_ptr_marketing_consent_version"], "2026-12-04")
				self.assertEqual(team["custom_ptr_marketing_consent_at"], NOW)
				self.assertEqual(team["custom_ptr_marketing_consent_ip"], IP)
				# The required texts are kept the same way as with a ticked marketing box.
				self.assertEqual(team["custom_ptr_privacy_notice_version"], "2026-12-03")

	def test_marketing_box_must_be_yes_or_no(self):
		with self.assertRaises(self.terms.TermsNotAcceptedError):
			self.checkout(terms_accepted=True, marketing_consent="yes")
		self.assert_not_opened()


if __name__ == "__main__":
	unittest.main()
