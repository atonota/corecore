# SPDX-License-Identifier: MIT
from uuid import uuid4

import frappe
from frappe.utils.file_manager import save_file

from press_tr_finance.provider import DeliveryError, Document, FakeProvider, Provider


class Delivery:
    def __init__(self, provider: Provider):
        self.provider = provider

    def deliver(self, invoice, *, pending=False):
        customer = frappe.get_doc("Customer", invoice.customer)
        customer.check_permission("read")
        tax_id = (customer.tax_id or "").strip()
        has_tax_number = len(tax_id) == 10 and tax_id.isascii() and tax_id.isdigit()
        registered = customer.custom_e_invoice_registered == 1 and has_tax_number
        kind = "E-Invoice" if registered else "E-Archive"
        document = Document(
            invoice.custom_ettn if pending else str(uuid4()),
            invoice.name,
            invoice.company,
            invoice.customer,
            tax_id,
            invoice.custom_document_kind if pending else kind,
        )
        values = {
            "custom_ettn": document.ettn,
            "custom_document_kind": document.kind,
            "custom_document_status": "Pending",
            "custom_document_xml": None,
            "custom_document_pdf": None,
        }
        try:
            xml = self.provider.send(document)
            status = self.provider.status(document.ettn)
            pdf = self.provider.pdf(document.ettn)
        except DeliveryError:
            invoice.db_set(values)
            return "Pending"

        for extension, file_content in (("xml", xml), ("pdf", pdf)):
            attachment = save_file(
                f"{document.ettn}.{extension}", file_content, "Sales Invoice", invoice.name, is_private=1
            )
            values[f"custom_document_{extension}"] = attachment.file_url
        values["custom_document_status"] = status
        invoice.db_set(values)
        return status


def _delivery():
    from frappe.utils.pdf import get_pdf

    return Delivery(FakeProvider(get_pdf, fail=bool(frappe.conf.get("press_tr_finance_fake_fail"))))


def on_submit(doc, method=None):
    if frappe.conf.get("press_tr_finance_provider") == "fake":
        doc.check_permission("submit")
        _delivery().deliver(doc)


@frappe.whitelist(methods=["POST"])
def retry(invoice: str) -> str:
    """Retry a queued invoice from bench execute or an authenticated POST."""
    if frappe.session.user == "Guest":
        raise frappe.PermissionError
    doc = frappe.get_doc("Sales Invoice", invoice, for_update=True)
    doc.check_permission("submit")
    frappe.get_doc("Company", doc.company).check_permission("read")
    if (
        frappe.conf.get("press_tr_finance_provider") != "fake"
        or doc.docstatus != 1
        or doc.custom_document_status != "Pending"
        or not doc.custom_ettn
    ):
        return "Skipped"
    return _delivery().deliver(doc, pending=True)
