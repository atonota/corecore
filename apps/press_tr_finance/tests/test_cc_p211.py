# SPDX-License-Identifier: MIT
import sys
import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

from press_tr_finance import hooks
from press_tr_finance.provider import FakeProvider


class InvoiceTests(unittest.TestCase):
    def setUp(self):
        self.invoice = Mock(
            doctype="Sales Invoice",
            docstatus=1,
            company="Example",
            customer="Buyer",
            custom_document_status="",
            custom_ettn=None,
        )
        self.invoice.name = "INV-1"
        self.invoice.db_set.side_effect = lambda values: vars(self.invoice).update(values)
        self.company = Mock()
        self.customer = SimpleNamespace(
            check_permission=Mock(), tax_id="1234567890", custom_e_invoice_registered=1
        )
        self.frappe = Mock(conf={"press_tr_finance_provider": "fake"})
        self.frappe.whitelist.side_effect = lambda **kwargs: lambda fn: fn
        self.frappe.get_doc.side_effect = lambda kind, name, **kw: {
            "Sales Invoice": self.invoice,
            "Customer": self.customer,
            "Company": self.company,
        }[kind]
        self.files = Mock()
        self.files.save_file.side_effect = lambda name, *a, **kw: SimpleNamespace(
            file_url="/private/files/" + name
        )
        modules = {"frappe": self.frappe, "frappe.utils.pdf": Mock(), "frappe.utils.file_manager": self.files}
        self.enterContext(patch.dict(sys.modules, modules))
        path, method = hooks.doc_events["Sales Invoice"]["on_submit"].rsplit(".", 1)
        self.api = import_module(path)
        self.submit = getattr(self.api, method)
        self.provider = FakeProvider(lambda html: b"%PDF-test")
        self.enterContext(patch.object(self.api, "FakeProvider", return_value=self.provider))

    def test_registered_customer_receives_invoice(self):
        self.submit(self.invoice, "on_submit")
        ettn = self.invoice.custom_ettn
        self.assertTrue(ettn)
        self.assertEqual(self.provider.sent[ettn].kind, "E-Invoice")
        self.assertEqual(self.provider.status(ettn), self.invoice.custom_document_status)
        self.assertTrue(self.invoice.custom_document_xml.endswith(".xml"))
        self.assertTrue(self.invoice.custom_document_pdf.endswith(".pdf"))
        for call in self.files.save_file.call_args_list:
            self.assertTrue(call.kwargs["is_private"])
            self.assertEqual(call.args[2:4], ("Sales Invoice", "INV-1"))

    def test_unregistered_customer_receives_archive(self):
        self.customer.custom_e_invoice_registered = 0
        self.submit(self.invoice, "on_submit")
        self.assertEqual(self.provider.sent[self.invoice.custom_ettn].kind, "E-Archive")

    def test_missing_tax_number_receives_archive(self):
        self.customer.tax_id = ""
        self.submit(self.invoice, "on_submit")
        self.assertEqual(self.provider.sent[self.invoice.custom_ettn].kind, "E-Archive")

    def test_failed_submission_retries_once(self):
        self.provider.fail = True
        self.submit(self.invoice, "on_submit")
        self.assertEqual(self.invoice.custom_document_status, "Pending")
        self.assertFalse(self.provider.sent)
        self.provider.fail = False
        with patch.object(self.provider, "send", wraps=self.provider.send) as send:
            self.api.retry("INV-1")
            self.api.retry("INV-1")
            send.assert_called_once()
        self.assertEqual(self.invoice.custom_document_status, "Sent")
        self.frappe.get_doc.assert_any_call("Sales Invoice", "INV-1", for_update=True)

    def test_company_permission_required_before_retry(self):
        self.company.check_permission.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.api.retry("INV-1")
        self.invoice.check_permission.assert_called_once_with("submit")
        self.assertFalse(self.provider.sent)

    def test_disabled_site_does_not_send(self):
        self.frappe.conf.clear()
        self.submit(self.invoice, "on_submit")
        self.invoice.db_set.assert_not_called()

    def test_cancelled_invoice_stays_unsent(self):
        self.invoice.docstatus = 2
        self.invoice.custom_document_status = "Pending"
        self.invoice.custom_ettn = "test"
        self.assertEqual(self.api.retry("INV-1"), "Skipped")
        self.assertFalse(self.provider.sent)

    def test_personal_number_is_not_a_company_tax_number(self):
        self.customer.tax_id = "12345678901"
        self.submit(self.invoice, "on_submit")
        self.assertEqual(self.provider.sent[self.invoice.custom_ettn].kind, "E-Archive")
