# SPDX-License-Identifier: AGPL-3.0
"""CC-P206: store a team's card reference at iyzico, link it to the team, and allow deletion.

The tests call the product entry points ``press_tr.api.billing.start_plan_checkout``,
``press_tr.api.billing.iyzico_webhook``, ``press_tr.api.billing.list_stored_cards`` and
``press_tr.api.billing.delete_stored_card``. A fake iyzico server stands in for iyzico with fake
keys only. No card number or security code is sent to Press or stored in any record.

Acceptance criteria:
- CC-P206-A: The team finishes payment with the card storage option. Expected: a stored card record
  opens with ``team``, ``card_user_key`` and ``card_token``, and the team's ``payment_mode`` becomes
  ``Card`` with ``custom_ptr_default_payment_provider`` set to ``iyzico``.
- CC-P206-B: The team admin deletes the stored card. Expected: the fake iyzico server receives the
  delete request and the stored card record is removed.
- CC-P206-C: A member of another team tries to delete the stored card. Expected: the server refuses
  with 403 (``PermissionError``), iyzico receives no delete request, and the record stays.
"""

import base64
import hashlib
import hmac
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from iyzico_stubs import APP_ROOT, FakeFrappe, FakeIyzico, load, load_file
from test_iyzico_webhook import BASE_URL, CONF, notification, sign

StoredCardAccessTests = load_file("press_tr/api/test_billing.py").StoredCardAccessTests

FIRST_REQUEST_ID = "1f2e3d4c-5b6a-4c7d-8e9f-0a1b2c3d4e5f"
SECOND_REQUEST_ID = "2e3d4c5b-6a7b-4d8e-9f0a-1b2c3d4e5f6a"
STORED_CARD = "PTR Iyzico Stored Card"
PLAN = "press-tr-starter"
PLAN_PRICE = "16000.00"
FORBIDDEN_CARD_KEYS = {
	"card_number",
	"cardNumber",
	"pan",
	"bin_number",
	"binNumber",
	"cvc",
	"cvv",
	"security_code",
}


class FakeCustomer:
	"""Stands in for ``press_tr.press_identity.customer`` with its session and role rules."""

	def __init__(self):
		self.signed_in = True
		self.admin = True
		self.team = "team-a"
		self.form = {}
		self.limits = []

	def team_admin(self, allowed_fields):
		if not self.signed_in or set(self.form) - {"cmd", *allowed_fields} or not self.admin:
			raise PermissionError("Only the team owner or an admin can do this.")
		return SimpleNamespace(name=self.team)

	def limit_user_requests(self, command, limit, seconds):
		self.limits.append((command, limit, seconds))

	def module(self):
		module = ModuleType("press_tr.press_identity.customer")
		module.team_admin = self.team_admin
		module.limit_user_requests = self.limit_user_requests
		return module


class StoredCardCase(unittest.TestCase):
	def setUp(self):
		self.fake = FakeFrappe(CONF | {"platform_panel_url": "https://panel.example.test"})
		# CC-P213: a team pays only with its own billing address in the team country.
		self.fake.records["Team"]["team-b"] = {
			"user": "other-owner@example.test",
			"billing_address": "address-b",
			"country": "Türkiye",
		}
		self.fake.records["Address"]["address-b"] = {"country": "Türkiye"}
		self.fake.records["Site Plan"] = {
			PLAN: {"enabled": 1, "price_try": Decimal(PLAN_PRICE), "price_usd": 400},
		}
		self.fake.commit()
		self.server = FakeIyzico(BASE_URL)
		self.customer = FakeCustomer()
		patcher = patch.dict(sys.modules, {"press_tr.press_identity.customer": self.customer.module()})
		patcher.start()
		self.addCleanup(patcher.stop)
		_entitlement, self.iyzico, self.billing = load(
			self,
			self.fake,
			self.server,
			"press_tr.entitlement",
			"press_tr.iyzico",
			"press_tr.api.billing",
		)
		self.fake_frappe = sys.modules["frappe"]

	def start_checkout(self, key=FIRST_REQUEST_ID, **fields):
		# CC-P214: a payment starts only after the contract texts are accepted.
		payload = {"plan": PLAN, "terms_accepted": True, **fields}
		self.customer.form = dict(payload)
		self.fake.request.headers = {"Idempotency-Key": key}
		return self.billing.start_plan_checkout(**payload)

	def deliver_webhook(self, form, reference="ref-cc-p206-1"):
		body = notification(form["token"], form["conversation_id"], reference=reference)
		self.fake.request.body = json.dumps(body).encode()
		self.fake.request.headers = {"X-IYZ-SIGNATURE-V3": sign(body)}
		return self.billing.iyzico_webhook()

	def finish_stored_card_checkout(self, key=FIRST_REQUEST_ID, reference="ref-cc-p206-1"):
		form = self.start_checkout(key=key)
		self.deliver_webhook(form, reference=reference)
		cards = self.stored_cards()
		self.assertEqual(len(cards), 1)
		return next(iter(cards))

	def list_cards(self):
		self.customer.form = {}
		return self.billing.list_stored_cards()

	def remove_card(self, card_name):
		self.customer.form = {"card": card_name}
		return self.billing.delete_stored_card(card=card_name)

	def stored_cards(self):
		return self.fake.committed.get(STORED_CARD, {})

	def initialize_calls(self):
		return [body for path, body, _headers in self.server.calls if path == FakeIyzico.INITIALIZE]


