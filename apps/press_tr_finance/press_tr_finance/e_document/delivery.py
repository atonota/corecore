# SPDX-License-Identifier: MIT
"""Send a submitted Sales Invoice as e-Fatura or e-Arsiv and keep failures in the queue.

The queue is the set of submitted Sales Invoices whose e-document status is ``Pending``. Only a
manual command or the HTTP endpoint in ``press_tr_finance.api.e_document`` retries it.
"""

from uuid import uuid4

import frappe

from press_tr_finance.e_document.provider import (
	E_ARCHIVE,
	E_INVOICE,
	STATUS_PENDING,
	EDocument,
	EDocumentProvider,
	FakeProvider,
	ProviderError,
)

SALES_INVOICE = "Sales Invoice"
PROVIDER_KEY = "press_tr_finance_provider"
FAKE_FAIL_KEY = "press_tr_finance_fake_fail"
SKIPPED = "Skipped"
# One manual run retries at most this many queued invoices. The rest wait for the next run.
RETRY_BATCH = 100

FIELD_KIND = "custom_ptf_e_document_type"
FIELD_ETTN = "custom_ptf_ettn"
FIELD_STATUS = "custom_ptf_e_document_status"
FIELD_XML = "custom_ptf_e_document_xml"
FIELD_PDF = "custom_ptf_e_document_pdf"
FIELD_REGISTERED = "custom_ptf_e_invoice_registered"


def is_company_tax_number(tax_id: str) -> bool:
	"""A company tax number (VKN) has ten digits. A personal number has eleven."""
	return len(tax_id) == 10 and tax_id.isascii() and tax_id.isdigit()


def document_kind(customer) -> str:
	tax_id = (customer.tax_id or "").strip()
	registered = getattr(customer, FIELD_REGISTERED, 0) == 1
	return E_INVOICE if registered and is_company_tax_number(tax_id) else E_ARCHIVE


class EDocumentDelivery:
	def __init__(self, provider: EDocumentProvider, save_file):
		self.provider = provider
		self.save_file = save_file

	def deliver(self, invoice) -> str:
		"""Send the invoice once. A queued invoice keeps its ETTN and document type."""
		customer = frappe.get_doc("Customer", invoice.customer)
		customer.check_permission("read")
		queued = invoice.get(FIELD_STATUS) == STATUS_PENDING and bool(invoice.get(FIELD_ETTN))
		document = EDocument(
			ettn=invoice.get(FIELD_ETTN) if queued else str(uuid4()),
			kind=invoice.get(FIELD_KIND) if queued else document_kind(customer),
			invoice=invoice.name,
			company=invoice.company,
			customer=invoice.customer,
			tax_id=(customer.tax_id or "").strip(),
		)
		values = {
			FIELD_ETTN: document.ettn,
			FIELD_KIND: document.kind,
			FIELD_STATUS: STATUS_PENDING,
			FIELD_XML: None,
			FIELD_PDF: None,
		}
		try:
			xml = self.provider.send(document)
			status = self.provider.status(document.ettn)
			pdf = self.provider.pdf(document.ettn)
		except ProviderError:
			invoice.db_set(values)
			return STATUS_PENDING

		for field, extension, content in ((FIELD_XML, "xml", xml), (FIELD_PDF, "pdf", pdf)):
			attachment = self.save_file(
				f"{document.ettn}.{extension}", content, SALES_INVOICE, invoice.name, is_private=1
			)
			values[field] = attachment.file_url
		values[FIELD_STATUS] = status
		invoice.db_set(values)
		return status


def configured_provider() -> EDocumentProvider | None:
	"""Return the provider the site config names. Only ``fake`` exists in this app."""
	if frappe.conf.get(PROVIDER_KEY) != "fake":
		return None
	from frappe.utils.pdf import get_pdf

	return FakeProvider(get_pdf, fail=bool(frappe.conf.get(FAKE_FAIL_KEY)))


def delivery() -> EDocumentDelivery | None:
	provider = configured_provider()
	if provider is None:
		return None
	from frappe.utils.file_manager import save_file

	return EDocumentDelivery(provider, save_file)


def on_submit(doc, method=None):
	"""``doc_events`` hook: send the Sales Invoice when the site has a provider."""
	service = delivery()
	if service is None:
		return
	doc.check_permission("submit")
	service.deliver(doc)


def retry_invoice(name: str) -> str:
	"""Retry one queued invoice under a row lock. Anything else is skipped."""
	doc = frappe.get_doc(SALES_INVOICE, name, for_update=True)
	doc.check_permission("submit")
	frappe.get_doc("Company", doc.company).check_permission("read")
	service = delivery()
	if (
		service is None
		or doc.docstatus != 1
		or doc.get(FIELD_STATUS) != STATUS_PENDING
		or not doc.get(FIELD_ETTN)
	):
		return SKIPPED
	return service.deliver(doc)


def queued_invoices() -> list[str]:
	"""The oldest queued invoices the current user may submit, at most ``RETRY_BATCH``."""
	names = frappe.get_list(
		SALES_INVOICE,
		filters={"docstatus": 1, FIELD_STATUS: STATUS_PENDING},
		pluck="name",
		order_by="creation asc",
		limit=RETRY_BATCH,
	)
	return [name for name in names if frappe.has_permission(SALES_INVOICE, "submit", name)]
