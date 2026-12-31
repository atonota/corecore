# SPDX-License-Identifier: AGPL-3.0
"""CC-P290: the payment methods of a market and the payment provider interface.

The tests call the product endpoints ``press_tr.api.billing.list_payment_methods`` and
``press_tr.api.billing.start_plan_checkout``. The provider notice goes through
``press_tr.payment_providers.PaymentService``, the same path a real provider notice takes.

The open methods come from ``press_tr/config/payment_methods.json``. The ``payment_providers``
site setting maps a provider name to its class. A test site writes the fake provider there. The
fake provider never reaches a payment company. A fake iyzico server stands in for iyzico.

The expected values come from the task:

- CC-P290-A: the ``TR`` market lists the card and the installment methods.
- CC-P290-B: a payment with a closed method gets 422 and a machine-readable code.
- CC-P290-C: a success notice of the fake provider gives the plan right once.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p290.py' -v
"""

import importlib
import json
import sys
import unittest
from datetime import date
from decimal import Decimal
from typing import ClassVar
from unittest.mock import patch

from iyzico_stubs import NOW, Rejected, load_file
from test_cc_p173 import DETAILS, OTHER_REQUEST_ID, PLAN, PLAN_PRICE, REQUEST_ID, PlanCheckoutCase

PaymentMethodsAccessTests = load_file("press_tr/api/test_billing.py").PaymentMethodsAccessTests

FAKE_PROVIDER = "press_tr.fake_payment_provider.FakePaymentProvider"
PERIOD = "PTR Subscription Period"


class FakeCache:
	"""Stands in for ``frappe.cache``. The fake provider keeps the reported state there."""

	def __init__(self):
		self.values = {}

	def get_value(self, key):
		return self.values.get(key)

	def set_value(self, key, cached, expires_in_sec=None):
		self.values[key] = cached


class PaymentMethodsCase(PlanCheckoutCase):
	# The site setting of the test site: the iyzico slot uses the fake provider.
	PROVIDERS: ClassVar[dict | None] = {"iyzico": FAKE_PROVIDER}

	def setUp(self):
		# Other suites may have imported another press_tr package. These tests load the app copy.
		patcher = patch.dict(sys.modules)
		patcher.start()
		self.addCleanup(patcher.stop)
		for name in [name for name in sys.modules if name == "press_tr" or name.startswith("press_tr.")]:
			del sys.modules[name]
		super().setUp()
		self.fake.conf["allow_tests"] = 1
		if self.PROVIDERS is not None:
			self.fake.conf["payment_providers"] = json.dumps(self.PROVIDERS)
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)
		self.fake_frappe.cache = FakeCache()
		self.providers = sys.modules["press_tr.payment_providers"]
		self.terms = sys.modules["press_tr.terms"]
		self.fake_provider = importlib.import_module("press_tr.fake_payment_provider")

	def list_methods(self, **fields):
		# Frappe passes only the named parameters. The team check reads the whole request form.
		self.customer.form = dict(fields)
		return self.billing.list_payment_methods(market=fields.get("market"))

	def periods(self):
		return self.fake.committed.get(PERIOD, {})


class Access(PaymentMethodsAccessTests, PaymentMethodsCase):
	pass


class MarketMethods(PaymentMethodsCase):
	"""CC-P290-A: the open methods of a market come from the setting file."""

	def test_tr_market_lists_card_and_installment(self):
		answer = self.list_methods(market="TR")

		self.assertEqual(answer["market"], "TR")
		self.assertEqual([row["method"] for row in answer["methods"]], ["card", "installment"])
		self.assertEqual({row["provider"] for row in answer["methods"]}, {"iyzico"})

	def test_market_code_is_trimmed_and_upper_case(self):
		self.assertEqual(self.list_methods(market=" tr ")["market"], "TR")

	def test_closed_market_is_refused_with_a_code(self):
		# CC-P357: every two letter country code is open, Paddle serves the others. A value that
		# is not a country code stays closed.
		with self.assertRaises(self.providers.PaymentMarketClosedError) as caught:
			self.list_methods(market="DEU")

		self.assertEqual(caught.exception.http_status_code, 422)
		error = self.fake_frappe.local.response["payment_error"]
		self.assertEqual(error["code"], "PaymentMarketClosed")
		self.assertEqual(error["market"], "DEU")


