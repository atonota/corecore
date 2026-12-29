# SPDX-License-Identifier: AGPL-3.0
"""CC-P212: the operations site writes the e-invoice result back to the Press invoice.

The tests call the product endpoints the callers use:

- ``press_tr.api.billing.record_e_invoice_result``: the operations site sends the signed result
  of one e-invoice over the private network.
- ``press_tr.api.billing.download_e_invoice_pdf``: a team owner or admin asks for the invoice PDF.

An in-memory ``frappe`` stands in for Press. The data is made up. No GIB system is reached: the
operations site and its e-invoice provider are represented only by the signed request body.

The expected values come from the task (CC-P212-A, CC-P212-B, CC-P212-C) and from
``contracts/press_tr.openapi.yaml``.
"""

import base64
import hashlib
import hmac
import json
import sys
import time
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from iyzico_stubs import FakeFrappe, FakeIyzico, load, load_file
from test_cc_p173 import FakeCustomer
from test_iyzico_webhook import BASE_URL, CONF

try:
	import yaml
except ImportError:  # The contract test needs PyYAML; dev/requirements-contract-tests.txt has it.
	yaml = None

EInvoiceAccessTests = load_file("press_tr/api/test_billing.py").EInvoiceAccessTests

SIGNING_KEY = "operations-site-test-key-0123456789abcdef"
INVOICE = "INV-2026-0001"
OTHER_INVOICE = "INV-2026-0002"
ETTN = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER_ETTN = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
PDF = b"%PDF-1.7\n% approved e-invoice of a made-up customer\n%%EOF\n"
XML = b'<?xml version="1.0" encoding="UTF-8"?><Invoice><UUID>0f8fad5b</UUID></Invoice>'
FIELDS = ("e_invoice_type", "ettn", "gib_status", "e_invoice_pdf", "e_invoice_xml")
APP = Path(__file__).resolve().parents[1] / "press_tr"
CONTRACT = Path(__file__).resolve().parents[3] / "contracts/press_tr.openapi.yaml"
if not CONTRACT.exists():
	CONTRACT = Path(__file__).with_name("press_tr.openapi.yaml")


class FileFrappe(FakeFrappe):
	"""Adds the "File" record of Frappe: a private file gets its URL and keeps its content."""

	def insert(self, document):
		if document.doctype == "File":
			document.file_url = f"/private/files/{document.file_name}"
		super().insert(document)

	def module(self):
		frappe = super().module()
		get_doc = frappe.get_doc

		def get_file_or_doc(doctype_or_values, name=None, for_update=False):
			document = get_doc(doctype_or_values, name, for_update)
			if getattr(document, "doctype", None) == "File" and name:
				content = document.content
				document.get_content = lambda: content
			return document

		frappe.get_doc = get_file_or_doc
		return frappe


def result_body(**changes):
	body = {
		"invoice": INVOICE,
		"e_invoice_type": "E-Archive",
		"ettn": ETTN,
		"gib_status": "Approved",
		"pdf": base64.b64encode(PDF).decode(),
		"xml": base64.b64encode(XML).decode(),
	}
	body.update(changes)
	return json.dumps(body).encode()


