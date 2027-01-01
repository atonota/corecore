# SPDX-License-Identifier: MIT
"""CC-P421: modules calculate tax through the `tax` locale provider kind.

Expected behaviour comes from task CC-P421:

- CC-P421-A: a module sends a document with two lines. The tax of every line and the totals come
  back, and the breakdown follows contracts/tax_result.openapi.json.
- CC-P421-B: the country has no registered rule. The breakdown is "not calculated". No zero is written.

The tests call the product entry point `platform_core.sdk.tax.calculate_tax`. It reads the site
region, the `locale_providers` hook and the site config from Frappe. Frappe is a local stand-in for
the trial site "cc-p421". The sample tax provider reads fictional rules for two fictional countries
from that site's config. The SDK holds no tax rate.
"""

import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.sdk import locale_providers, tax
from platform_core.tests.test_tax_quote import SCHEMA, validate

FAKE = "platform_core.sdk.fake_providers"
TAX_HOOKS = [{"kind": "tax", "name": "sample_tax", "regions": ["TR"], "provider": f"{FAKE}.FakeTax"}]
# Fictional rules. "ZZ" and "QZ" are user-assigned codes, not real countries.
SAMPLE_RULES = {
	"ZZ": {
		"reduced": {"status": "calculated", "reason": "TAX_REDUCED_RATE", "rate": "10"},
		"standard": {"status": "calculated", "reason": "TAX_STANDARD_RATE", "rate": "20"},
	},
	"QZ": {"standard": {"status": "calculated", "reason": "TAX_STANDARD_RATE", "rate": "15"}},
}
LINES = [
	{"line_id": "1", "description": "Sample item", "net": "100.00", "tax_class": "reduced"},
	{"line_id": "2", "description": "Sample service", "net": "50.25", "tax_class": "standard"},
]


class TrialSite:
	"""The trial site cc-p421: its config and the hooks of its installed apps."""

	def __init__(self, hooks, rules):
		conf = {"tenant_data_region": "TR", "sample_tax_rules": rules}
		self.conf = SimpleNamespace(get=lambda key, default=None: conf.get(key, default))
		self._hooks = list(hooks)

	def get_hooks(self, name, default=None, app_name=None):
		return list(self._hooks) if name == "locale_providers" else (default or [])

	def get_attr(self, path):
		module, name = path.rsplit(".", 1)
		return getattr(__import__(module, fromlist=[name]), name)


def no_network(*args, **kwargs):
	raise AssertionError("The sample tax provider opened a network connection.")


class TestCCP421TaxProvider(unittest.TestCase):
	def calculate(self, country, hooks=TAX_HOOKS, rules=SAMPLE_RULES):
		with (
			patch.dict("sys.modules", {"frappe": TrialSite(hooks, rules)}),
			patch.object(socket, "create_connection", no_network),
			patch.object(socket.socket, "connect", no_network),
		):
			return tax.calculate_tax(LINES, billing_country=country, currency="EUR")

	def test_cc_p421_a_two_line_document_gets_line_tax_and_totals(self):
		breakdown = self.calculate("ZZ")

		validate(breakdown, SCHEMA)
		self.assertEqual([line["tax"]["value"] for line in breakdown["lines"]], ["10.00", "10.05"])
		self.assertEqual([line["gross"]["value"] for line in breakdown["lines"]], ["110.00", "60.30"])
		self.assertEqual(breakdown["totals"]["net"], {"value": "150.25", "currency": "EUR"})
		self.assertEqual(breakdown["totals"]["tax"], {"value": "20.05", "currency": "EUR"})
		self.assertEqual(breakdown["totals"]["gross"], {"value": "170.30", "currency": "EUR"})

	def test_cc_p421_b_country_without_rule_is_not_calculated(self):
		breakdown = self.calculate("XZ")

		validate(breakdown, SCHEMA)
		for line in breakdown["lines"]:
			self.assertEqual(line["tax_status"], "not_calculated")
			self.assertEqual(line["reason_code"], "TAX_UNSUPPORTED_COUNTRY")
			self.assertIsNone(line["tax"])
			self.assertIsNone(line["gross"])
		self.assertIsNone(breakdown["totals"]["tax"])
		self.assertIsNone(breakdown["totals"]["gross"])

	def test_site_without_rules_calculates_nothing(self):
		# The SDK brings no rate of its own: a site with no rule table gets no tax.
		breakdown = self.calculate("ZZ", rules=None)

		self.assertEqual({line["tax_status"] for line in breakdown["lines"]}, {"service_unavailable"})
		self.assertIsNone(breakdown["totals"]["tax"])

	def test_site_without_tax_provider_gets_a_clear_error(self):
		with self.assertRaises(locale_providers.ProviderNotFoundError):
			self.calculate("ZZ", hooks=[])

	def test_provider_answer_with_tax_on_an_unknown_line_is_refused(self):
		answer = {"lines": [{"tax": None}, {"tax": {"value": "1.00"}}], "totals": {"tax": {"value": "0.00"}}}
		with self.assertRaises(tax.TaxResultError):
			tax.check_result(answer)


if __name__ == "__main__":
	unittest.main()
