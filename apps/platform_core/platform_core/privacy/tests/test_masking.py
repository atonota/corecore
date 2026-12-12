"""G-90 and SA-36: one masking dictionary for every path that sends data to a model.

The tests need no Frappe site and no other platform module.
"""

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

	def test_prose_with_multiple_embedded_records(self):
		text = '[Draft] Classify {"salary": 17}. Compare [{"passport_number": "SAMPLE"}].'
		expected = '[Draft] Classify {"salary": "[REDACTED]"}. Compare [{"passport_number": "[REDACTED]"}].'
		self.assertEqual(masking.mask_content(text), expected)

	def test_malformed_record_after_prose_is_withheld(self):
		for text in ('Classify {"passport_number": "SAMPLE"', "Classify [17 18]"):
			with self.subTest(text=text):
				self.assertEqual(masking.mask_content(text), REDACTED)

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


if __name__ == "__main__":
	unittest.main()
