# SPDX-License-Identifier: MIT
"""CC-P322: country patterns in the personal data mask.

The tests send text through the model gateway, where the product masks it. They need no
Frappe site. When Frappe is not installed, a small stand-in module supplies ``frappe.conf``.
An installed app is represented by a hook path that points to a function in this module.
"""

import importlib
import importlib.machinery
import importlib.util
import re
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch

if "frappe" not in sys.modules and importlib.util.find_spec("frappe") is None:
	stand_in = types.ModuleType("frappe")
	stand_in.__spec__ = importlib.machinery.ModuleSpec("frappe", None)
	stand_in.conf = {}
	stand_in.PermissionError = PermissionError
	sys.modules["frappe"] = stand_in

import frappe

from platform_core.model_gateway import policy
from platform_core.model_gateway.tests.test_masking_golden import GOLDEN_KEPT, GOLDEN_SENSITIVE
from platform_core.privacy import masking

EXTERNAL = "https://provider.example.test"
REDACTED = "[REDACTED]"
MODULE = __name__

# Made-up sample values. Each one passes its country's check digit rule.
GERMAN_IBAN = "DE89 3704 0044 0532 0130 00"
BRAZIL_CPF = "529.982.247-25"
INDIA_AADHAAR = "2345 6789 0124"
BRITISH_IBAN = "GB82 WEST 1234 5698 7654 32"
TURKISH_IBAN = "TR33 0006 1005 1978 6457 8413 26"


def remove_turkish_patterns():
	"""A hook that tries to switch off the Turkish patterns."""
	never = re.compile(r"(?!x)x")
	return [
		masking.CountryPatterns("TR", ()),
		masking.CountryPatterns(
			"TR", (masking.ValuePattern("iban", never), masking.ValuePattern("phone_tax_email", never))
		),
	]


def sample_country():
	"""A hook that adds a made-up member number with an even digit sum."""
	return [
		masking.CountryPatterns(
			"ZZ",
			(
				masking.ValuePattern(
					"member_number",
					re.compile(r"(?<![\w])ZZ-[0-9]{6}(?![\w])"),
					lambda value: sum(int(char) for char in value[3:]) % 2 == 0,
				),
			),
		)
	]


def overlap_alpha():
	return [masking.CountryPatterns("QQ", (masking.ValuePattern("alpha", re.compile(r"QQ-[0-9]{3}")),))]


def overlap_beta():
	return [masking.CountryPatterns("QQ", (masking.ValuePattern("beta", re.compile(r"[0-9]{3}-QQ")),))]


def same_name_as_alpha():
	return [masking.CountryPatterns("QQ", (masking.ValuePattern("alpha", re.compile(r"RR-[0-9]{3}")),))]


def not_a_record():
	return [{"country": "TR", "patterns": []}]


def installed_hooks(*names):
	"""Represent installed apps that register the given hook functions of this module."""
	paths = [f"{MODULE}.{name}" for name in names]

	def get_hooks(hook=None, *args, **kwargs):
		return list(paths) if hook == masking.HOOK else []

	def get_attr(path):
		module, _, attr = path.rpartition(".")
		return getattr(importlib.import_module(module), attr)

	contexts = [
		patch.object(frappe, "get_hooks", get_hooks, create=True),
		patch.object(frappe, "get_attr", get_attr, create=True),
	]
	if not getattr(getattr(frappe, "local", None), "site", None):
		contexts.append(patch.object(frappe, "local", SimpleNamespace(site="cc-p322.test"), create=True))
	return contexts


def send(text):
	"""The text as the gateway sends it to an external model."""
	request = policy.parse([{"role": "user", "content": text}], [], None, 32)
	with patch.object(frappe, "conf", {"model_gateway_endpoints": {EXTERNAL: "external"}}):
		return policy.outbound(EXTERNAL, "", None, request).messages[0]["content"]


class CountryPatternsTestCase(unittest.TestCase):
	def install(self, *names):
		for context in installed_hooks(*names):
			self.enterContext(context)


class TestGermanIban(CountryPatternsTestCase):
	def test_valid_german_iban_is_redacted(self):
		# CC-P322-A
		for raw in (GERMAN_IBAN, GERMAN_IBAN.replace(" ", ""), GERMAN_IBAN.replace(" ", "").lower()):
			with self.subTest(raw=raw):
				self.assertEqual(send(f"Pay to {raw} today."), f"Pay to {REDACTED} today.")

	def test_iban_with_a_wrong_check_digit_is_kept(self):
		self.assertEqual(send("Code DE88370400440532013000 here"), "Code DE88370400440532013000 here")

	def test_iban_followed_by_a_number_is_redacted_alone(self):
		self.assertEqual(send(f"{GERMAN_IBAN} 1234"), f"{REDACTED} 1234")

	def test_two_spaced_ibans_in_a_row_are_both_redacted(self):
		self.assertEqual(send(f"{GERMAN_IBAN} {BRITISH_IBAN}"), f"{REDACTED} {REDACTED}")

	def test_iban_after_an_iban_like_word_is_redacted(self):
		self.assertEqual(send(f"Ref AB12 {GERMAN_IBAN}"), f"Ref AB12 {REDACTED}")


