# SPDX-License-Identifier: MIT
"""CC-P291: check the tax number by country format and check digit before the tax service.

Expected behaviour comes from task CC-P291 and `contracts/billing_identity.schema.json`:

- CC-P291-A: a TCKN with a wrong check digit gives `invalid` and the service is not called.
- CC-P291-B: a well formed VKN gets no answer from the service. The result is `unavailable`
  and the draft is kept.
- CC-P291-C: the fake VIES checker, chosen in the site settings, rejects the number. The result
  is `invalid`.

The tests call `save_draft`, the place where the product checks billing data. Each test uses its
own sample data. When no Frappe bench is installed, only the framework boundary is stood in.
"""

# ruff: noqa: RUF001

import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

# ToDo stands in for the billing draft record, so a bench run can count the drafts.
DOCTYPE = "ToDo"
MARKER = "cc-p291 billing draft"

# Made up numbers. Their check digits are computed by the official rules.
GOOD_VKN = "1234567890"
GOOD_TCKN = "10000000146"
BAD_TCKN = "10000000147"


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in the Frappe boundary when no bench is installed."""

	class ValidationError(Exception):
		pass

	def throw(message, exc=ValidationError):
		raise exc(message)

	saved = []

	class Doc(dict):
		def insert(self):
			saved.append(self)
			return self

		@property
		def doctype(self):
			return self["doctype"]

	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = lambda: datetime(2026, 12, 26, 12, 0, 0)
	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__dict__.update(
		_=lambda text, context=None: text,
		ValidationError=ValidationError,
		throw=throw,
		local=types.SimpleNamespace(response={}),
		conf={},
		log_error=lambda **_kwargs: None,
		get_doc=Doc,
		utils=frappe_utils,
		saved_drafts=saved,
	)
	return {"frappe": frappe_mod, "frappe.utils": frappe_utils}


def _load():
	if REAL_FRAPPE:
		import frappe

		return frappe, importlib.import_module("platform_core.billing_identity")
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		sys.modules.pop("platform_core.billing_identity", None)
		sys.modules.pop("platform_core.tax_id_rules", None)
		module = importlib.import_module("platform_core.billing_identity")
	return stand_ins["frappe"], module


frappe, billing_identity = _load()


class CountingChecker:
	"""A tax service stand in that records each call."""

	def __init__(self, answer=True, error=None):
		self.answer = answer
		self.error = error
		self.calls = []

	def __call__(self, country, tax_id):
		self.calls.append((country, tax_id))
		if self.error is not None:
			raise self.error
		return self.answer


def tr_billing(kind, tax_id):
	return {
		"party": {"kind": kind, "name": "Örnek Deneme", "tax_id": tax_id},
		"billing_address": {
			"billing_country": "TR",
			"line1": "Deneme Sokak 3",
			"district": "Çankaya",
			"province": "Ankara",
		},
	}


def de_billing(tax_id):
	return {
		"party": {"kind": "company", "name": "Beispiel GmbH", "tax_id": tax_id},
		"billing_address": {
			"billing_country": "DE",
			"line1": "Musterstraße 5",
			"postal_code": "10115",
			"city": "Berlin",
		},
	}


class CCP291Test(unittest.TestCase):
	def setUp(self):
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			frappe.db.delete(DOCTYPE, {"description": MARKER})
		else:
			frappe.saved_drafts.clear()
		frappe.local.response = frappe._dict() if REAL_FRAPPE else {}

	def drafts(self):
		if REAL_FRAPPE:
			return frappe.db.count(DOCTYPE, {"description": MARKER})
		return len(frappe.saved_drafts)

	def save(self, billing, checker):
		return billing_identity.save_draft(DOCTYPE, {"description": MARKER}, billing, checker)

	def test_cc_p291_a_tckn_with_wrong_check_digit_is_invalid_without_the_service(self):
		service = CountingChecker(answer=True)
		_doc, check = self.save(tr_billing("person", BAD_TCKN), service)
		self.assertEqual(check["result"], "invalid")
		self.assertEqual(service.calls, [])
		self.assertEqual(frappe.local.response["tax_id_check"], check)
		# The same number with the right check digit goes to the service.
		_doc, check = self.save(tr_billing("person", GOOD_TCKN), service)
		self.assertEqual(check["result"], "valid")
		self.assertEqual(service.calls, [("TR", GOOD_TCKN)])

	def test_cc_p291_b_well_formed_vkn_and_silent_service_keep_the_draft(self):
		for error in (billing_identity.TaxIdServiceUnavailableError(), TimeoutError()):
			frappe.local.response = frappe._dict() if REAL_FRAPPE else {}
			service = CountingChecker(error=error)
			_doc, check = self.save(tr_billing("company", GOOD_VKN), service)
			self.assertEqual(service.calls, [("TR", GOOD_VKN)])
			self.assertEqual(check["result"], "unavailable")
			self.assertNotIn("billing_errors", frappe.local.response)
		self.assertEqual(self.drafts(), 2)

	def test_cc_p291_c_fake_vies_checker_from_settings_rejects_the_number(self):
		settings = {
			billing_identity.VIES_CHECKER_KEY: "fake",
			billing_identity.FAKE_VIES_REJECTED_KEY: ["DE999999999"],
		}
		with patch.dict(frappe.conf, settings):
			_doc, check = self.save(de_billing("DE999999999"), None)
			self.assertEqual(check["result"], "invalid")
			_doc, check = self.save(de_billing("DE123456789"), None)
			self.assertEqual(check["result"], "valid")
		self.assertEqual(self.drafts(), 2)

	def test_without_vies_setting_an_eu_number_is_unavailable(self):
		with patch.dict(frappe.conf, {billing_identity.VIES_CHECKER_KEY: None}):
			_doc, check = self.save(de_billing("DE999999999"), None)
		self.assertEqual(check["result"], "unavailable")

	def test_badly_formed_numbers_are_invalid_before_the_service(self):
		service = CountingChecker(answer=True)
		cases = [
			("TR", "123456789"),  # 9 digits
			("TR", "12345678901234"),  # too long
			("TR", "1234567891"),  # VKN with a wrong check digit
			("TR", "00000000146"),  # TCKN may not start with 0
			("TR", "12345A7890"),
			("TR", "１２３４５６７８９０"),  # full width digits are not ASCII digits
			("DE", "FR123456789"),  # another country prefix
			("DE", "DE1"),
		]
		for country, number in cases:
			with self.subTest(country=country, number=number):
				check = billing_identity.check_tax_id(country, number, service)
				self.assertEqual(check["result"], "invalid")
		self.assertEqual(service.calls, [])

	def test_country_without_a_rule_keeps_todays_path(self):
		service = CountingChecker(answer=False)
		check = billing_identity.check_tax_id("US", "anything-12", service)
		self.assertEqual(check["result"], "invalid")
		self.assertEqual(service.calls, [("US", "anything-12")])
		self.assertEqual(billing_identity.check_tax_id("US", "anything-12", None)["result"], "unavailable")

	def test_rules_are_kept_in_a_registry_by_country(self):
		registry = billing_identity.TaxIdRuleRegistry()
		self.assertIsNone(registry.rule_for("TR"))
		registry.register(billing_identity.TurkeyTaxIdRule())
		self.assertTrue(registry.rule_for("TR").is_well_formed(GOOD_VKN))
		with self.assertRaises(ValueError):
			registry.register(billing_identity.TurkeyTaxIdRule())
		self.assertIsNotNone(billing_identity.tax_id_rules().rule_for("FR"))
		self.assertIsNotNone(billing_identity.tax_id_rules().rule_for("GR"))

	def test_contract_names_the_format_rule_as_a_source_of_invalid(self):
		contract = json.loads(billing_identity.contract_file().read_text(encoding="utf-8"))
		description = contract["$defs"]["tax_id_check"]["properties"]["result"]["description"]
		self.assertIn("format or check digit rule", description)
		self.assertEqual(set(contract["x-tax-id-rules"]) - {"description"}, {"TR", "EU"})


if __name__ == "__main__":
	unittest.main()
