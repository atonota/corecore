# SPDX-License-Identifier: MIT
"""Barcode and payment QR encoders and the label printer contract (CC-P285).

The tests call the SDK's public API. The label printer is a fake that keeps what it was sent, so no
real printer and no payment system is reached. Each case builds its own data.
"""

import base64
import unittest
from decimal import Decimal

from platform_core.sdk.codes import (
	CodeEncoder,
	CodeEncoders,
	EncodedCode,
	Label,
	MemoryLabelPrinter,
	ZplLabelPrinter,
	gs1_check_digit,
)

EPC_PAYMENT = {
	"name": "Red Cross of Belgium",
	"iban": "BE72000000001616",
	"bic": "BPOTBEB1",
	"amount": Decimal("1.00"),
	"remittance": "Urgency fund",
}


def _tlv(raw: bytes) -> list[tuple[int, str]]:
	fields, position = [], 0
	while position < len(raw):
		tag, length = raw[position], raw[position + 1]
		fields.append((tag, raw[position + 2 : position + 2 + length].decode("utf-8")))
		position += 2 + length
	return fields


class Gs1Test(unittest.TestCase):
	def test_cc_p285_a_gs1_check_digit_of_629104150021_is_3(self):
		self.assertEqual(gs1_check_digit("629104150021"), 3)

		code = CodeEncoders.default().encode("gs1", {"digits": "629104150021"})

		self.assertEqual(code, EncodedCode("gs1", "ean13", "6291041500213"))

	def test_other_gs1_lengths_and_wrong_input(self):
		encoders = CodeEncoders.default()
		self.assertEqual(encoders.encode("gs1", {"digits": "9638507"}).text, "96385074")
		self.assertEqual(encoders.encode("gs1", {"digits": "9638507"}).symbology, "ean8")
		self.assertEqual(encoders.encode("gs1", {"digits": "12345678901"}).text, "123456789012")
		self.assertEqual(encoders.encode("gs1", {"digits": "1001234500001"}).symbology, "gtin14")
		self.assertEqual(encoders.encode("gs1", {"digits": "1001234500001"}).text, "10012345000017")
		self.assertEqual(encoders.encode("gs1", {"digits": "00614141123456789"}).text, "006141411234567890")
		for wrong in ("6291041500", "62910415002a", "６２９１０４１５００２１", "", 629104150021, None):
			with self.subTest(wrong=wrong), self.assertRaises(ValueError):
				encoders.encode("gs1", {"digits": wrong})


class EpcQrTest(unittest.TestCase):
	def test_cc_p285_b_epc_qr_text_starts_with_bcd(self):
		code = CodeEncoders.default().encode("epc_qr", EPC_PAYMENT)

		self.assertEqual(code.symbology, "qr")
		self.assertTrue(code.text.startswith("BCD\n"))
		self.assertEqual(
			code.text.split("\n"),
			["BCD", "002", "1", "SCT", "BPOTBEB1", "Red Cross of Belgium", "BE72000000001616", "EUR1.00", "", "", "Urgency fund"],
		)

	def test_epc_qr_without_bic_keeps_unicode_and_refuses_bad_values(self):
		encoders = CodeEncoders.default()
		payment = {"name": "Ayşe Işık", "iban": "DE89 3704 0044 0532 0130 00", "amount": Decimal("12.5")}
		self.assertEqual(
			encoders.encode("epc_qr", payment).text.split("\n"),
			["BCD", "002", "1", "SCT", "", "Ayşe Işık", "DE89370400440532013000", "EUR12.50"],
		)
		wrong_cases = [
			{**payment, "iban": "DE89370400440532013001"},
			{**payment, "amount": 12.5},
			{**payment, "amount": Decimal("0")},
			{**payment, "amount": Decimal("1.001")},
			{**payment, "amount": Decimal("1000000000")},
			{**payment, "name": ""},
			{**payment, "name": "A" * 71},
			{**payment, "name": "Satır\nkırık"},
			{**payment, "reference": "RF18539007547034", "remittance": "ikisi birden"},
			{**payment, "bic": "WRONG"},
		]
		for wrong in wrong_cases:
			with self.subTest(wrong=wrong), self.assertRaises(ValueError):
				encoders.encode("epc_qr", wrong)