class Access(StoredCardAccessTests, StoredCardCase):
	pass


class CheckoutStoresCardAndMarksTeam(StoredCardCase):
	"""CC-P206-A: finishing checkout with card storage stores the card keys and sets Team to Card."""

	def test_cc_p206_a_stored_card_checkout_opens_record_and_marks_team_card(self):
		form = self.start_checkout()

		(initialize_body,) = self.initialize_calls()
		self.assertEqual(initialize_body["registerCard"], 1)

		self.assertEqual(self.deliver_webhook(form), {"processed": True, "replayed": False})
		# A replayed notification creates no second stored card row.
		self.assertEqual(self.deliver_webhook(form), {"processed": True, "replayed": True})

		cards = self.stored_cards()
		self.assertEqual(len(cards), 1)
		card_name, card_row = next(iter(cards.items()))
		self.assertEqual(card_row["team"], "team-a")
		self.assertEqual(card_row["card_user_key"], "card-user-1")
		self.assertEqual(card_row["card_token"], "card-token-1")
		self.assertFalse(FORBIDDEN_CARD_KEYS.intersection(card_row))

		team_row = self.fake.committed["Team"]["team-a"]
		self.assertEqual(team_row["payment_mode"], "Card")
		self.assertEqual(team_row["custom_ptr_default_payment_provider"], "iyzico")

		# The panel lists only the record identifier, never cardUserKey or cardToken.
		self.assertEqual(self.list_cards(), {"cards": [{"card": card_name}]})

	def test_second_checkout_reuses_the_teams_card_user_key_at_iyzico(self):
		self.finish_stored_card_checkout(key=FIRST_REQUEST_ID, reference="ref-first")
		second_form = self.start_checkout(key=SECOND_REQUEST_ID)

		second_initialize = self.initialize_calls()[-1]
		self.assertEqual(second_initialize["registerCard"], 1)
		self.assertEqual(second_initialize["cardUserKey"], "card-user-1")

		self.deliver_webhook(second_form, reference="ref-second")
		self.assertEqual(len(self.stored_cards()), 2)
		user_keys = {row["card_user_key"] for row in self.stored_cards().values()}
		self.assertEqual(user_keys, {"card-user-1"})

	def test_checkout_without_card_storage_stores_no_card(self):
		form = self.start_checkout(store_card=False)

		(initialize_body,) = self.initialize_calls()
		self.assertEqual(initialize_body["registerCard"], 0)

		self.deliver_webhook(form)
		self.assertEqual(self.stored_cards(), {})
		self.assertIsNone(self.fake.committed["Team"]["team-a"].get("payment_mode"))

	def test_declining_card_storage_on_iyzico_page_stores_no_card(self):
		self.server.save_card = False
		form = self.start_checkout()

		self.deliver_webhook(form)
		self.assertEqual(self.stored_cards(), {})
		self.assertIsNone(self.fake.committed["Team"]["team-a"].get("payment_mode"))


