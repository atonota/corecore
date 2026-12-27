"""G-90 and SA-36: one masking dictionary for every path that sends data to a model.

The tests need no Frappe site and no other platform module.
"""

import time
import unittest

from platform_core.privacy import masking

REDACTED = "[REDACTED]"

PERSONAL_FIELDNAMES = (
	"tckn",
	"national_id",
	"tax_id",
	"vkn",
	"iban",
	"bank_account_no",
	"card_number",
	"passport_number",
	"salary",
	"gross_pay",
	"net_pay",
)
PLAIN_FIELDNAMES = ("title", "amount", "item_code", "account_number", "customer_name", "description")


class TestSharedDictionary(unittest.TestCase):
	def test_text_patterns(self):
		self.assertEqual(masking.mask_text("TCKN 10000000146."), f"TCKN {REDACTED}.")
		self.assertEqual(masking.REDACTED, REDACTED)

	def test_personal_field_classes(self):
		for fieldname in PERSONAL_FIELDNAMES:
			with self.subTest(fieldname=fieldname):
				self.assertTrue(masking.is_personal_field(fieldname))
		for options in ("Email", "Phone"):
			with self.subTest(options=options):
				self.assertTrue(masking.is_personal_field("contact_value", "Data", options))
		# Frappe also has a Phone field type of its own.
		self.assertTrue(masking.is_personal_field("contact_value", "Phone", None))

	def test_plain_fields_are_not_personal(self):
		for fieldname in PLAIN_FIELDNAMES:
			with self.subTest(fieldname=fieldname):
				self.assertFalse(masking.is_personal_field(fieldname, "Data", None))
		# Only a Data field takes Email or Phone as its kind of value.
		self.assertFalse(masking.is_personal_field("contact", "Link", "Email"))

	def test_mask_value_keeps_empty_values(self):
		self.assertEqual(masking.mask_value("TR330006100519786457841326"), REDACTED)
		self.assertEqual(masking.mask_value(4840847211), REDACTED)
		self.assertIsNone(masking.mask_value(None))
		self.assertEqual(masking.mask_value(""), "")

	def test_valid_cards_with_adjacent_digits_are_masked(self):
		for raw, expected in (
			("995555555555554444", f"99{REDACTED}"),
			("95555555555554444", f"9{REDACTED}"),
			("994111111111111111", f"99{REDACTED}"),
			("99378282246310005", f"99{REDACTED}"),
			("999792000000000003", f"99{REDACTED}"),
			("994111 1111 1111 1111", f"99{REDACTED}"),
			("995500-0000-0000-0004", f"99{REDACTED}"),
			("555555555555444499", f"{REDACTED}99"),
			("55555555555544449", f"{REDACTED}9"),
			("411111111111111199", f"{REDACTED}99"),
			("37828224631000599", f"{REDACTED}99"),
			("4111 1111 1111 111199", f"{REDACTED}99"),
			("5500-0000-0000-000499", f"{REDACTED}99"),
			("99555555555555444488", f"99{REDACTED}88"),
			("8894111111111111111456", f"889{REDACTED}456"),
			("1234111111111111111456", f"12{REDACTED}456"),
			("995500-0000-0000-000488", f"99{REDACTED}88"),
		):
			with self.subTest(raw=raw):
				self.assertEqual(masking.mask_text(raw), expected)
		concatenated = masking.mask_text("41111111111111115555555555554444")
		for fragment in ("4111", "5555", "4444"):
			self.assertNotIn(fragment, concatenated)

	def test_non_luhn_long_numbers_are_not_masked(self):
		for plain in (
			"Order 12345678901234567890",
			"995555555555554445",
			"555555555555444599",
			"994111111111111112",
			"411111111111111299",
			"4111 1111 1111 1112",
			"202612220000123456",
			"00000000000000000001",
			"98765432109876543210",
			"55555555-5555-4555-8555-555555555555",
		):
			with self.subTest(plain=plain):
				self.assertEqual(masking.mask_text(plain), plain)

	def test_long_input_with_adjacent_digits_stays_fast(self):
		prefix_block = "9" * 40_000
		suffix_block = "4" * 40_000
		long_payload = f"{prefix_block} 995555555555554444 {suffix_block}"
		started = time.perf_counter()
		masked = masking.mask_text(long_payload)
		elapsed = time.perf_counter() - started
		self.assertEqual(masked, f"{prefix_block} 99{REDACTED} {suffix_block}")
		self.assertLess(elapsed, 1.0)

	def test_reversible_masking_hides_code_names_and_personal_data_and_unmasks(self):
		source_line = (
			"Project Anka and ANKA'nin plani Ankara ya da Banka degil; "
			"iletisim ayse.yilmaz@example.com ve TCKN 10000000146."
		)
		payload = masking.mask_for_translation(source_line, ["Anka", "Project Anka"])
		self.assertNotIn("Project Anka", payload.masked_text)
		self.assertNotIn("ANKA", payload.masked_text)
		self.assertNotIn("ayse.yilmaz@example.com", payload.masked_text)
		self.assertNotIn("10000000146", payload.masked_text)
		self.assertIn("Ankara", payload.masked_text)
		self.assertIn("Banka", payload.masked_text)
		self.assertEqual(payload.unmask(payload.masked_text), source_line)
		self.assertEqual(
			masking.mask_code_names("Launch Project Anka in Ankara.", ["Project Anka", "Anka"]),
			f"Launch {REDACTED} in Ankara.",
		)


if __name__ == "__main__":
	unittest.main()
