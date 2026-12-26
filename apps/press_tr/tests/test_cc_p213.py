"""CC-P213: synthetic identities and the team's server-side billing address."""

import importlib
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

from iyzico_stubs import Rejected
from test_cc_p173 import DETAILS, PLAN, PlanCheckoutCase

APP = Path(__file__).resolve().parents[1] / "press_tr"


class BillingIdentity(PlanCheckoutCase):
	def validate(self, number, country="Türkiye"):
		hooks = runpy.run_path(str(APP / "hooks.py"))
		module, function = hooks["doc_events"]["Address"]["validate"].rsplit(".", 1)
		doc = SimpleNamespace(country=country, tax_id=number)
		getattr(importlib.import_module(module), function)(doc, "validate")

	def test_address_accepts_synthetic_vkn(self):
		self.validate("1234567890")
		self.validate("9876543217")

	def test_address_rejects_bad_tckn(self):
		with self.assertRaises(Rejected):
			self.validate("10000000147")

	def test_checks_both_digits_and_ascii_format(self):
		self.validate("10000000146")
		for number in ("10000000157", "00000000000", "1234567891", "\uff11" * 10, "123456789", 1234567890):
			with self.subTest(number=number), self.assertRaises(Rejected):
				self.validate(number)
		self.validate("")
		self.validate("DE123456789", "Germany")

	def test_missing_address_blocks_checkout_before_payment(self):
		self.fake.records["Team"]["team-a"]["billing_address"] = None
		with self.assertRaises(Rejected):
			self.start(plan=PLAN, details={**DETAILS, "billingAddress": {"country": "Türkiye"}})
		self.assertFalse(self.initialize_calls())
		self.assertFalse(self.payments())

	def test_wrong_country_or_deleted_address_blocks_checkout(self):
		for address in ("foreign", "deleted"):
			self.fake.records["Address"] = {"foreign": {"country": "Germany"}}
			self.fake.records["Team"]["team-a"]["billing_address"] = address
			with self.subTest(address=address), self.assertRaises(Rejected):
				self.start(plan=PLAN, details=DETAILS)
		self.assertFalse(self.initialize_calls())
		self.assertFalse(self.payments())

	def test_fields_live_on_the_documents_press_serializes(self):
		for doctype, fields in (
			("Team", {"is_efatura_taxpayer": "Check", "kep_address": "Data"}),
			("Address", {"tax_id": "Data", "tax_office": "Data"}),
		):
			path = APP / "press_identity/custom" / f"{doctype.lower()}.json"
			custom = json.loads(path.read_text())
			self.assertEqual(custom["sync_on_migrate"], 1)
			types = {f["fieldname"]: f["fieldtype"] for f in custom["custom_fields"] if f["dt"] == doctype}
			self.assertLessEqual(fields.items(), types.items())
