# SPDX-License-Identifier: AGPL-3.0
"""Ruble invoices use the Bank of Russia quotation for one euro."""

from types import SimpleNamespace

from rate_stubs import Rejected
from test_cc_p337 import FIXTURES, WEDNESDAY, EcbInvoiceCase

CBR = "https://www.cbr.ru/scripts/XML_daily.asp"
BULLETIN = (FIXTURES / "cbr-daily.xml").read_bytes()


class RubleRateTest(EcbInvoiceCase):
	def test_ruble_invoice_freezes_cbr_rate(self):
		self.requests.answers = {CBR: BULLETIN}
		self.commands.commands[1].callback(SimpleNamespace(sites=["cc-p343.test"]))
		doc = self.save(self.invoice(currency="RUB"))
		self.assertEqual(
			(doc.ecb_rate, doc.ecb_rate_date, doc.ecb_rate_source), ("92.3450", WEDNESDAY, "CBR")
		)
		before = self.keep(doc)
		self.requests.answers.clear()
		self.save(
			self.invoice(
				before=before, **{key: doc.get(key) for key in ("currency", *self.ecb.INVOICE_FIELDS)}
			)
		)
		for field in ("currency", *self.ecb.INVOICE_FIELDS):
			values = {key: doc.get(key) for key in ("currency", *self.ecb.INVOICE_FIELDS)}
			values[field] = "changed"
			with self.assertRaises(Rejected):
				self.save(self.invoice(before=before, **values))

	def test_unavailable_bank_blocks_issue(self):
		with self.assertRaisesRegex(Rejected, "Bank of Russia"):
			self.save(self.invoice(currency="RUB"))
		self.assertEqual([url for url, _options in self.requests.calls], [CBR])

	def test_http_update_requires_manager(self):
		self.requests.answers = {CBR: BULLETIN}
		self.fake.roles.clear()
		with self.assertRaises(PermissionError):
			self.ecb.refresh_rates(currency="RUB")
		self.assertFalse(self.requests.calls)
		self.fake.roles.append("System Manager")
		self.assertEqual(self.ecb.refresh_rates(currency="RUB")["source"], "CBR")
		self.assertEqual(self.save(self.invoice(currency="RUB")).ecb_rate_source, "CBR")

	def test_bad_bulletin_cannot_issue_invoice(self):
		for body in (
			BULLETIN.replace(b"EUR", b"TRY"),
			BULLETIN.replace(b"923,4500", b"0"),
			BULLETIN.replace(b"23.12", b"24.12"),
			BULLETIN.replace(b"23.12", b"01.12"),
			b"<!DOCTYPE ValCurs><ValCurs/>",
		):
			with self.subTest(body=body), self.assertRaisesRegex(Rejected, "Bank of Russia"):
				self.requests.answers = {CBR: body}
				self.save(self.invoice(currency="RUB"))

	def test_direct_issue_uses_effective_date_and_never_ecb(self):
		self.requests.answers = {CBR: BULLETIN.replace(b"23.12", b"22.12")}
		doc = self.save(self.invoice(currency="RUB"))
		self.assertEqual(doc.ecb_rate_date.isoformat(), "2026-12-22")
		self.assertEqual(doc.ecb_rate_source, "CBR")
		self.assertEqual(self.requests.calls[0][1]["params"], {"date_req": "23/12/2026"})
