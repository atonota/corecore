# SPDX-License-Identifier: AGPL-3.0
"""CC-P357: Paddle takes the payment in markets outside Turkey. Paddle is the merchant of record.

The tests call the product endpoints ``press_tr.api.billing.list_payment_methods``,
``press_tr.api.billing.start_plan_checkout`` and ``press_tr.api.billing.paddle_webhook``.

A fake Paddle server stands in for Paddle. It reads its answers from
``fixtures/paddle/sandbox.json``, made-up answers in the shape of the Paddle Billing API. A fake
iyzico server stands in for iyzico. The tests never reach a payment company and use fake keys.

The notification signature is computed here from Paddle's documented format, not from the code
under test: ``Paddle-Signature: ts=<seconds>;h1=<hex>``, HMAC-SHA256 with the notification secret
over ``<seconds>:<raw body>``.

The expected values come from the task:

- CC-P357-A: a customer in Germany pays. The payment goes to Paddle and the plan right opens.
- CC-P357-B: a notification with a wrong signature comes. It is refused.
- CC-P357-C: a customer in Turkey pays. The payment still goes to iyzico.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p357.py' -v
"""

import copy
import hashlib
import hmac
import importlib
import json
import sys
import time
import unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

from iyzico_stubs import NOW, FakeResponse, load_file
from test_cc_p173 import DETAILS, OTHER_REQUEST_ID, PLAN, PLAN_PRICE, REQUEST_ID
from test_cc_p290 import PaymentMethodsCase

PaddleWebhookAccessTests = load_file("press_tr/api/test_billing.py").PaddleWebhookAccessTests

FIXTURE = json.loads((Path(__file__).parent / "fixtures/paddle/sandbox.json").read_text(encoding="utf-8"))
PADDLE_URL = "https://sandbox-api.paddle.com"
# Fake values only. They are not Paddle keys.
PADDLE_CONF = {
	"paddle_api_key": "sandbox-fake-paddle-api-key",
	"paddle_webhook_secret": "sandbox-fake-paddle-notification-secret",
	"paddle_base_url": PADDLE_URL,
}
# The US dollar price of the Site Plan record in test_cc_p173.
PLAN_PRICE_USD = Decimal("400.00")
PERIOD = "PTR Subscription Period"
NOW_DAY = NOW.date()
JSON_NULL = object()


def sign(raw: bytes, secret=PADDLE_CONF["paddle_webhook_secret"], timestamp=None) -> str:
	timestamp = int(time.time()) if timestamp is None else timestamp
	digest = hmac.new(secret.encode(), f"{timestamp}:".encode() + raw, hashlib.sha256).hexdigest()
	return f"ts={timestamp};h1={digest}"


class FakePaddle:
	"""A fake Paddle API. Its answers come from the sandbox fixture file."""

	def __init__(self):
		self.transactions = {}
		self.calls = []
		self.status = "completed"
		# Paddle's tax for a buyer in Germany. Paddle works it out, press_tr never does.
		self.tax_cents = "7600"
		# A discount code that the buyer typed on Paddle's page.
		self.discount_cents = "0"
		# Paddle's own fee for the payment. Paddle reports it in the transaction totals.
		self.fee_cents = "2030"
		# A request that does not answer in time.
		self.timeout = False
		# Refunds and chargebacks of the transaction (``include=adjustments``).
		self.adjustments = []

	def post(self, url, headers=None, **options):
		path = url.removeprefix(PADDLE_URL)
		body = json.loads(options["data"])
		self.calls.append(("POST", path, body, headers or {}))
		if self.timeout:
			raise sys.modules["requests"].RequestException("read timed out")
		if path != "/transactions":
			return FakeResponse({"error": {"code": "not_found"}}, 404)
		transaction_id = f"txn_01j{len(self.transactions) + 1:023d}"
		self.transactions[transaction_id] = body
		answer = copy.deepcopy(FIXTURE["create_transaction"])
		answer["data"].update(id=transaction_id, custom_data=body["custom_data"])
		answer["data"]["checkout"]["url"] = (
			f"https://sandbox-pay.paddle.io/hsc_01jfake?_ptxn={transaction_id}"
		)
		return FakeResponse(answer, 201)

	def get(self, url, headers=None, **_options):
		path = url.removeprefix(PADDLE_URL)
		self.calls.append(("GET", path, None, headers or {}))
		transaction_id, _mark, query = path.removeprefix("/transactions/").partition("?")
		sent = self.transactions.get(transaction_id)
		if sent is None:
			return FakeResponse({"error": {"code": "not_found"}}, 404)
		answer = copy.deepcopy(FIXTURE["get_transaction"])
		subtotal = sent["items"][0]["price"]["unit_price"]["amount"]
		answer["data"].update(id=transaction_id, status=self.status, custom_data=sent["custom_data"])
		# Paddle sends the adjustments only when the transaction has some. ``None`` leaves them out,
		# ``JSON_NULL`` sends ``"adjustments": null``.
		if query == "include=adjustments" and self.adjustments is not None:
			answer["data"]["adjustments"] = (
				None if self.adjustments is JSON_NULL else copy.deepcopy(self.adjustments)
			)
		paid = str(int(subtotal) - int(self.discount_cents) + int(self.tax_cents))
		answer["data"]["details"]["totals"].update(
			subtotal=subtotal,
			discount=self.discount_cents,
			tax=self.tax_cents,
			total=paid,
			grand_total=paid,
			fee=self.fee_cents,
		)
		return FakeResponse(answer)


