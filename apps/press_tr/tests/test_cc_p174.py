# SPDX-License-Identifier: AGPL-3.0
"""CC-P174: a successful plan payment gives the tenant its right to use the plan.

The tests call the product entry points: ``press_tr.api.billing.iyzico_webhook``, the endpoint
iyzico calls, and ``press_tr.renewal.get_subscription_info``, the endpoint the tenant site calls
for its access decision. A fake iyzico server and a fake Press marketplace handler stand in for
the outside services. The tests never reach iyzico or Press and use fake keys only.

The expected values come from the task: the tenant sees the paid plan and the last paid day. The
"Your plan is active" email goes only after the right is open. When the right cannot be opened,
the payment stays open and the error goes to the "Error Log".
"""

import json
import sys
import unittest
from datetime import datetime
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from iyzico_stubs import FakeFrappe, FakeIyzico, load
from test_iyzico_webhook import BASE_URL, CONF, sign

REQUEST_ID = "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b"
PAYMENT = "PTR Iyzico Payment Record"
PERIOD = "PTR Subscription Period"
WEBHOOK = "PTR Iyzico Webhook Log"
PLAN = "press-tr-growth"
PRICE = "30000.00"
# The fake checkout and notification run on 30 November 2026. One month ends on 29 December 2026.
LAST_DAY = "2026-12-29"
ACCESS_ENDS_AT = datetime(2026, 12, 30, tzinfo=ZoneInfo("Europe/Istanbul")).timestamp()
PLAN_ACTIVE_SUBJECT = "Your plan is active"
# A fake app subscription key. The fake Press handler accepts any value.
APP_KEY = "fake-app-key"


def notification(token, conversation_id, reference="ref-cc-p174"):
	return {
		"iyziEventType": "CHECKOUT_FORM_AUTH",
		"iyziEventTime": 1796047200000,
		"iyziReferenceCode": reference,
		"iyziPaymentId": "pay-1",
		"token": token,
		"paymentConversationId": conversation_id,
		"merchantId": "fake-merchant",
		"status": "SUCCESS",
	}


class FakeMarketplace:
	"""Press's own answer for the app key: the old plan of the tenant, before the payment."""

	def __init__(self, team):
		self.app_subscription_doc = SimpleNamespace(team=team, nonrenewal_period_end=None)

	def get_subscription_info(self):
		return {"site": "tenant.example.test", "document_name": "app", "plan": "press-tr-trial", "enabled": 0}


class PlanRightCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF)
		self.server = FakeIyzico(BASE_URL)
		marketplace = ModuleType("press.api.developer.marketplace")
		marketplace.DeveloperApiHandler = lambda _key: FakeMarketplace("team-a")
		customer = ModuleType("press_tr.press_identity.customer")
		customer.team_admin = lambda _fields: None
		patcher = patch.dict(
			sys.modules,
			{"press.api.developer.marketplace": marketplace, "press_tr.press_identity.customer": customer},
		)
		patcher.start()
		self.addCleanup(patcher.stop)
		# Load each module fresh, in import order, so no module keeps the frappe of another test.
		self.entitlement, self.iyzico, self.billing, self.renewal = load(
			self,
			self.fake,
			self.server,
			"press_tr.entitlement",
			"press_tr.iyzico",
			"press_tr.api.billing",
			"press_tr.renewal",
		)
		sys.modules["frappe"].form_dict = {
			"cmd": "press_tr.renewal.get_subscription_info",
			"secret_key": APP_KEY,
		}

	def start_plan_payment(self):
		form = self.iyzico.start_checkout("team-a", REQUEST_ID, Decimal(PRICE), plan=PLAN, terms_accepted=True)
		body = notification(form["token"], form["conversation_id"])
		self.fake.request.body = json.dumps(body).encode()
		self.fake.request.headers = {"X-IYZ-SIGNATURE-V3": sign(body)}
		return form, self.billing.iyzico_webhook


class SuccessfulPaymentOpensTheRight(PlanRightCase):
	"""CC-P174-A: a successful payment notice makes the tenant see the new plan and its last day."""

	def test_successful_payment_returns_new_plan_and_last_day(self):
		form, webhook = self.start_plan_payment()

		self.assertEqual(webhook(), {"processed": True, "replayed": False})

		plan_status = self.renewal.get_subscription_info(APP_KEY)
		self.assertEqual(plan_status["plan"], PLAN)
		self.assertEqual(plan_status["enabled"], 1)
		self.assertEqual(plan_status["period_end"], LAST_DAY)
		self.assertEqual(plan_status["access_ends_at"], ACCESS_ENDS_AT)
		self.assertEqual(self.fake.committed[PAYMENT][form["conversation_id"]]["status"], "SUCCESS")
		self.assertEqual([mail["subject"] for mail in self.fake.mails], [PLAN_ACTIVE_SUBJECT])

	def test_without_paid_period_press_answer_is_kept(self):
		plan_status = self.renewal.get_subscription_info(APP_KEY)

		self.assertEqual(plan_status["plan"], "press-tr-trial")
		self.assertEqual(plan_status["enabled"], 0)
		self.assertNotIn("period_end", plan_status)


class FailedRightKeepsPaymentOpen(PlanRightCase):
	"""CC-P174-B: when the right cannot be opened, the "Your plan is active" email is not sent."""

	def test_failed_right_sends_no_plan_active_email(self):
		form, webhook = self.start_plan_payment()
		entitlement = self.entitlement

		with (
			patch.object(entitlement, "grant", side_effect=RuntimeError("right store is down")),
			self.assertRaises(entitlement.EntitlementError),
		):
			webhook()

		self.assertEqual(self.fake.mails, [])
		payment = self.fake.committed[PAYMENT][form["conversation_id"]]
		self.assertEqual(payment["status"], "Pending")
		self.assertEqual(self.fake.committed.get(PERIOD, {}), {})
		self.assertEqual(self.fake.committed[WEBHOOK]["ref-cc-p174"]["processed"], 0)
		self.assertEqual(self.fake.errors, ["Plan right could not be opened"])
		self.assertEqual(self.renewal.get_subscription_info(APP_KEY)["plan"], "press-tr-trial")

	def test_notice_after_failure_opens_the_right_once(self):
		_form, webhook = self.start_plan_payment()
		entitlement = self.entitlement
		with (
			patch.object(entitlement, "grant", side_effect=RuntimeError("right store is down")),
			self.assertRaises(entitlement.EntitlementError),
		):
			webhook()

		# iyzico sends the same notice again. The open payment is settled now.
		self.assertEqual(webhook(), {"processed": True, "replayed": True})

		self.assertEqual(len(self.fake.committed[PERIOD]), 1)
		self.assertEqual(self.renewal.get_subscription_info(APP_KEY)["plan"], PLAN)
		self.assertEqual([mail["subject"] for mail in self.fake.mails], [PLAN_ACTIVE_SUBJECT])


if __name__ == "__main__":
	unittest.main()