class TeamAdminDeletesStoredCard(StoredCardCase):
	"""CC-P206-B: the team admin removes the stored card both at iyzico and in Press."""

	def test_cc_p206_b_team_admin_deletes_stored_card_at_iyzico_and_locally(self):
		card_name = self.finish_stored_card_checkout()
		self.assertEqual(len(self.server.stored_cards), 1)

		outcome = self.remove_card(card_name)

		self.assertEqual(outcome, {"card": card_name, "deleted": True})
		self.assertEqual(self.stored_cards(), {})
		self.assertEqual(self.server.stored_cards, {})
		self.assertEqual(len(self.server.delete_calls), 1)
		path, body, headers = self.server.delete_calls[0]
		self.assertEqual(path, "/cardstorage/card")
		self.assertEqual(
			body,
			{
				"locale": "en",
				"conversationId": card_name,
				"cardUserKey": "card-user-1",
				"cardToken": "card-token-1",
			},
		)
		# Verify the IYZWSv2 HMAC-SHA256 signature on the DELETE request from iyzico's format.
		encoded = headers["Authorization"].removeprefix("IYZWSv2 ")
		decoded = base64.b64decode(encoded).decode()
		random_key = headers["x-iyzi-rnd"]
		raw = json.dumps(body, separators=(",", ":"))
		expected_sig = hmac.new(
			CONF["iyzico_secret_key"].encode(),
			(random_key + path + raw).encode(),
			hashlib.sha256,
		).hexdigest()
		self.assertEqual(
			decoded,
			f"apiKey:{CONF['iyzico_api_key']}&randomKey:{random_key}&signature:{expected_sig}",
		)

	def test_iyzico_failure_keeps_local_stored_card_for_retry(self):
		card_name = self.finish_stored_card_checkout()
		self.server.delete_down = True

		with self.assertRaises(self.iyzico.IyzicoUnavailableError):
			self.remove_card(card_name)

		self.assertIn(card_name, self.stored_cards())
		self.assertEqual(len(self.server.stored_cards), 1)


class ForeignTeamMemberDenied(StoredCardCase):
	"""CC-P206-C: a member of another team cannot delete the stored card and gets 403."""

	def test_cc_p206_c_foreign_team_member_cannot_delete_stored_card(self):
		card_name = self.finish_stored_card_checkout()

		# Both a non-admin member of another team and an admin of another team get 403.
		for is_admin in (False, True):
			self.customer.team = "team-b"
			self.customer.admin = is_admin
			with self.subTest(is_admin=is_admin), self.assertRaises(PermissionError):
				self.remove_card(card_name)

		self.assertEqual(getattr(PermissionError, "http_status_code", 403), 403)
		self.assertIn(card_name, self.stored_cards())
		self.assertEqual(self.server.delete_calls, [])
		self.assertEqual(len(self.server.stored_cards), 1)


class MetadataContractTests(unittest.TestCase):
	"""Verify the stored card DocType and the Team custom field definitions on disk."""

	def test_stored_card_doctype_keeps_only_team_and_iyzico_keys(self):
		doctype_path = (
			APP_ROOT
			/ "press_tr"
			/ "press_billing"
			/ "doctype"
			/ "ptr_iyzico_stored_card"
			/ "ptr_iyzico_stored_card.json"
		)
		definition = json.loads(doctype_path.read_text(encoding="utf-8"))
		self.assertEqual(definition["name"], STORED_CARD)
		field_names = [field["fieldname"] for field in definition["fields"]]
		self.assertEqual(field_names, ["team", "card_user_key", "card_token"])
		self.assertFalse(FORBIDDEN_CARD_KEYS.intersection(field_names))

	def test_team_custom_field_sets_default_payment_provider_to_iyzico(self):
		team_custom_path = Path(APP_ROOT) / "press_tr" / "press_identity" / "custom" / "team.json"
		customization = json.loads(team_custom_path.read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in customization["custom_fields"]}
		provider = fields["custom_ptr_default_payment_provider"]
		self.assertEqual(provider["dt"], "Team")
		self.assertEqual(provider["default"], "iyzico")


if __name__ == "__main__":
	unittest.main()
