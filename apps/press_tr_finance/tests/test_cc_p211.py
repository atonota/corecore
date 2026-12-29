# SPDX-License-Identifier: MIT
"""CC-P211: a submitted Sales Invoice goes out as e-Fatura or e-Arsiv through the fake provider.

The tests start where the product starts. The submit path is the ``doc_events`` hook in
``hooks.py``. The retry path is the whitelisted ``retry_e_documents`` method. ``frappe`` is a
stub module, so no bench runs here. Every company, customer and number is made-up sample data.

- CC-P211-A: a registered customer with a tax number gets an e-Fatura and the ETTN is written.
- CC-P211-B: a customer that is not registered gets an e-Arsiv document.
- CC-P211-C: a provider error keeps the invoice queued and one retry sends it once.
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from press_tr_finance import hooks  # noqa: E402
from press_tr_finance.e_document.provider import FakeProvider  # noqa: E402

PREFIX = "custom_ptf_"


class PermissionDenied(Exception):
	pass


class Record(SimpleNamespace):
	"""A document with ``get``, ``db_set`` and ``check_permission`` like ``frappe.model.Document``."""

	def __init__(self, allowed=("read", "submit"), **values):
		super().__init__(**values)
		self.allowed = set(allowed)
		self.db_set_calls = []

	def get(self, key, default=None):
		return getattr(self, key, default)

	def db_set(self, values):
		self.db_set_calls.append(dict(values))
		vars(self).update(values)

	def check_permission(self, ptype):
		if ptype not in self.allowed:
			raise PermissionDenied(ptype)


class EDocumentTests(unittest.TestCase):
	def setUp(self):
		self.customer = Record(name="Sample Buyer Ltd", tax_id="1234567890")
		setattr(self.customer, PREFIX + "e_invoice_registered", 1)
		self.company = Record(name="Example Operations Ltd")
		self.invoice = Record(
			doctype="Sales Invoice",
			name="ACC-SINV-SAMPLE-1",
			docstatus=1,
			company=self.company.name,
			customer=self.customer.name,
		)
		self.conf = {"press_tr_finance_provider": "fake"}
		self.files = []
		self.user = "accountant@example.test"
		self.provider = FakeProvider(lambda html: b"%PDF-test " + html.encode())
		self.enterContext(patch.dict(sys.modules, self.stub_modules()))
		for name in [m for m in sys.modules if m.startswith("press_tr_finance.") and "provider" not in m]:
			sys.modules.pop(name)
		self.provider_class = Mock(return_value=self.provider)

	def stub_modules(self):
		test = self
		frappe = ModuleType("frappe")
		frappe.__path__ = []
		frappe.PermissionError = PermissionDenied
		frappe.conf = self.conf

		class Session:
			@property
			def user(self):
				return test.user

		frappe.session = Session()
		frappe._ = lambda text: text
		frappe.whitelist = lambda **kwargs: lambda function: function

		def throw(message, exc=Exception):
			raise exc(message)

		def get_doc(doctype, name, for_update=False):
			test.locks.append((doctype, name, for_update))
			return {
				"Sales Invoice": test.invoice,
				"Customer": test.customer,
				"Company": test.company,
			}[doctype]

		def get_list(doctype, filters, pluck, order_by, limit):
			test.list_limits.append(limit)
			rows = [test.invoice]
			return [
				getattr(row, pluck)
				for row in rows
				if all(row.get(key) == expected for key, expected in filters.items())
			]

		frappe.throw = throw
		frappe.get_doc = get_doc
		frappe.get_list = get_list
		frappe.has_permission = lambda doctype, ptype, name=None: ptype in test.invoice.allowed
		self.locks = []
		self.list_limits = []

		file_manager = ModuleType("frappe.utils.file_manager")

		def save_file(fname, content, dt, dn, is_private=0):
			test.files.append((fname, content, dt, dn, is_private))
			return SimpleNamespace(file_url=f"/private/files/{fname}")

		file_manager.save_file = save_file
		pdf = ModuleType("frappe.utils.pdf")
		pdf.get_pdf = lambda html: b"%PDF"
		utils_package = ModuleType("frappe.utils")
		utils_package.__path__ = []
		return {
			"frappe": frappe,
			"frappe.utils": utils_package,
			"frappe.utils.file_manager": file_manager,
			"frappe.utils.pdf": pdf,
		}

	def hook(self, event):
		path = hooks.doc_events["Sales Invoice"][event]
		module, function = path.rsplit(".", 1)
		loaded = importlib.import_module(module)
		self.enterContext(patch.object(loaded, "FakeProvider", self.provider_class))
		return getattr(loaded, function)

	def retry_endpoint(self):
		self.hook("on_submit")
		return importlib.import_module("press_tr_finance.api.e_document").retry_e_documents

	def field(self, name):
		return self.invoice.get(PREFIX + name)

	def test_cc_p211_a_registered_customer_receives_e_invoice(self):
		self.hook("on_submit")(self.invoice, "on_submit")
		ettn = self.field("ettn")
		self.assertRegex(ettn, r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}$")
		self.assertEqual(self.provider.sent[ettn].kind, "E-Invoice")
		self.assertEqual(self.provider.sent[ettn].tax_id, "1234567890")
		self.assertEqual(self.field("e_document_type"), "E-Invoice")
		self.assertEqual(self.field("e_document_status"), "Sent")
		self.assertEqual(self.field("e_document_xml"), f"/private/files/{ettn}.xml")
		self.assertEqual(self.field("e_document_pdf"), f"/private/files/{ettn}.pdf")
		xml, pdf = self.files
		self.assertIn(f"<ettn>{ettn}</ettn>".encode(), xml[1])
		self.assertTrue(pdf[1].startswith(b"%PDF"))
		for saved in self.files:
			self.assertEqual(saved[2:], ("Sales Invoice", "ACC-SINV-SAMPLE-1", 1))

	def test_cc_p211_b_unregistered_customer_receives_e_archive(self):
		setattr(self.customer, PREFIX + "e_invoice_registered", 0)
		self.hook("on_submit")(self.invoice, "on_submit")
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")
		self.assertEqual(self.field("e_document_type"), "E-Archive")

	def test_registered_customer_without_tax_number_receives_e_archive(self):
		self.customer.tax_id = ""
		self.hook("on_submit")(self.invoice, "on_submit")
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")

	def test_personal_number_is_not_a_company_tax_number(self):
		self.customer.tax_id = "12345678901"
		self.hook("on_submit")(self.invoice, "on_submit")
		self.assertEqual(self.provider.sent[self.field("ettn")].kind, "E-Archive")

	def test_cc_p211_c_failed_send_stays_queued_and_retry_sends_once(self):
		self.provider.fail = True
		self.hook("on_submit")(self.invoice, "on_submit")
		ettn = self.field("ettn")
		self.assertEqual(self.field("e_document_status"), "Pending")
		self.assertEqual(self.field("e_document_type"), "E-Invoice")
		self.assertEqual(self.provider.sent, {})
		self.assertEqual(self.files, [])

		self.provider.fail = False
		retry = self.retry_endpoint()
		with patch.object(self.provider, "send", wraps=self.provider.send) as send:
			self.assertEqual(retry(), {"ACC-SINV-SAMPLE-1": "Sent"})
			self.assertEqual(retry(invoice="ACC-SINV-SAMPLE-1"), {"ACC-SINV-SAMPLE-1": "Skipped"})
			self.assertEqual(retry(), {})
			send.assert_called_once()
		self.assertEqual(list(self.provider.sent), [ettn])
		self.assertEqual(self.field("ettn"), ettn)
		self.assertEqual(self.field("e_document_status"), "Sent")
		self.assertIn(("Sales Invoice", "ACC-SINV-SAMPLE-1", True), self.locks)
		self.assertEqual(set(self.list_limits), {100})

	def test_retry_while_provider_still_fails_keeps_queue(self):
		self.provider.fail = True
		self.hook("on_submit")(self.invoice, "on_submit")
		ettn = self.field("ettn")
		self.assertEqual(self.retry_endpoint()(), {"ACC-SINV-SAMPLE-1": "Pending"})
		self.assertEqual(self.field("ettn"), ettn)

	def test_guest_cannot_retry(self):
		retry = self.retry_endpoint()
		self.user = "Guest"
		with self.assertRaises(PermissionDenied):
			retry(invoice="ACC-SINV-SAMPLE-1")
		self.assertEqual(self.locks, [])

	def test_retry_needs_submit_and_company_permission(self):
		self.provider.fail = True
		self.hook("on_submit")(self.invoice, "on_submit")
		self.provider.fail = False
		retry = self.retry_endpoint()
		self.company.allowed = set()
		with self.assertRaises(PermissionDenied):
			retry(invoice="ACC-SINV-SAMPLE-1")
		self.company.allowed = {"read"}
		self.invoice.allowed = {"read"}
		for call in (retry, lambda: retry(invoice="ACC-SINV-SAMPLE-1")):
			with self.assertRaises(PermissionDenied):
				call()
		self.assertEqual(self.provider.sent, {})

	def test_cancelled_invoice_is_not_retried(self):
		self.provider.fail = True
		self.hook("on_submit")(self.invoice, "on_submit")
		self.provider.fail = False
		self.invoice.docstatus = 2
		self.assertEqual(self.retry_endpoint()(invoice="ACC-SINV-SAMPLE-1"), {"ACC-SINV-SAMPLE-1": "Skipped"})
		self.assertEqual(self.provider.sent, {})

	def test_site_without_provider_sends_nothing(self):
		self.conf.clear()
		self.hook("on_submit")(self.invoice, "on_submit")
		self.assertEqual(self.invoice.db_set_calls, [])
		self.provider_class.assert_not_called()


if __name__ == "__main__":
	unittest.main()