class CannotChangePlanError(Exception):
	"""Press's CannotChangePlan."""


class PressTrialSite:
	"""Press's ``Site.change_plan`` (Press 7a4384d5, ``site.py`` 3051-3082 and 3103).

	``can_change_plan`` refuses a trial site of a team without a card or credit balance, unless
	``ignore_card_setup`` is set. The team here has neither, as a team that paid with Paddle.
	"""

	def __init__(self):
		self.name, self.team, self.plan = "site-a", "team-a", "press-tr-trial"

	def change_plan(self, plan, ignore_card_setup=False):
		if not ignore_card_setup:
			raise CannotChangePlanError("neither a card nor enough credit balance")
		self.plan = plan


class PaddleCase(PaymentMethodsCase):
	# No site setting: the real iyzico and Paddle providers serve their methods.
	PROVIDERS: ClassVar[dict | None] = None

	def setUp(self):
		super().setUp()
		self.fake.conf.update(PADDLE_CONF)
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)
		# Frappe's "Country" records keep the ISO code in lower case.
		self.fake.records["Country"] = {
			"Germany": {"code": "de"},
			"Türkiye": {"code": "tr"},
			"Russian Federation": {"code": "ru"},
		}
		self.set_country("Germany")
		self.paddle_server = FakePaddle()
		requests = sys.modules["requests"]
		iyzico_post = requests.post

		def post(url, **options):
			if url.startswith(PADDLE_URL):
				return self.paddle_server.post(url, **options)
			return iyzico_post(url, **options)

		requests.post = post
		requests.get = self.paddle_server.get
		self.paddle = sys.modules.get("press_tr.paddle") or __import__("press_tr.paddle").paddle

	def set_country(self, country):
		self.fake.records["Team"]["team-a"]["country"] = country
		# The billing address of the team is in the same country (CC-P290 billing address check).
		self.fake.records["Address"]["address-a"]["country"] = country
		self.fake.commit()

	def notification(self, conversation_id, event_type="transaction.completed"):
		record = self.payments()[conversation_id]
		body = copy.deepcopy(FIXTURE["notification"])
		body["event_type"] = event_type
		body["data"].update(
			id=record["token"],
			custom_data={"conversation_id": conversation_id, "team": record["team"], "plan": record["plan"]},
		)
		return json.dumps(body).encode()

	def adjustment(self, conversation_id, action="refund"):
		body = {
			"event_id": f"evt_01j{action:z>23}",
			"event_type": "adjustment.created",
			"data": {
				"id": "adj_01jzzzzzzzzzzzzzzzzzzzzzz1",
				"action": action,
				"status": "approved",
				"transaction_id": self.payments()[conversation_id]["token"],
			},
		}
		return json.dumps(body).encode()

	def remove_conf(self, key):
		self.fake.conf.pop(key)
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)

	def post_webhook(self, raw, signature=None):
		self.fake.request.body = raw
		self.fake.request.headers = {"Paddle-Signature": sign(raw) if signature is None else signature}
		return self.billing.paddle_webhook()

	def paddle_calls(self, method=None):
		return [call for call in self.paddle_server.calls if method is None or call[0] == method]

	def checkout(self):
		return self.start(plan=PLAN, market="DE", method="card", details=DETAILS)


class Access(PaddleWebhookAccessTests, PaddleCase):
	pass


