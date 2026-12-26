# SPDX-License-Identifier: MIT
"""CC-P293: read the retention period from the data protection rule of the tenant's country.

Expected behaviour comes from task CC-P293:

- CC-P293-A: the tenant's country is `TR` and the record type is invoice. The function returns
  the period and the legal basis of the `TR` rule.
- CC-P293-B: the country has no rule. The function returns the platform default and says so.
- CC-P293-C: the rule file repeats a key. The contract check fails.

The tests go through `TenantRetentionPolicy`, the entry product code uses. The tenant's billing
country is stood in, so no Frappe bench is needed. A made up `GB` rule shows that a country rule
added to the file is picked up. All periods are examples.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
if str(PACKAGE.parent) not in sys.path:
	sys.path.insert(0, str(PACKAGE.parent))

from platform_core.privacy import retention_rules
from platform_core.privacy.retention_rules import (
	RULES_FILE,
	DuplicateRuleKeyError,
	RetentionRulesError,
	TenantRetentionPolicy,
	load_rules,
	read_rules_file,
	retention_rule,
)


def policy(country, rules=read_rules_file):
	return TenantRetentionPolicy(billing_country=lambda: country, rules=rules)


def with_fake_gb():
	rules = read_rules_file()
	rules["countries"]["GB"] = {"invoice": {"days": 2190, "legal_basis": "UKGDPR-5"}}
	return rules


class CCP293Test(unittest.TestCase):
	def test_tr_tenant_invoice_gets_the_tr_rule(self):
		"""CC-P293-A."""
		expected = json.loads(RULES_FILE.read_text(encoding="utf-8"))["countries"]["TR"]["invoice"]
		answer = policy("TR").rule("invoice")
		self.assertEqual(answer["days"], expected["days"])
		self.assertEqual(answer["legal_basis"], expected["legal_basis"])
		self.assertEqual(answer["billing_country"], "TR")
		self.assertEqual(answer["source"], "country")

	def test_country_without_rule_gets_the_platform_default_and_says_so(self):
		"""CC-P293-B."""
		default = json.loads(RULES_FILE.read_text(encoding="utf-8"))["platform_default"]["invoice"]
		for country in ("DE", "GB", None, "", "not a code"):
			with self.subTest(country=country):
				answer = policy(country).rule("invoice")
				self.assertEqual(answer["days"], default["days"])
				self.assertEqual(answer["legal_basis"], default["legal_basis"])
				self.assertEqual(answer["source"], "platform_default")

	def test_repeated_key_in_rule_file_fails_the_contract_check(self):
		"""CC-P293-C."""
		text = """{
			"platform_default": {"invoice": {"days": 3650, "legal_basis": "PLATFORM-DEFAULT"}},
			"countries": {
				"TR": {"invoice": {"days": 3650, "legal_basis": "VUK-253"}},
				"TR": {"invoice": {"days": 10, "legal_basis": "KVKK-7"}}
			}
		}"""
		with self.assertRaises(DuplicateRuleKeyError):
			load_rules(text)
		with tempfile.TemporaryDirectory() as folder:
			path = Path(folder) / "retention_rules.json"
			path.write_text(text, encoding="utf-8")
			with self.assertRaises(DuplicateRuleKeyError):
				read_rules_file(path)

	def test_shipped_rule_file_meets_the_contract(self):
		rules = read_rules_file()
		self.assertEqual(rules["status"], "example")
		self.assertIn("TR", rules["countries"])

	def test_fake_gb_rule_is_selected_by_billing_country(self):
		answer = policy(" gb ", rules=with_fake_gb).rule("invoice")
		self.assertEqual((answer["days"], answer["legal_basis"]), (2190, "UKGDPR-5"))
		self.assertEqual(answer["source"], "country")
		# GB has no personal data rule, so that record type falls back to the default.
		self.assertEqual(policy("GB", rules=with_fake_gb).rule("personal_data")["source"], "platform_default")

	def test_unknown_record_type_is_refused(self):
		with self.assertRaises(KeyError):
			policy("TR").rule("unknown_kind")

	def test_wrong_shapes_are_refused(self):
		base = {"platform_default": {"invoice": {"days": 1, "legal_basis": "A-1"}}, "countries": {}}
		broken = [
			{**base, "extra": 1},
			{**base, "countries": {"tr": {"invoice": {"days": 1, "legal_basis": "A-1"}}}},
			{**base, "countries": {"TR": {"invoice": {"days": 0, "legal_basis": "A-1"}}}},
			{**base, "countries": {"TR": {"invoice": {"days": True, "legal_basis": "A-1"}}}},
			{**base, "countries": {"TR": {"invoice": {"days": 1, "legal_basis": "kvkk 7"}}}},
			{**base, "countries": {"TR": {"payroll": {"days": 1, "legal_basis": "A-1"}}}},
		]
		for rules in broken:
			with self.subTest(rules=rules), self.assertRaises(RetentionRulesError):
				load_rules(json.dumps(rules))

	def test_pure_function_reads_only_its_arguments(self):
		rules = with_fake_gb()
		before = json.dumps(rules, sort_keys=True)
		first = retention_rule(rules, "GB", "invoice")
		self.assertEqual(first, retention_rule(rules, "GB", "invoice"))
		self.assertEqual(before, json.dumps(rules, sort_keys=True))

	def test_default_reader_uses_site_billing_country(self):
		self.assertIs(TenantRetentionPolicy()._billing_country, retention_rules.site_billing_country)


if __name__ == "__main__":
	unittest.main()