class ClosedMethod(PaymentMethodsCase):
	"""CC-P290-B: a payment with a closed method is refused before a record is written."""

	def test_closed_method_gets_422_and_a_code(self):
		with self.assertRaises(self.providers.PaymentMethodClosedError) as caught:
			self.start(plan=PLAN, market="TR", method="bank_transfer")

		self.assertEqual(caught.exception.http_status_code, 422)
		error = self.fake_frappe.local.response["payment_error"]
		self.assertEqual(error["code"], "PaymentMethodClosed")
		self.assertEqual(error["market"], "TR")
		self.assertEqual(error["method"], "bank_transfer")
		self.assertEqual(error["open_methods"], ["card", "installment"])
		self.assertEqual(self.payments(), {})
		self.assertEqual(self.server.calls, [])

	def test_method_of_a_closed_market_is_refused(self):
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.start(plan=PLAN, market="DEU", method="card")

		self.assertEqual(self.payments(), {})

	def test_open_method_starts_the_payment(self):
		form = self.start(plan=PLAN, market="TR", method="installment", details=DETAILS)

		self.assertEqual(form["status"], "Pending")
		record = self.payments()[form["conversation_id"]]
		self.assertEqual(record["provider"], "iyzico")
		self.assertEqual(str(record["amount"]), PLAN_PRICE)
		# The fake provider sits in the iyzico slot, so iyzico is never called.
		self.assertEqual(self.server.calls, [])


class FakeProviderSuccess(PaymentMethodsCase):
	"""CC-P290-C: the fake provider reports a successful payment. The plan right opens once."""

	def test_success_notice_gives_the_plan_right_once(self):
		form = self.start(plan=PLAN, market="TR", method="card")
		name = form["conversation_id"]

		first = self.fake_provider.report_payment(name, "SUCCESS")
		second = self.fake_provider.report_payment(name, "SUCCESS")

		self.assertEqual(first, "SUCCESS")
		self.assertEqual(second, "SUCCESS")
		(period,) = self.periods().values()
		self.assertEqual(period["team"], "team-a")
		self.assertEqual(period["plan"], PLAN)
		self.assertEqual(period["payment_record"], name)
		self.assertEqual(period["period_start"], date(2026, 11, 30))
		self.assertEqual(len(self.fake.mails), 1)
		record = self.payments()[name]
		self.assertEqual(record["status"], "SUCCESS")
		self.assertEqual(str(record["amount_paid"]), PLAN_PRICE)
		self.assertEqual(self.status(name)["status"], "SUCCESS")

	def test_failed_notice_gives_nothing(self):
		form = self.start(plan=PLAN, market="TR", method="card")

		self.assertEqual(self.fake_provider.report_payment(form["conversation_id"], "Failed"), "Failed")
		self.assertEqual(self.fake_provider.report_payment(form["conversation_id"], "SUCCESS"), "Failed")

		self.assertEqual(self.periods(), {})
		self.assertEqual(self.fake.mails, [])

	def test_same_key_with_another_method_keeps_one_payment(self):
		form = self.start(plan=PLAN, market="TR", method="card")
		again = self.start(plan=PLAN, market="TR", method="installment")

		self.assertEqual(again["conversation_id"], form["conversation_id"])
		self.assertEqual(len(self.payments()), 1)
		other = self.start(key=OTHER_REQUEST_ID, plan=PLAN, market="TR", method="card")
		self.assertNotEqual(other["conversation_id"], form["conversation_id"])


class FakeProviderGuard(PaymentMethodsCase):
	"""The fake provider gives a plan without money. It works only where tests are allowed."""

	def setUp(self):
		super().setUp()
		self.fake.conf.pop("allow_tests")
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)

	def test_fake_provider_is_refused_without_allow_tests(self):
		with self.assertRaises(self.providers.PaymentProviderUnavailableError):
			self.start(plan=PLAN, market="TR", method="card")

		self.assertEqual(self.payments(), {})


