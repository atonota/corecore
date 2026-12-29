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

	def sent_amounts(self):
		from lxml import etree

		self.send()
		root = etree.fromstring(self.client.submit.call_args.args[1])

		def read(path):
			return [node.text for node in root.iterfind(".//{*}" + path.replace("/", "/{*}"))]

		return read

	def test_invoice_paid_with_credit_shows_the_whole_service(self):
		# The credit already closed the debt, so both due amounts are zero.
		vars(self.invoice).update(
			total="1000",
			vat_base="1000",
			vat_amount="200",
			amount_due="0",
			amount_due_with_tax="0",
			status="Paid",
		)
		read = self.sent_amounts()
		self.assertEqual(read("LegalMonetaryTotal/TaxExclusiveAmount"), ["1000.00"])
		self.assertEqual(read("LegalMonetaryTotal/PayableAmount"), ["1200.00"])
		self.assertEqual(read("InvoiceLine/TaxTotal/TaxAmount"), ["200.00"])
		self.assertEqual(read("AllowanceCharge"), [])

	def test_gift_credit_is_shown_as_a_discount_on_the_same_invoice(self):
		vars(self.invoice).update(
			total="1000", vat_base="900", vat_amount="180", amount_due="900", amount_due_with_tax="1080"
		)
		read = self.sent_amounts()
		self.assertEqual(read("AllowanceCharge/Amount"), ["100.00"])
		self.assertEqual(read("AllowanceCharge/BaseAmount"), ["1000.00"])
		self.assertEqual(read("InvoiceLine/LineExtensionAmount"), ["900.00"])
		# The document total before the discount, the discount and the taxed amount add up.
		self.assertEqual(read("LegalMonetaryTotal/LineExtensionAmount"), ["1000.00"])
		self.assertEqual(read("LegalMonetaryTotal/TaxExclusiveAmount"), ["900.00"])
		self.assertEqual(read("LegalMonetaryTotal/PayableAmount"), ["1080.00"])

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

	def test_press_job_sends_once(self):
		self.check_job(True, "E-Invoice")

	def test_press_job_uses_archive_endpoint(self):
		self.check_job(False, "E-Archive")

	def check_job(self, registered, kind):
		import runpy
		import sys

		frappe = Mock()
		http = Mock()
		self.invoice.type = "Subscription"
		self.invoice.get = vars(self.invoice).get
		self.client.receiver.return_value["registered"] = registered
		self.client.envelope.side_effect = lambda route, xml, ettn: ({}, xml)
		self.client.receipt.return_value = self.client.submit.return_value
		frappe.local.site = "cc-p341.test"
		endpoints = {"E-Invoice": "https://invoice.invalid", "E-Archive": "https://archive.invalid"}
		frappe.conf = {
			"press_tr_gib": dict(
				site=frappe.local.site,
				issuer=self.provider.issuer,
				mode="test",
				test=endpoints,
				binding="binding",
				signer="signer",
				key="seal",
				schema=self.provider.schema,
			)
		}
		frappe.get_doc.return_value = self.invoice
		frappe.get_attr.side_effect = {
			"binding": Mock(return_value=self.client),
			"signer": Mock(return_value=self.signer),
		}.__getitem__
		with patch.dict(sys.modules, {"frappe": frappe, "requests": http}):
			job = runpy.run_path(str(Path(__file__).parents[1] / "press_tr" / "gib_delivery.py"))
			job["enqueue_invoice"](self.invoice)
			frappe.enqueue.assert_called_once_with(
				"press_tr.gib_delivery.deliver", name="INV1", enqueue_after_commit=True
			)
			for _attempt in range(2):
				self.assertEqual(job["deliver"]("INV1"), "ABC2026000000001")
			http.post.assert_called_once()
			self.assertEqual(http.post.call_args.args[0], endpoints[kind])
			frappe.db.commit.assert_called_once()