class TestEmailStaysOneValue(CountryPatternsTestCase):
	def test_email_with_a_country_number_in_its_name_is_one_redaction(self):
		for number in (INDIA_AADHAAR.replace(" ", ""), BRAZIL_CPF, GERMAN_IBAN.replace(" ", "")):
			with self.subTest(number=number):
				self.assertEqual(send(f"Mail ayse.yilmaz.{number}@example.com."), f"Mail {REDACTED}.")


class TestSampleCountries(CountryPatternsTestCase):
	def test_brazil_cpf_with_a_valid_check_is_redacted(self):
		self.assertEqual(send(f"CPF {BRAZIL_CPF}."), f"CPF {REDACTED}.")
		self.assertEqual(send("CPF 529.982.247-24."), "CPF 529.982.247-24.")

	def test_india_aadhaar_with_a_valid_check_is_redacted(self):
		for raw in (INDIA_AADHAAR, INDIA_AADHAAR.replace(" ", "-")):
			with self.subTest(raw=raw):
				self.assertEqual(send(f"Aadhaar {raw}."), f"Aadhaar {REDACTED}.")
		self.assertEqual(send("Aadhaar 2345 6789 0123."), "Aadhaar 2345 6789 0123.")

	def test_patterns_are_kept_in_one_record_per_country(self):
		countries = [record.country for record in masking.country_patterns()]
		self.assertEqual(len(countries), len(set(countries)))
		for country in ("TR", "BR", "IN", masking.ANY_COUNTRY):
			self.assertIn(country, countries)


class TestInstalledHook(CountryPatternsTestCase):
	def test_hook_cannot_remove_the_turkish_patterns(self):
		# CC-P322-B
		self.install("remove_turkish_patterns")
		self.assertEqual(send(f"IBAN {TURKISH_IBAN}."), f"IBAN {REDACTED}.")
		self.assertEqual(send("TCKN 10000000146."), f"TCKN {REDACTED}.")
		self.assertEqual(send("Phone 0532 000 00 02."), f"Phone {REDACTED}.")
		turkish = next(record for record in masking.country_patterns() if record.country == "TR")
		self.assertEqual([pattern.name for pattern in turkish.patterns], ["iban", "phone_tax_email"])

	def test_hook_adds_a_new_country_pattern(self):
		self.install("sample_country")
		self.assertEqual(send("Member ZZ-123457."), f"Member {REDACTED}.")
		self.assertEqual(send("Member ZZ-123456."), "Member ZZ-123456.")
		self.assertEqual(send(f"IBAN {GERMAN_IBAN}."), f"IBAN {REDACTED}.")

	def test_hook_must_return_country_records(self):
		self.install("not_a_record")
		with self.assertRaises(TypeError):
			send("Hello")


class TestGoldenSetIsUnchanged(CountryPatternsTestCase):
	def golden_results(self):
		return {label: send(f"Customer value: {raw}.") for label, raw in GOLDEN_SENSITIVE.items()}, {
			label: send(text) for label, text in GOLDEN_KEPT.items()
		}

	def test_golden_results_stay_the_same_with_installed_hooks(self):
		# CC-P322-C
		self.install("sample_country", "remove_turkish_patterns")
		masked, kept = self.golden_results()
		self.assertEqual(masked, dict.fromkeys(GOLDEN_SENSITIVE, f"Customer value: {REDACTED}."))
		self.assertEqual(kept, GOLDEN_KEPT)

	def test_same_input_gives_the_same_output_in_any_hook_order(self):
		text = " | ".join((*GOLDEN_SENSITIVE.values(), GERMAN_IBAN, BRAZIL_CPF, INDIA_AADHAAR, "ZZ-123457"))
		results = set()
		for names in (
			("sample_country", "remove_turkish_patterns"),
			("remove_turkish_patterns", "sample_country"),
		):
			with self.subTest(names=names):
				contexts = installed_hooks(*names)
				for context in contexts:
					context.start()
				try:
					results.add(send(text))
					results.add(send(text))
				finally:
					for context in reversed(contexts):
						context.stop()
		self.assertEqual(results, {" | ".join([REDACTED] * (len(GOLDEN_SENSITIVE) + 4))})

	def test_overlapping_hook_patterns_run_in_sorted_order(self):
		results = set()
		for names in (("overlap_alpha", "overlap_beta"), ("overlap_beta", "overlap_alpha")):
			with self.subTest(names=names):
				contexts = installed_hooks(*names)
				for context in contexts:
					context.start()
				try:
					results.add(send("Code QQ-123-QQ."))
				finally:
					for context in reversed(contexts):
						context.stop()
		self.assertEqual(results, {f"Code {REDACTED}-QQ."})

	def test_two_hooks_can_add_patterns_with_the_same_name(self):
		self.install("overlap_alpha", "same_name_as_alpha")
		self.assertEqual(send("A QQ-123 B RR-456."), f"A {REDACTED} B {REDACTED}.")


if __name__ == "__main__":
	unittest.main()