class ProviderSetting(PaymentMethodsCase):
	"""Without the site setting the iyzico provider serves the iyzico methods."""

	PROVIDERS: ClassVar[dict | None] = None

	def test_iyzico_is_the_default_provider(self):
		form = self.start(plan=PLAN, market="TR", method="card", details=DETAILS)

		self.assertTrue(form["token"].startswith("token-"))
		self.assertEqual(len(self.initialize_calls()), 1)
		# The iyzico provider asks iyzico for the state and settles the payment once.
		service = self.providers.PaymentService.default()
		self.assertEqual(service.confirm(form["conversation_id"]), "SUCCESS")
		self.assertEqual(service.confirm(form["conversation_id"]), "SUCCESS")
		self.assertEqual(len(self.periods()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_old_request_without_method_still_uses_iyzico_card(self):
		form = self.start(plan=PLAN, details=DETAILS)

		self.assertEqual(len(self.initialize_calls()), 1)
		self.assertEqual(form["status"], "Pending")

	def test_class_outside_press_tr_is_refused(self):
		registry = self.providers.ProviderRegistry({"iyzico": "os.system"})
		with self.assertRaises(self.providers.PaymentProviderUnavailableError):
			registry.get("iyzico")

	def test_abstract_provider_class_is_refused(self):
		registry = self.providers.ProviderRegistry({"iyzico": "press_tr.payment_providers.PaymentProvider"})
		with self.assertRaises(self.providers.PaymentProviderUnavailableError):
			registry.get("iyzico")

	def test_broken_setting_opens_no_provider(self):
		# A typo must not send a test site's payments to iyzico without notice.
		self.fake_frappe.conf.payment_providers = '{"iyzico": '

		with self.assertRaises(self.providers.PaymentProviderUnavailableError):
			self.start(plan=PLAN, market="TR", method="card", details=DETAILS)

		self.assertEqual(self.payments(), {})
		self.assertEqual(self.server.calls, [])
		self.assertEqual(self.fake.errors, ["Payment provider setting is not valid"])

	def test_class_that_is_not_a_provider_is_refused(self):
		registry = self.providers.ProviderRegistry({"iyzico": "press_tr.iyzico.PaymentMismatchError"})
		with self.assertRaises(self.providers.PaymentProviderUnavailableError):
			registry.get("iyzico")


class ContractAcceptance(PaymentMethodsCase):
	"""Every payment provider requires the main-branch contract acceptance before starting payment."""

	def start_without_default_consent(self, **fields):
		payload = {"plan": PLAN, "market": "TR", "method": "card", **fields}
		self.customer.form = dict(payload)
		self.fake.request.headers = {"Idempotency-Key": REQUEST_ID}
		return self.billing.start_plan_checkout(**payload)

	def team_row(self):
		return self.fake.committed["Team"]["team-a"]

	def test_fake_provider_refuses_checkout_without_contract_acceptance(self):
		for consent in ({}, {"terms_accepted": False}, {"terms_accepted": "true"}):
			with self.subTest(consent=consent):
				with self.assertRaises(self.terms.TermsNotAcceptedError) as caught:
					self.start_without_default_consent(**consent)
				self.assertEqual(caught.exception.http_status_code, 417)
				self.assertEqual(self.payments(), {})
				self.assertNotIn("custom_ptr_distance_sales_contract_version", self.team_row())

	def test_fake_provider_direct_call_also_requires_contract_acceptance(self):
		provider = self.fake_provider.FakePaymentProvider("iyzico")
		for accepted_flag in (False, None, "true"):
			request = self.providers.PaymentRequest(
				team="team-a",
				idempotency_key=REQUEST_ID,
				amount=Decimal(PLAN_PRICE),
				plan=PLAN,
				method="card",
				terms_accepted=accepted_flag,
			)
			with self.subTest(accepted_flag=accepted_flag):
				with self.assertRaises(self.terms.TermsNotAcceptedError):
					provider.start_payment(request)
				self.assertEqual(self.payments(), {})

	def test_fake_provider_saves_contract_acceptance_on_team(self):
		form = self.start_without_default_consent(terms_accepted=True)

		self.assertEqual(form["status"], "Pending")
		team = self.team_row()
		self.assertEqual(team["custom_ptr_distance_sales_contract_version"], "2026-12-01")
		self.assertEqual(team["custom_ptr_preliminary_information_version"], "2026-12-02")
		self.assertEqual(team["custom_ptr_privacy_notice_version"], "2026-12-03")
		self.assertEqual(team["custom_ptr_distance_sales_contract_accepted_at"], NOW)
		self.assertEqual(team["custom_ptr_distance_sales_contract_accepted_ip"], "192.0.2.10")
		self.assertEqual(team["custom_ptr_marketing_consent"], 0)

	def test_fake_provider_checks_billing_address_and_store_card_reuse(self):
		self.fake.records["Team"]["team-a"]["billing_address"] = None
		with self.assertRaises(Rejected):
			self.start(plan=PLAN, market="TR", method="card")
		self.assertEqual(self.payments(), {})

		self.fake.records["Team"]["team-a"]["billing_address"] = "address-a"
		self.fake.commit()
		self.start(plan=PLAN, market="TR", method="card", store_card=True)
		with self.assertRaises(self.iyzico.IdempotencyKeyReusedError):
			self.start(plan=PLAN, market="TR", method="card", store_card=False)

	def test_every_registered_provider_requires_contract_acceptance(self):
		started_calls = []

		class StubProvider(self.providers.PaymentProvider):
			methods = frozenset({"card"})

			def start_payment(self, request):
				started_calls.append(request.idempotency_key)
				return {"conversation_id": "conv-stub"}

			def payment_status(self, conversation_id):
				return self.providers.PaymentState(status="Pending")

		class StubRegistry:
			def get(self, name):
				return StubProvider(name)

		service = self.providers.PaymentService(self.providers.MethodCatalog.from_file(), StubRegistry())
		request = self.providers.PaymentRequest(
			team="team-a",
			idempotency_key=REQUEST_ID,
			amount=Decimal(PLAN_PRICE),
			plan=PLAN,
			method="card",
			terms_accepted=False,
		)
		with self.assertRaises(self.terms.TermsNotAcceptedError):
			service.start("TR", request)
		self.assertEqual(started_calls, [])


if __name__ == "__main__":
	unittest.main()