class GermanCustomerPaysWithPaddle(PaddleCase):
	"""CC-P357-A: a customer in Germany pays. The payment goes to Paddle and the right opens."""

	def test_germany_lists_the_paddle_card_method(self):
		answer = self.list_methods(market="DE")

		self.assertEqual(answer, {"market": "DE", "methods": [{"method": "card", "provider": "paddle"}]})

	def test_payment_goes_to_paddle_and_the_plan_right_opens(self):
		form = self.checkout()
		name = form["conversation_id"]

		# Paddle's own checkout page takes the card. iyzico is never called.
		self.assertTrue(form["payment_page_url"].startswith("https://sandbox-pay.paddle.io/"))
		self.assertEqual(form["status"], "Pending")
		self.assertEqual(self.server.calls, [])
		record = self.payments()[name]
		self.assertEqual(record["provider"], "paddle")
		self.assertEqual(record["currency"], "USD")
		self.assertEqual(record["amount"], PLAN_PRICE_USD)
		self.assertEqual(record["token"], form["token"])
		((_method, path, sent, headers),) = self.paddle_calls("POST")
		self.assertEqual(path, "/transactions")
		self.assertEqual(headers["Authorization"], "Bearer " + PADDLE_CONF["paddle_api_key"])
		(line,) = sent["items"]
		self.assertEqual(line["price"]["unit_price"], {"amount": "40000", "currency_code": "USD"})
		# The price goes without tax. Paddle adds the tax of the buyer's country.
		self.assertEqual(line["price"]["tax_mode"], "external")
		self.assertEqual(sent["custom_data"], {"conversation_id": name, "team": "team-a", "plan": PLAN})
		# No card or buyer data goes to Paddle from the server.
		self.assertNotIn("buyer", json.dumps(sent))

		answer = self.post_webhook(self.notification(name))

		self.assertEqual(answer, {"processed": True, "replayed": False, "status": "SUCCESS"})
		# Paddle's own answer is asked again before the right opens.
		self.assertEqual(
			[call[1] for call in self.paddle_calls("GET")],
			[f"/transactions/{form['token']}?include=adjustments"],
		)
		(period,) = self.periods().values()
		self.assertEqual((period["team"], period["plan"], period["payment_record"]), ("team-a", PLAN, name))
		self.assertEqual(period["payment_id"], form["token"])
		record = self.payments()[name]
		self.assertEqual(record["status"], "SUCCESS")
		# Paddle took 476.00 with its own tax. press_tr keeps the price without tax and adds no tax.
		self.assertEqual(record["amount_paid"], PLAN_PRICE_USD)
		self.assertEqual(record["transaction_amount"], PLAN_PRICE_USD)
		self.assertNotIn("Invoice", self.fake.committed)
		self.assertEqual(len(self.fake.mails), 1)
		self.assertEqual(self.status(name)["status"], "SUCCESS")
		self.assertEqual(self.status(name)["currency"], "USD")

	def test_paddle_payment_needs_the_contract_acceptance(self):
		# The decision of the task: Paddle also asks for the main branch contract acceptance.
		for consent in (False, None, "true"):
			with self.subTest(consent=consent), self.assertRaises(self.terms.TermsNotAcceptedError):
				self.start(plan=PLAN, market="DE", method="card", details=DETAILS, terms_accepted=consent)
		self.assertEqual(self.payments(), {})
		self.assertEqual(self.paddle_server.calls, [])

		self.checkout()

		team = self.fake.committed["Team"]["team-a"]
		self.assertEqual(team["custom_ptr_distance_sales_contract_version"], "2026-12-01")
		self.assertEqual(team["custom_ptr_privacy_notice_accepted_ip"], "192.0.2.10")
		self.assertEqual(len(self.paddle_calls("POST")), 1)

	def test_same_notification_twice_opens_one_right(self):
		form = self.checkout()
		raw = self.notification(form["conversation_id"])

		self.post_webhook(raw)
		second = self.post_webhook(raw)

		self.assertEqual(second, {"processed": True, "replayed": True})
		self.assertEqual(len(self.paddle_calls("GET")), 1)
		self.assertEqual(len(self.periods()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_same_key_returns_the_same_paddle_page(self):
		first = self.checkout()
		second = self.checkout()

		self.assertEqual(second, first)
		self.assertEqual(len(self.paddle_calls("POST")), 1)
		other = self.start(key=OTHER_REQUEST_ID, plan=PLAN, market="DE", method="card")
		self.assertNotEqual(other["conversation_id"], first["conversation_id"])

	def test_unpaid_transaction_gives_nothing(self):
		form = self.checkout()
		self.paddle_server.status = "ready"

		answer = self.post_webhook(self.notification(form["conversation_id"], "transaction.paid"))

		self.assertEqual(answer["status"], "Pending")
		self.assertEqual(self.periods(), {})
		self.assertEqual(self.fake.mails, [])

	def test_other_amount_goes_to_review(self):
		form = self.checkout()
		self.paddle_server.transactions[form["token"]]["items"][0]["price"]["unit_price"]["amount"] = "100"

		answer = self.post_webhook(self.notification(form["conversation_id"]))

		self.assertEqual(answer["status"], "Review")
		self.assertEqual(self.periods(), {})

	def test_discount_on_paddle_page_goes_to_review(self):
		# A discount code on Paddle's page lowers the price. The plan is not given for less.
		form = self.checkout()
		self.paddle_server.discount_cents = "10000"

		answer = self.post_webhook(self.notification(form["conversation_id"]))

		self.assertEqual(answer["status"], "Review")
		self.assertEqual(self.periods(), {})
		self.assertEqual(self.fake.mails, [])

	def test_canceled_transaction_fails_the_payment(self):
		form = self.checkout()
		self.paddle_server.status = "canceled"

		answer = self.post_webhook(self.notification(form["conversation_id"], "transaction.canceled"))

		self.assertEqual(answer["status"], "Failed")
		self.assertEqual(self.periods(), {})

	def test_team_without_country_cannot_choose_paddle(self):
		# Without a known country only the Turkish market is open, as before CC-P357.
		self.set_country(None)

		with self.assertRaises(self.providers.PaymentMarketMismatchError):
			self.checkout()

		self.assertEqual(self.paddle_server.calls, [])

	def test_unknown_address_is_refused(self):
		self.fake.conf["paddle_base_url"] = "https://paddle.attacker.example.test"
		self.fake_frappe.conf = type(self.fake_frappe.conf)(**self.fake.conf)

		# A site setting with another address is not ready, so Paddle is not offered.
		with self.assertRaises(self.paddle.PaddleUnavailableError):
			self.paddle.settings()
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.checkout()

		self.assertEqual(self.payments(), {})
		self.assertEqual(self.paddle_server.calls, [])

	def test_missing_base_url_never_falls_back_to_the_sandbox(self):
		# A live site without an address must not open the sandbox, where a test card pays.
		self.remove_conf("paddle_base_url")

		with self.assertRaises(self.paddle.PaddleUnavailableError):
			self.paddle.settings()
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.checkout()

		self.assertEqual(self.paddle_server.calls, [])

	def test_paddle_checkout_needs_the_billing_address(self):
		self.fake.records["Team"]["team-a"]["billing_address"] = None
		self.fake.commit()

		with self.assertRaises(Exception) as caught:
			self.checkout()

		self.assertIn("billing address", str(caught.exception))
		self.assertEqual(self.paddle_server.calls, [])
		self.assertEqual(self.payments(), {})

	def test_paddle_timeout_keeps_the_record_and_a_retry_works(self):
		self.paddle_server.timeout = True

		with self.assertRaises(self.paddle.PaddleUnavailableError) as caught:
			self.checkout()

		self.assertEqual(caught.exception.http_status_code, 503)
		(record,) = self.payments().values()
		self.assertIsNone(record.get("token"))
		self.paddle_server.timeout = False
		form = self.checkout()
		self.assertEqual(self.payments()[form["conversation_id"]]["token"], form["token"])
		self.assertEqual(len(self.paddle_calls("POST")), 2)

	def test_two_notices_at_the_same_time_open_one_right(self):
		# Both notices pass the first status check before either one commits.
		form = self.checkout()
		raw = self.notification(form["conversation_id"])
		self.paddle.FINAL_STATES = ()

		first = self.post_webhook(raw)
		second = self.post_webhook(raw)

		self.assertEqual((first["status"], second["status"]), ("SUCCESS", "SUCCESS"))
		self.assertEqual(len(self.periods()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_usd_record_keeps_the_lira_rate_and_the_paddle_fee(self):
		self.fake.records["PTR Exchange Rate"] = {
			"rate-1": {"source": "TCMB", "rate_date": self.fake_frappe.utils.getdate(), "rate": "35.1234"}
		}
		self.fake.commit()
		form = self.checkout()

		self.post_webhook(self.notification(form["conversation_id"]))

		record = self.payments()[form["conversation_id"]]
		self.assertEqual(Decimal(str(record["exchange_rate"])), Decimal("35.1234"))
		self.assertEqual(record["transaction_fee"], Decimal("20.30"))
		self.assertEqual(record["transaction_net"], Decimal("379.70"))

	def test_unknown_fee_and_rate_never_write_an_empty_number(self):
		# Frappe makes Currency and Float columns NOT NULL (frappe/database/schema.py 183 and 227).
		# The database refuses NULL there, so the paid plan would never open.
		set_value = self.fake.set_value

		def not_null_set_value(doctype, name, field, new_value=None, **options):
			values = field if isinstance(field, dict) else {field: new_value}
			if any(values.get(key, 0) is None for key in self.iyzico.SA11_FIELDS):
				raise RuntimeError("Column cannot be null")
			return set_value(doctype, name, field, new_value, **options)

		self.fake_frappe.db.set_value = not_null_set_value
		self.paddle_server.fee_cents = None
		form = self.checkout()

		answer = self.post_webhook(self.notification(form["conversation_id"]))

		self.assertEqual(answer["status"], "SUCCESS")
		self.assertEqual(len(self.periods()), 1)
		record = self.payments()[form["conversation_id"]]
		self.assertEqual(record["transaction_amount"], PLAN_PRICE_USD)
		for key in ("transaction_fee", "transaction_net", "exchange_rate"):
			self.assertNotIn(key, record)
		self.assertIn("Payment details missing", self.fake.errors)

	def test_one_broken_record_does_not_stop_the_operator_run(self):
		broken, good = self.checkout(), self.start(
			key=OTHER_REQUEST_ID, plan=PLAN, market="DE", method="card", details=DETAILS
		)
		for rows in (self.fake.records, self.fake.committed):
			for form in (broken, good):
				rows["PTR Iyzico Payment Record"][form["conversation_id"]]["creation"] -= timedelta(days=1)
		set_value = self.fake.set_value

		def failing_set_value(doctype, name, field, new_value=None, **options):
			if name == broken["conversation_id"] and isinstance(field, dict):
				raise RuntimeError("Column cannot be null")
			return set_value(doctype, name, field, new_value, **options)

		self.fake_frappe.db.set_value = failing_set_value

		report = self.iyzico.reconcile_payments()

		self.assertEqual(report["settled"], [good["conversation_id"]])
		self.assertEqual(report["review"], [broken["conversation_id"]])
		self.assertEqual(self.payments()[broken["conversation_id"]]["status"], "Pending")
		self.assertIn("Payment reconciliation failed", self.fake.errors)

	def test_operator_run_settles_paddle_payment_with_paddle(self):
		form = self.checkout()
		name = form["conversation_id"]
		for rows in (self.fake.records, self.fake.committed):
			rows["PTR Iyzico Payment Record"][name]["creation"] -= timedelta(days=1)

		report = self.iyzico.reconcile_payments()

		self.assertEqual(report["settled"], [name])
		# iyzico is never asked about a Paddle transaction.
		self.assertEqual(self.server.calls, [])
		self.assertEqual(len(self.paddle_calls("GET")), 1)
		self.assertEqual(len(self.periods()), 1)

	def test_refund_and_chargeback_notices_alert_the_operator(self):
		self.fake.records["Has Role"] = {
			"role-1": {"role": "System Manager", "parenttype": "User", "parent": "ops@example.test"}
		}
		self.fake.commit()
		form = self.checkout()
		self.post_webhook(self.notification(form["conversation_id"]))

		for action in ("refund", "chargeback"):
			with self.subTest(action):
				answer = self.post_webhook(self.adjustment(form["conversation_id"], action))
				self.assertEqual(answer, {"processed": True, "replayed": False, "alerted": True})
		self.assertEqual(self.fake.errors.count("Paddle refund or chargeback"), 2)
		alerts = [mail for mail in self.fake.mails if mail["recipients"] == ["ops@example.test"]]
		self.assertEqual(len(alerts), 2)

	def test_same_refund_notice_twice_mails_the_operator_once(self):
		self.fake.records["Has Role"] = {
			"role-1": {"role": "System Manager", "parenttype": "User", "parent": "ops@example.test"}
		}
		self.fake.commit()
		form = self.checkout()
		self.post_webhook(self.notification(form["conversation_id"]))
		raw = self.adjustment(form["conversation_id"])

		self.post_webhook(raw)
		second = self.post_webhook(raw)

		self.assertEqual(second, {"processed": True, "replayed": True})
		alerts = [mail for mail in self.fake.mails if mail["recipients"] == ["ops@example.test"]]
		self.assertEqual(len(alerts), 1)

	def test_refund_of_a_waiting_payment_puts_it_in_review(self):
		form = self.checkout()
		name = form["conversation_id"]
		self.paddle_server.adjustments = [{"id": "adj_01j1", "action": "refund", "status": "approved"}]

		self.post_webhook(self.adjustment(name))

		self.assertEqual(self.payments()[name]["status"], "Review")
		self.assertEqual(self.periods(), {})

	def test_operator_run_does_not_open_a_refunded_payment(self):
		form = self.checkout()
		name = form["conversation_id"]
		for rows in (self.fake.records, self.fake.committed):
			rows["PTR Iyzico Payment Record"][name]["creation"] -= timedelta(days=1)
		self.paddle_server.adjustments = [{"id": "adj_01j1", "action": "refund", "status": "approved"}]

		report = self.iyzico.reconcile_payments()

		self.assertEqual(report["review"], [name])
		self.assertEqual(self.periods(), {})

	def test_completed_notice_fills_the_fee_that_paid_lacked(self):
		self.paddle_server.fee_cents = None
		form = self.checkout()
		name = form["conversation_id"]
		self.post_webhook(self.notification(name, "transaction.paid"))
		self.assertNotIn("transaction_fee", self.payments()[name])
		self.paddle_server.fee_cents = "2030"

		answer = self.post_webhook(self.notification(name))

		self.assertEqual(answer, {"processed": True, "replayed": False, "status": "SUCCESS"})
		record = self.payments()[name]
		self.assertEqual(record["transaction_fee"], Decimal("20.30"))
		self.assertEqual(record["transaction_net"], Decimal("379.70"))
		self.assertEqual(self.post_webhook(self.notification(name)), {"processed": True, "replayed": True})
		self.assertEqual(len(self.periods()), 1)
		self.assertEqual(len(self.fake.mails), 1)

	def test_one_paid_period_moves_only_one_trial_site(self):
		trial_upgrade = importlib.import_module("press_tr.trial_upgrade")
		self.fake.records["Site Plan"]["press-tr-trial"] = {"enabled": 1, "is_trial_plan": 1}
		self.fake.records["Site"] = {
			name: {"team": "team-a", "plan": "press-tr-trial", "status": "Active"}
			for name in ("site-a", "site-b")
		}
		self.fake.commit()
		self.fake_frappe.get_roles = lambda user=None: ["Press User"]
		site_class = type("Site", (trial_upgrade.TrialUpgradeCardPolicy, PressTrialSite), {})
		first, second = site_class(), site_class()
		second.name = "site-b"
		form = self.checkout()
		self.post_webhook(self.notification(form["conversation_id"]))

		first.change_plan(PLAN)
		# Press saves the new plan of the site.
		self.fake.records["Site"]["site-a"]["plan"] = PLAN

		self.assertEqual(first.plan, PLAN)
		self.assertTrue(second.change_plan(PLAN)["card_required"])
		self.assertEqual(second.plan, "press-tr-trial")

	def test_paid_period_lets_the_trial_site_move_to_the_plan(self):
		# Paddle keeps no card for press_tr. The paid period of the plan is the proof.
		trial_upgrade = importlib.import_module("press_tr.trial_upgrade")
		self.fake.records["Site Plan"]["press-tr-trial"] = {"enabled": 1, "is_trial_plan": 1}
		self.fake.commit()
		self.fake_frappe.get_roles = lambda user=None: ["Press User"]
		site = SimpleNamespace(name="site-a", team="team-a", plan="press-tr-trial")
		self.assertTrue(trial_upgrade.needs_card(site, PLAN))
		form = self.checkout()

		self.post_webhook(self.notification(form["conversation_id"]))

		self.assertFalse(trial_upgrade.needs_card(site, PLAN))
		# The paid period opens only its own plan.
		self.assertTrue(trial_upgrade.needs_card(site, "press-tr-growth"))

	def test_paid_period_passes_press_plan_change_without_a_card(self):
		trial_upgrade = importlib.import_module("press_tr.trial_upgrade")
		self.fake.records["Site Plan"]["press-tr-trial"] = {"enabled": 1, "is_trial_plan": 1}
		self.fake.commit()
		self.fake_frappe.get_roles = lambda user=None: ["Press User"]
		site_class = type("Site", (trial_upgrade.TrialUpgradeCardPolicy, PressTrialSite), {})
		site = site_class()
		self.assertTrue(site.change_plan(PLAN)["card_required"])
		form = self.checkout()

		self.post_webhook(self.notification(form["conversation_id"]))
		site.change_plan(PLAN)

		self.assertEqual(site.plan, PLAN)
		# The paid period skips Press's card check only for its own plan.
		site.plan = "press-tr-trial"
		self.assertTrue(site.change_plan("press-tr-growth")["card_required"])
		self.assertEqual(site.plan, "press-tr-trial")

	def test_payment_without_an_adjustments_field_opens_the_plan(self):
		# Paddle: "Only included where a transaction has adjustments" (get-transaction, include).
		self.paddle_server.adjustments = None
		form = self.checkout()

		answer = self.post_webhook(self.notification(form["conversation_id"]))

		self.assertEqual(answer["status"], "SUCCESS")
		self.assertEqual(len(self.periods()), 1)

	def test_payment_with_null_adjustments_opens_the_plan(self):
		self.paddle_server.adjustments = JSON_NULL
		form = self.checkout()

		answer = self.post_webhook(self.notification(form["conversation_id"]))

		self.assertEqual(answer["status"], "SUCCESS")
		self.assertEqual(len(self.periods()), 1)


class TrialSiteUsesItsOwnPeriod(PaddleCase):
	"""One paid period moves one trial site. The move writes the site into the period."""

	def setUp(self):
		super().setUp()
		self.trial_upgrade = importlib.import_module("press_tr.trial_upgrade")
		self.fake.records["Site Plan"]["press-tr-trial"] = {"enabled": 1, "is_trial_plan": 1}
		self.fake.records["Site"] = {}
		self.fake.commit()
		self.fake_frappe.get_roles = lambda user=None: ["Press User"]

	def site(self, name, team="team-a", plan="press-tr-trial", press=PressTrialSite):
		self.fake.records["Site"][name] = {"team": team, "plan": plan, "status": "Active"}
		site = type("Site", (self.trial_upgrade.TrialUpgradeCardPolicy, press), {})()
		site.name, site.team = name, team
		return site

	def buy_period(self):
		form = self.checkout()
		self.post_webhook(self.notification(form["conversation_id"]))
		return form["conversation_id"]

	def period_sites(self):
		return [row.get("site") for row in self.fake.records[PERIOD].values()]

	def test_new_payment_moves_a_trial_site_beside_a_site_whose_period_ended(self):
		self.site("site-a", plan=PLAN)
		ended = NOW_DAY - timedelta(days=40)
		self.fake.records[PERIOD] = {
			"old": {"team": "team-a", "plan": PLAN, "period_start": ended, "period_end": ended}
		}
		second = self.site("site-b")
		self.buy_period()

		second.change_plan(PLAN)

		self.assertEqual(second.plan, PLAN)
		self.assertIn("site-b", self.period_sites())

	def test_one_parent_payment_moves_one_child_team_site(self):
		for child in ("child-1", "child-2"):
			self.fake.records["Team"][child] = {"parent_team": "team-a", "country": "Germany"}
		first, second = self.site("site-1", team="child-1"), self.site("site-2", team="child-2")
		self.buy_period()

		first.change_plan(PLAN)

		self.assertEqual(first.plan, PLAN)
		self.assertTrue(second.change_plan(PLAN)["card_required"])
		self.assertEqual(second.plan, "press-tr-trial")

	def test_two_requests_at_once_use_the_period_once(self):
		first, second = self.site("site-a"), self.site("site-b")
		self.buy_period()
		locks = []
		get_value = self.fake_frappe.db.get_value

		def locking_get_value(doctype, filters, field, **options):
			if options.get("for_update"):
				locks.append(doctype)
			return get_value(doctype, filters, field, **options)

		self.fake_frappe.db.get_value = locking_get_value
		# Press has not saved the plan of the first site when the second request reads it.
		first.change_plan(PLAN)
		get_all = self.fake_frappe.get_all
		# The second request listed the period before the first one wrote its site.
		self.fake_frappe.get_all = lambda doctype, **options: [
			{**row, "site": None} for row in get_all(doctype, **options)
		]

		self.assertTrue(second.change_plan(PLAN)["card_required"])
		self.assertEqual((first.plan, second.plan), (PLAN, "press-tr-trial"))
		self.assertEqual(self.period_sites(), ["site-a"])
		self.assertEqual(locks, [PERIOD, PERIOD])

	def test_refused_move_leaves_the_period_free(self):
		class RefusingPress(PressTrialSite):
			def change_plan(self, plan, ignore_card_setup=False):
				raise CannotChangePlanError("the server is busy")

		refused = self.site("site-a", press=RefusingPress)
		self.buy_period()

		with self.assertRaises(CannotChangePlanError):
			refused.change_plan(PLAN)

		self.assertEqual(self.period_sites(), [None])
		later = self.site("site-b")
		later.change_plan(PLAN)
		self.assertEqual(later.plan, PLAN)

	def test_every_trial_move_records_its_period(self):
		"""Card, operator and period moves; a deleted card, an archived site and an ended period."""
		cards = importlib.import_module("press_tr.iyzico").STORED_CARD_DOCTYPE
		records = self.fake.records

		def save_move(site, plan):
			records["Site"][site.name]["plan"] = plan
			records["Site Plan Change"][f"spc-{site.name}"] = {
				"site": site.name,
				"to_plan": plan,
				"creation": NOW + timedelta(days=1),
			}

		class RecordingPress(PressTrialSite):
			def change_plan(self, plan, ignore_card_setup=False):
				super().change_plan(plan, ignore_card_setup=ignore_card_setup)
				save_move(self, plan)

		class CardPress(PressTrialSite):
			# Press skips its card check for a system user and for a team with a card.
			def change_plan(self, plan, ignore_card_setup=False):
				self.plan = plan
				save_move(self, plan)

		before, end, ended = NOW - timedelta(days=1), NOW_DAY + timedelta(days=30), NOW_DAY - timedelta(days=1)
		# path of site-a, periods, then, site-b moves without card, period holders
		table = [
			("card", ("p-1",), "delete card", False, ["site-a"]),
			("operator", ("p-1",), None, False, ["site-a"]),
			("period", ("p-1",), None, False, ["site-a"]),
			("card", (), None, False, []),
			("operator", (), None, False, []),
			("card", ("p-1",), "archive", True, ["site-b"]),
			("period", ("p-1",), "archive", True, ["site-b"]),
			# (a) site-a took p-1 and p-1 ended, p-2 is valid and empty: site-b moves and takes p-2.
			("period", ("p-2", "p-1"), "end p-1", True, ["site-b", "site-a"]),
			# (b) site-a took p-1, operator moved site-c with no period, site-a was archived: site-b moves.
			("period", ("p-1",), "operator site-c then archive", True, ["site-b"]),
			# (c) p-1 is written to active site-a: site-b cannot move without a card.
			(None, ("p-1",), "held by active site-a", False, ["site-a"]),
		]
		for path, period_names, then, b_moves, holders in table:
			with self.subTest(path=path, periods=period_names, then=then):
				records.update({"Site": {}, PERIOD: {}, cards: {}, "Site Plan Change": {}})
				for name in period_names:
					records[PERIOD][name] = {
						"team": "team-a",
						"plan": PLAN,
						"period_start": NOW_DAY,
						"period_end": end,
						"creation": before if name == "p-1" else NOW,
					}
				first = self.site("site-a", press=RecordingPress if path == "period" else CardPress)
				second = self.site("site-b")
				if path:
					if path == "card":
						records[cards]["card-1"] = {"team": "team-a"}
					roles = ["System Manager"] if path == "operator" else ["Press User"]
					self.fake_frappe.get_roles = lambda user=None, roles=roles: roles
					first.change_plan(PLAN)
					self.assertEqual(first.plan, PLAN)
				if then == "end p-1":
					records[PERIOD]["p-1"].update(period_start=ended, period_end=ended)
				elif then == "operator site-c then archive":
					self.fake_frappe.get_roles = lambda user=None: ["System Manager"]
					third = self.site("site-c", press=CardPress)
					third.change_plan(PLAN)
					records["Site"]["site-a"]["status"] = "Archived"
				elif then == "archive":
					records["Site"]["site-a"]["status"] = "Archived"
				elif then == "held by active site-a":
					records["Site"]["site-a"]["plan"] = PLAN
					records[PERIOD]["p-1"]["site"] = "site-a"
				records[cards] = {}
				self.fake_frappe.get_roles = lambda user=None: ["Press User"]

				answer = second.change_plan(PLAN)

				self.assertEqual(second.plan == PLAN, b_moves)
				self.assertEqual(bool(answer and answer.get("card_required")), not b_moves)
				self.assertEqual(self.period_sites(), holders)
		for removed in ("PLAN_CHANGE_DOCTYPE", "moved_at", "legacy_sites"):
			self.assertFalse(hasattr(self.trial_upgrade, removed), removed)


class PaddleNotSetUp(PaddleCase):
	"""Without the Paddle keys a team abroad pays as before CC-P357, with iyzico."""

	def setUp(self):
		super().setUp()
		self.remove_conf("paddle_api_key")

	def test_paddle_is_not_listed_without_its_keys(self):
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.list_methods(market="DE")

	def test_team_abroad_still_pays_with_iyzico(self):
		for key, fields in ((REQUEST_ID, {}), (OTHER_REQUEST_ID, {"market": "TR", "method": "card"})):
			with self.subTest(fields):
				form = self.start(key=key, plan=PLAN, details=DETAILS, **fields)
				self.assertEqual(self.payments()[form["conversation_id"]]["currency"], "TRY")
		self.assertEqual(len(self.initialize_calls()), 2)
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.start(key=OTHER_REQUEST_ID, plan=PLAN, market="DE", method="card", details=DETAILS)
		self.assertEqual(self.paddle_server.calls, [])


class InvalidSignatureIsRefused(PaddleCase):
	"""CC-P357-B: a notification with a wrong signature is refused before anything changes."""

	def assert_nothing_changed(self, name):
		self.assertEqual(self.payments()[name]["status"], "Pending")
		self.assertEqual(self.paddle_calls("GET"), [])
		self.assertEqual(self.periods(), {})
		self.assertEqual(self.fake.mails, [])

	def test_wrong_signatures_are_refused(self):
		form = self.checkout()
		name = form["conversation_id"]
		raw = self.notification(name)
		old = int(time.time()) - 3600
		cases = {
			"other secret": sign(raw, secret="another-secret"),
			"changed body": sign(raw.replace(b"completed", b"completeD")),
			"old time": sign(raw, timestamp=old),
			"no hash": f"ts={int(time.time())}",
			"empty": "",
		}
		for label, signature in cases.items():
			with self.subTest(label), self.assertRaises(self.iyzico.InvalidSignatureError) as caught:
				self.post_webhook(raw, signature)
			self.assertEqual(caught.exception.http_status_code, 401)

		self.assert_nothing_changed(name)

	def test_malformed_signature_header_gets_401_not_500(self):
		form = self.checkout()
		raw = self.notification(form["conversation_id"])
		now = int(time.time())
		for header in (f"ts={now};h1=\u011f\u011f", "ts=\u00b2;h1=00", f"ts={now};h1=" + "A" * 64):
			with self.subTest(header), self.assertRaises(self.iyzico.InvalidSignatureError) as caught:
				self.post_webhook(raw, header)
			self.assertEqual(caught.exception.http_status_code, 401)

		self.assert_nothing_changed(form["conversation_id"])

	def test_signed_notice_for_another_transaction_is_refused(self):
		form = self.checkout()
		body = json.loads(self.notification(form["conversation_id"]))
		body["data"]["id"] = "txn_01j99999999999999999999999"

		with self.assertRaises(self.iyzico.PaymentMismatchError):
			self.post_webhook(json.dumps(body).encode())

		self.assert_nothing_changed(form["conversation_id"])


class TurkishCustomerStaysWithIyzico(PaddleCase):
	"""CC-P357-C: a customer in Turkey pays. The payment still goes to iyzico."""

	def setUp(self):
		super().setUp()
		self.set_country("Türkiye")

	def test_turkish_team_cannot_choose_paddle(self):
		# The market comes from the team's country. A Turkish team that sends DE is refused.
		with self.assertRaises(self.providers.PaymentMarketMismatchError) as caught:
			self.start(plan=PLAN, market="DE", method="card", details=DETAILS)

		self.assertEqual(caught.exception.http_status_code, 422)
		error = self.fake_frappe.local.response["payment_error"]
		self.assertEqual(
			(error["code"], error["market"], error["team_market"]), ("PaymentMarketMismatch", "DE", "TR")
		)
		self.assertEqual(self.paddle_server.calls, [])
		self.assertEqual(self.payments(), {})

	def test_old_panel_request_of_a_turkish_team_uses_iyzico(self):
		form = self.start(plan=PLAN, details=DETAILS)

		self.assertEqual(len(self.initialize_calls()), 1)
		self.assertEqual(self.paddle_server.calls, [])
		self.assertEqual(self.payments()[form["conversation_id"]]["currency"], "TRY")

	def test_turkey_payment_goes_to_iyzico(self):
		form = self.start(plan=PLAN, market="TR", method="card", details=DETAILS)

		self.assertEqual(len(self.initialize_calls()), 1)
		self.assertEqual(self.paddle_server.calls, [])
		record = self.payments()[form["conversation_id"]]
		self.assertEqual(self.providers.record_provider(form["conversation_id"]), "iyzico")
		self.assertEqual(record["currency"], "TRY")
		self.assertEqual(str(record["amount"]), PLAN_PRICE)
		self.assertEqual(
			[row["provider"] for row in self.list_methods(market="TR")["methods"]], ["iyzico", "iyzico"]
		)

	def test_broken_iyzico_record_does_not_stop_the_operator_run(self):
		broken = self.start(plan=PLAN, market="TR", method="card", details=DETAILS)
		good = self.start(key=OTHER_REQUEST_ID, plan=PLAN, market="TR", method="card", details=DETAILS)
		for rows in (self.fake.records, self.fake.committed):
			for form in (broken, good):
				rows["PTR Iyzico Payment Record"][form["conversation_id"]]["creation"] -= timedelta(days=1)
		insert = self.fake.insert

		def failing_insert(document):
			if document._values().get("payment_record") == broken["conversation_id"]:
				raise RuntimeError("Lock wait timeout exceeded")
			return insert(document)

		self.fake.insert = failing_insert

		report = self.iyzico.reconcile_payments()

		self.assertEqual(report["settled"], [good["conversation_id"]])
		self.assertEqual(report["pending"], [broken["conversation_id"]])
		self.assertEqual(self.payments()[broken["conversation_id"]]["status"], "Pending")
		self.assertEqual(
			[period["payment_record"] for period in self.periods().values()], [good["conversation_id"]]
		)

	def test_russia_is_not_sent_to_paddle(self):
		# YooKassa stays the provider of Russia. It is not ready yet, so the panel lists nothing.
		self.set_country("Russian Federation")
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.list_methods(market="RU")
		# Russia has no ready method, so the answer does not list it as open.
		self.assertNotIn("RU", self.fake_frappe.local.response["payment_error"]["open_markets"])
		with self.assertRaises(self.providers.PaymentMarketClosedError):
			self.start(key=REQUEST_ID, plan=PLAN, market="RU", method="card")
		# A Russian team cannot reach Paddle by sending another market.
		with self.assertRaises(self.providers.PaymentMarketMismatchError):
			self.start(key=REQUEST_ID, plan=PLAN, market="US", method="card")

		self.assertEqual(self.paddle_server.calls, [])
		self.assertEqual(self.payments(), {})
		# The old panel request of a Russian team still pays with iyzico.
		form = self.start(key=OTHER_REQUEST_ID, plan=PLAN, details=DETAILS)
		self.assertEqual(self.payments()[form["conversation_id"]]["currency"], "TRY")


if __name__ == "__main__":
	unittest.main()