class ZatcaTest(unittest.TestCase):
	def test_zatca_tlv_holds_the_five_fields_in_order(self):
		code = CodeEncoders.default().encode(
			"zatca_tlv",
			{
				"seller_name": "شركة التوريدات",
				"vat_number": "310122393500003",
				"timestamp": "2026-12-26T10:30:00Z",
				"total": Decimal("1150.00"),
				"vat_total": Decimal("150.00"),
			},
		)

		self.assertEqual(code.symbology, "qr")
		self.assertEqual(
			_tlv(base64.b64decode(code.text, validate=True)),
			[
				(1, "شركة التوريدات"),
				(2, "310122393500003"),
				(3, "2026-12-26T10:30:00Z"),
				(4, "1150.00"),
				(5, "150.00"),
			],
		)

	def test_zatca_refuses_wrong_vat_number_float_and_long_value(self):
		good = {
			"seller_name": "Seller",
			"vat_number": "310122393500003",
			"timestamp": "2026-12-26T10:30:00Z",
			"total": Decimal("115"),
			"vat_total": Decimal("15"),
		}
		for wrong in (
			{**good, "vat_number": "123"},
			{**good, "total": 115.0},
			{**good, "seller_name": "ş" * 200},
			{**good, "timestamp": "dün"},
			{**good, "seller_name": ""},
		):
			with self.subTest(wrong=wrong), self.assertRaises(ValueError):
				CodeEncoders.default().encode("zatca_tlv", wrong)


class _TrKarekod(CodeEncoder):
	"""A later provider, as an installed app would add it."""

	kind = "tr_karekod"
	symbology = "qr"

	def encode(self, payload):
		return f"TRQR|{payload['amount']}"


class ProviderTest(unittest.TestCase):
	def test_later_provider_is_added_from_an_enabled_app(self):
		loaded = []

		def loader(path):
			loaded.append(path)
			return _TrKarekod

		encoders = CodeEncoders.from_hooks({"demo_pay": ["demo_pay.codes.TrKarekod"]}, loader)

		self.assertEqual(encoders.encode("tr_karekod", {"amount": "10.00"}), EncodedCode("tr_karekod", "qr", "TRQR|10.00"))
		self.assertEqual(loaded, ["demo_pay.codes.TrKarekod"])
		self.assertEqual(encoders.kinds(), ("epc_qr", "gs1", "tr_karekod", "zatca_tlv"))

	def test_provider_cannot_replace_a_kind_or_load_from_another_app(self):
		class FakeGs1(_TrKarekod):
			kind = "gs1"

		with self.assertRaises(ValueError):
			CodeEncoders.from_hooks({"demo_pay": ["demo_pay.codes.FakeGs1"]}, lambda path: FakeGs1)
		with self.assertRaises(PermissionError):
			CodeEncoders.from_hooks({"demo_pay": ["other_app.codes.TrKarekod"]}, lambda path: _TrKarekod)
		with self.assertRaises(PermissionError):
			CodeEncoders.from_hooks({"demo_pay": ["demo_pay.codes.NotEncoder"]}, lambda path: dict)
		with self.assertRaises(LookupError):
			CodeEncoders.default().encode("swiss_qr_bill", {})


class LabelPrinterTest(unittest.TestCase):
	def test_cc_p285_c_turkish_label_carries_ci28_in_utf8(self):
		fake = MemoryLabelPrinter()
		printer = ZplLabelPrinter(fake)
		code = CodeEncoders.default().encode("gs1", {"digits": "629104150021"})

		printer.print_label(Label(lines=("Çağrı Şeker Işık", "Fiyat: 12,50 ₺"), code=code))

		self.assertEqual(len(fake.jobs), 1)
		job = fake.jobs[0]
		self.assertEqual(job.code_page, "UTF-8")
		zpl = job.commands.decode("utf-8")
		self.assertTrue(zpl.startswith("^XA\n^CI28\n"))
		self.assertIn("^CI28", zpl)
		self.assertIn("^FDÇağrı Şeker Işık^FS", zpl)
		self.assertIn("^FDFiyat: 12,50 ₺^FS", zpl)
		self.assertIn("^BEN,100,Y,N^FD629104150021^FS", zpl)
		self.assertTrue(zpl.endswith("^XZ\n"))

	def test_control_marks_in_text_cannot_add_printer_commands(self):
		fake = MemoryLabelPrinter()
		qr = CodeEncoders.default().encode("epc_qr", EPC_PAYMENT)

		ZplLabelPrinter(fake).print_label(Label(lines=("A^XZ~JR\\B",), code=qr))

		zpl = fake.jobs[0].commands.decode("utf-8")
		self.assertIn("^FH\\^FDA\\5EXZ\\7EJR\\5CB^FS", zpl)
		self.assertIn("^BQN,2,5^FH\\^FDMA,BCD\\0A002\\0A", zpl)
		self.assertEqual(zpl.count("^XZ"), 1)
		self.assertNotIn("~JR", zpl)

	def test_printer_refuses_a_symbology_it_cannot_draw(self):
		fake = MemoryLabelPrinter()
		code = CodeEncoders.default().encode("gs1", {"digits": "00614141123456789"})

		with self.assertRaises(ValueError):
			ZplLabelPrinter(fake).print_label(Label(lines=("SSCC",), code=code))
		self.assertEqual(fake.jobs, [])


if __name__ == "__main__":
	unittest.main()