def signed_headers(raw, key=SIGNING_KEY, timestamp=None):
	stamp = str(int(time.time()) if timestamp is None else timestamp)
	signature = hmac.new(key.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
	return {"X-PTR-Timestamp": stamp, "X-PTR-Signature": signature}


class EInvoiceResultCase(unittest.TestCase):
	def setUp(self):
		self.fake = FileFrappe(CONF | {"press_e_invoice_result_secret": SIGNING_KEY})
		self.fake.records["Invoice"] = {
			INVOICE: {"team": "team-a", "status": "Unpaid", "invoice_pdf": None},
			OTHER_INVOICE: {"team": "team-b", "status": "Unpaid", "invoice_pdf": None},
		}
		self.fake.commit()
		self.customer = FakeCustomer()
		patcher = patch.dict(sys.modules, {"press_tr.press_identity.customer": self.customer.module()})
		patcher.start()
		self.addCleanup(patcher.stop)
		_e_invoice, self.billing = load(
			self, self.fake, FakeIyzico(BASE_URL), "press_tr.e_invoice", "press_tr.api.billing"
		)
		self.frappe = sys.modules["frappe"]

	def send(self, raw, headers):
		self.fake.request.body, self.fake.request.headers = raw, dict(headers)
		answer = self.billing.record_e_invoice_result()
		self.fake.commit()
		return answer

	def invoice(self, name=INVOICE):
		return self.fake.committed["Invoice"][name]

	def download(self, invoice=INVOICE):
		self.customer.form = {"invoice": invoice}
		self.frappe.local.response = {}
		self.billing.download_e_invoice_pdf(invoice)
		return self.frappe.local.response


class OperationsSiteWritesResultTest(EInvoiceResultCase):
	"""CC-P212-A: the operations site sends an approved result. The invoice shows ETTN and status."""

	def test_approved_result_is_written_to_the_invoice(self):
		raw = result_body()
		answer = self.send(raw, signed_headers(raw))

		self.assertEqual(
			answer, {"invoice": INVOICE, "ettn": ETTN, "gib_status": "Approved", "changed": True}
		)
		invoice = self.invoice()
		self.assertEqual(invoice["ettn"], ETTN)
		self.assertEqual(invoice["gib_status"], "Approved")
		self.assertEqual(invoice["e_invoice_type"], "E-Archive")
		self.assertEqual(invoice["e_invoice_pdf"], f"/private/files/{ETTN}.pdf")
		self.assertEqual(invoice["e_invoice_xml"], f"/private/files/{ETTN}.xml")
		# Press's own invoice download reads invoice_pdf, so it serves the approved PDF too.
		self.assertEqual(invoice["invoice_pdf"], invoice["e_invoice_pdf"])
		files = list(self.fake.committed["File"].values())
		self.assertEqual({row["file_name"] for row in files}, {f"{ETTN}.pdf", f"{ETTN}.xml"})
		for row in files:
			self.assertEqual(row["is_private"], 1)
			self.assertEqual((row["attached_to_doctype"], row["attached_to_name"]), ("Invoice", INVOICE))
		self.assertEqual(
			self.invoice(OTHER_INVOICE), {"team": "team-b", "status": "Unpaid", "invoice_pdf": None}
		)

	def test_pending_result_then_approval_and_a_repeat(self):
		pending = result_body(gib_status="Pending", pdf=None, xml=None)
		self.send(pending, signed_headers(pending))
		self.assertEqual(self.invoice()["gib_status"], "Pending")
		self.assertEqual(self.invoice()["ettn"], ETTN)
		self.assertIsNone(self.invoice()["invoice_pdf"])

		approved = result_body()
		self.send(approved, signed_headers(approved))
		again = self.send(approved, signed_headers(approved))

		self.assertFalse(again["changed"])
		self.assertEqual(self.invoice()["gib_status"], "Approved")
		self.assertEqual(len(self.fake.committed["File"]), 2)

	def test_approved_invoice_keeps_its_ettn(self):
		raw = result_body()
		self.send(raw, signed_headers(raw))
		before = dict(self.invoice())

		for body in (result_body(ettn=OTHER_ETTN), result_body(gib_status="Pending", pdf=None, xml=None)):
			with self.subTest(body=body[:60]), self.assertRaises(self.billing.e_invoice.ResultConflictError):
				self.send(body, signed_headers(body))
			self.fake.rollback()
		self.assertEqual(self.invoice(), before)

	def test_invalid_results_change_nothing(self):
		bodies = (
			result_body(ettn="not-an-ettn"),
			result_body(gib_status="Done"),
			result_body(e_invoice_type="Paper"),
			result_body(pdf=None),
			result_body(pdf=base64.b64encode(b"<html>not a pdf</html>").decode()),
			result_body(xml="%%%not-base64"),
			result_body(invoice="INV-UNKNOWN"),
			b"[]",
		)
		for raw in bodies:
			with self.subTest(raw=raw[:60]), self.assertRaises(Exception):
				self.send(raw, signed_headers(raw))
			self.fake.rollback()
		self.assertNotIn("ettn", self.invoice())
		self.assertNotIn("File", self.fake.committed)

	def test_invoice_schema_has_the_five_read_only_fields(self):
		created = {}
		frappe_module = ModuleType("frappe")
		custom_field = ModuleType("frappe.custom.doctype.custom_field.custom_field")
		custom_field.create_custom_fields = created.update
		modules = {
			"frappe": frappe_module,
			"frappe.custom": ModuleType("frappe.custom"),
			"frappe.custom.doctype": ModuleType("frappe.custom.doctype"),
			"frappe.custom.doctype.custom_field": ModuleType("frappe.custom.doctype.custom_field"),
			"frappe.custom.doctype.custom_field.custom_field": custom_field,
		}
		with patch.dict(sys.modules, modules):
			sys.modules.pop("press_tr.invoice_schema", None)
			from press_tr import invoice_schema

			invoice_schema.sync_invoice_fields()
			sys.modules.pop("press_tr.invoice_schema", None)
		fields = {field["fieldname"]: field for field in created["Invoice"]}
		for name in FIELDS:
			with self.subTest(field=name):
				self.assertEqual(fields[name]["read_only"], 1)
				self.assertEqual(fields[name]["no_copy"], 1)
				self.assertTrue(fields[name]["description"])
		self.assertEqual(fields["e_invoice_pdf"]["fieldtype"], "Attach")
		self.assertEqual(fields["e_invoice_xml"]["fieldtype"], "Attach")


class CustomerDownloadsApprovedPdfTest(EInvoiceResultCase):
	"""CC-P212-B: the customer asks for the invoice PDF. The approved e-invoice PDF comes back."""

	def test_customer_gets_the_approved_pdf(self):
		raw = result_body()
		self.send(raw, signed_headers(raw))

		response = self.download()

		self.assertEqual(response["type"], "download")
		self.assertEqual(response["filename"], f"{INVOICE}.pdf")
		self.assertEqual(response["filecontent"], PDF)

	def test_pdf_is_not_given_before_approval(self):
		pending = result_body(gib_status="Pending", pdf=None, xml=None)
		self.send(pending, signed_headers(pending))

		with self.assertRaises(self.frappe.DoesNotExistError):
			self.download()

	def test_invoice_of_another_team_is_not_found(self):
		raw = result_body(invoice=OTHER_INVOICE)
		self.send(raw, signed_headers(raw))

		with self.assertRaises(self.frappe.DoesNotExistError):
			self.download(OTHER_INVOICE)

	def test_guest_and_non_admin_are_refused(self):
		raw = result_body()
		self.send(raw, signed_headers(raw))
		for change in ({"signed_in": False}, {"admin": False}):
			with self.subTest(change=change):
				self.customer.signed_in, self.customer.admin = True, True
				for flag, setting in change.items():
					setattr(self.customer, flag, setting)
				with self.assertRaises(PermissionError):
					self.download()


class UnsignedResultIsRefusedTest(EInvoiceResultCase):
	"""CC-P212-C: an unsigned write-back gets 401 and the invoice does not change."""

	def test_unsigned_or_wrongly_signed_result_gets_401(self):
		raw = result_body()
		good = signed_headers(raw)
		cases = {
			"no headers": {},
			"no signature": {"X-PTR-Timestamp": good["X-PTR-Timestamp"]},
			"other key": signed_headers(raw, key="another-test-key-0123456789abcdef0123"),
			"old timestamp": signed_headers(raw, timestamp=int(time.time()) - 3600),
			"changed body": good,
		}
		for name, headers in cases.items():
			body = result_body(gib_status="Rejected") if name == "changed body" else raw
			with self.subTest(case=name):
				with self.assertRaises(self.billing.e_invoice.InvalidSignatureError) as refused:
					self.send(body, headers)
				self.assertEqual(refused.exception.http_status_code, 401)
				self.fake.rollback()
		self.assertEqual(self.invoice(), {"team": "team-a", "status": "Unpaid", "invoice_pdf": None})
		self.assertNotIn("File", self.fake.committed)

	def test_missing_secret_refuses_every_result(self):
		self.fake.conf.pop("press_e_invoice_result_secret")
		self.frappe.conf = SimpleNamespace(**self.fake.conf)
		raw = result_body()

		with self.assertRaises(self.billing.e_invoice.ResultNotConfiguredError):
			self.send(raw, signed_headers(raw))
		self.assertEqual(self.invoice(), {"team": "team-a", "status": "Unpaid", "invoice_pdf": None})


class Access(EInvoiceAccessTests, EInvoiceResultCase):
	"""The endpoint access tests of ``press_tr/api/test_billing.py``."""

	result_body = staticmethod(result_body)
	signed_headers = staticmethod(signed_headers)

	@property
	def signature_error(self):
		return self.billing.e_invoice.InvalidSignatureError

	def approve(self):
		raw = result_body()
		self.send(raw, signed_headers(raw))

	def assertInvoiceUnchanged(self):
		self.assertEqual(self.invoice(), {"team": "team-a", "status": "Unpaid", "invoice_pdf": None})
		self.assertNotIn("File", self.fake.committed)


@unittest.skipIf(yaml is None, "Run with PyYAML installed")
class ContractTest(unittest.TestCase):
	def test_endpoints_are_in_the_contract(self):
		paths = yaml.safe_load(CONTRACT.read_text())["paths"]
		write = paths["/api/method/press_tr.api.billing.record_e_invoice_result"]["post"]
		self.assertEqual(write["security"], [])
		self.assertIn("401", write["responses"])
		names = {parameter["name"] for parameter in write["parameters"]}
		self.assertEqual(names, {"X-PTR-Timestamp", "X-PTR-Signature"})
		schema = write["requestBody"]["content"]["application/json"]["schema"]
		self.assertEqual(
			set(schema["properties"]), {"invoice", "e_invoice_type", "ettn", "gib_status", "pdf", "xml"}
		)
		read = paths["/api/method/press_tr.api.billing.download_e_invoice_pdf"]["post"]
		self.assertEqual(read["x-frappe-original"], ["billing.invoice_pdf"])
		self.assertIn("application/pdf", read["responses"]["200"]["content"])
		self.assertIn("404", read["responses"])


if __name__ == "__main__":
	unittest.main()
