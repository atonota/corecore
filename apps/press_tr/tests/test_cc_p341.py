# SPDX-License-Identifier: AGPL-3.0
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from press_tr.gib import DirectProvider, issue


class DirectTest(unittest.TestCase):
	def setUp(self):
		self.invoice = SimpleNamespace(
			name="INV1",
			company="Own",
			team="Team",
			currency="TRY",
			period_end="2026-12-26",
			amount_due="100",
			vat_amount="20",
			vat_rate="20",
			amount_due_with_tax="120",
			status="Unpaid",
			gib_number=None,
			gib_state=None,
		)
		self.invoice.db_set = lambda values: vars(self.invoice).update(values)
		self.invoice.check_permission = Mock()
		self.client = Mock()
		self.client.submit.return_value = (
			Path(__file__).with_name("fixtures").joinpath("cc-p341/approved.xml").read_bytes()
		)
		self.signer = Mock()
		self.signer.sign_xades.side_effect = lambda xml, key: xml.replace(
			b"<ext:ExtensionContent/>",
			Path(__file__).with_name("fixtures").joinpath("cc-p341/seal.xml").read_bytes(),
		)
		if not os.getenv("GIB_INVOICE_XSD"):
			validator = patch("press_tr.gib_ubl.validate")
			validator.start()
			self.addCleanup(validator.stop)
		self.log = Mock()
		party = dict(name="Own", tax_id="1234567890", district="Fatih", city="Istanbul")
		self.client.receiver.return_value = dict(party, name="Buyer", tax_id="1234567891", registered=True)
		self.client.next_number.return_value = "ABC2026000000001"
		self.provider = DirectProvider(
			self.invoice, party, self.client, self.signer, "seal", os.getenv("GIB_INVOICE_XSD"), self.log
		)

	def send(self):
		return issue(self.provider)

	def test_registered(self):
		self.assertEqual(self.send(), "ABC2026000000001")
		self.assertEqual(self.invoice.gib_response, self.client.submit.return_value.decode())
		self.assertEqual(self.client.submit.call_args.args[0], "E-Invoice")
		self.assertIn(b"TEMELFATURA", self.client.submit.call_args.args[1])

	def test_archive(self):
		self.client.receiver.return_value["registered"] = False
		self.send()
		self.assertEqual(self.client.submit.call_args.args[0], "E-Archive")
		self.assertIn(b"EARSIVFATURA", self.client.submit.call_args.args[1])

	def test_repeat(self):
		self.assertEqual(self.send(), self.send())
		self.client.submit.assert_called_once()

	def test_timeout(self):
		self.signer.sign_xades.side_effect = TimeoutError
		self.assertIsNone(self.send())
		self.log.assert_called_once()
		self.client.submit.assert_not_called()

	def test_other_company(self):
		self.invoice.company = "Other"
		with self.assertRaises(PermissionError):
			self.send()
		self.client.submit.assert_not_called()

	def test_lost_receipt_blocks_resubmission(self):
		self.client.submit.side_effect = TimeoutError
		self.assertIsNone(self.send())
		self.assertIsNone(self.send())
		self.client.submit.assert_called_once()
		self.assertEqual(self.invoice.gib_state, "Sending")

	@unittest.skipUnless(os.getenv("GIB_INVOICE_XSD"), "Set GIB_INVOICE_XSD to the official Invoice schema")
	def test_invalid_schema_blocks_submission(self):
		from lxml.etree import DocumentInvalid

		self.invoice.period_end = "invalid"
		with self.assertRaises(DocumentInvalid):
			self.send()
		self.client.submit.assert_not_called()
