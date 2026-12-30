# SPDX-License-Identifier: MIT
"""Send a submitted Sales Invoice as e-Fatura or e-Arsiv and keep failures in the queue.

Delivery has two steps. ``on_submit`` reserves the ETTN in the submit transaction and asks for
a send after that transaction commits. The send step commits ``Sending`` with the same ETTN
before it calls the provider. So a send that breaks off half way is retried with the same ETTN
and the provider keeps one document.

The queue is the set of submitted Sales Invoices whose e-document status is ``Pending`` or
``Sending``. Only a manual command or the HTTP endpoint in ``press_tr_finance.api.e_document``
retries it. A sent invoice can not be cancelled until the provider shows its e-document as
cancelled or rejected.
"""

from datetime import datetime
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from press_tr_finance.e_document.provider import (
	DELIVERED_STATUSES,
	E_ARCHIVE,
	E_INVOICE,
	RESOLVED_STATUSES,
	STATUS_DROPPED,
	STATUS_PENDING,
	STATUS_SENDING,
	EDocument,
	EDocumentProvider,
	FakeProvider,
	ProviderError,
)

SALES_INVOICE = "Sales Invoice"
PROVIDER_KEY = "press_tr_finance_provider"
FAKE_FAIL_KEY = "press_tr_finance_fake_fail"
# The fake provider runs only with developer_mode or this trial site flag, never on a live site.
TRIAL_SITE_KEY = "press_tr_finance_trial_site"
SKIPPED = "Skipped"
FAILED = "Failed"
# One manual run retries at most this many queued invoices. The rest wait for the next run.
RETRY_BATCH = 100

FIELD_KIND = "custom_ptf_e_document_type"
FIELD_ETTN = "custom_ptf_ettn"
FIELD_STATUS = "custom_ptf_e_document_status"
FIELD_XML = "custom_ptf_e_document_xml"
FIELD_PDF = "custom_ptf_e_document_pdf"
# Every try raises the attempt number, so a late refusal can tell that a later try started.
FIELD_ATTEMPT = "custom_ptf_e_document_attempt"
# The queue retries the least recently tried invoices first.
FIELD_LAST_TRY = "custom_ptf_e_document_last_try"
FIELD_REGISTERED = "custom_ptf_e_invoice_registered"
# Only the app writes these fields, through ``db_set``. A user save may not change them.
PROTECTED_FIELDS = (FIELD_KIND, FIELD_ETTN, FIELD_STATUS, FIELD_XML, FIELD_PDF, FIELD_ATTEMPT, FIELD_LAST_TRY)
QUEUED_STATUSES = (STATUS_PENDING, STATUS_SENDING)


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

	@staticmethod
	def reserve(invoice) -> None:
		"""Write a new ETTN and the document type with status ``Pending``. A queued invoice keeps them."""
		if invoice.get(FIELD_ETTN):
			return
		customer = frappe.get_doc("Customer", invoice.customer)
		customer.check_permission("read")
		invoice.db_set(
			{
				FIELD_ETTN: str(uuid4()),
				FIELD_KIND: document_kind(customer),
				FIELD_STATUS: STATUS_PENDING,
				FIELD_XML: None,
				FIELD_PDF: None,
			}
		)

	def deliver(self, invoice) -> str:
		"""Send the reserved document once. The caller holds the row lock of ``invoice``.

		``Sending``, the attempt number and the ETTN are committed before the provider call. Only a
		``ProviderError`` from ``send`` of an invoice that was ``Pending`` before this try puts it
		back to ``Pending``, and only while no later try started. Every other error and every
		unknown provider status leaves ``Sending``: the provider may have the document, so the
		cancel stays blocked and the retry sends the same ETTN.
		"""
		previous = invoice.get(FIELD_STATUS)
		attempt = (invoice.get(FIELD_ATTEMPT) or 0) + 1
		customer = frappe.get_doc("Customer", invoice.customer)
		customer.check_permission("read")
		document = EDocument(
			ettn=invoice.get(FIELD_ETTN),
			kind=invoice.get(FIELD_KIND),
			invoice=invoice.name,
			company=invoice.company,
			customer=invoice.customer,
			tax_id=(customer.tax_id or "").strip(),
		)
		invoice.db_set({FIELD_STATUS: STATUS_SENDING, FIELD_ATTEMPT: attempt, FIELD_LAST_TRY: now_datetime()})
		frappe.db.commit()
		try:
			xml = self.provider.send(document)
		except ProviderError:
			if previous != STATUS_PENDING:
				return STATUS_SENDING
			current = self.lock(invoice)
			if current[FIELD_STATUS] != STATUS_SENDING or current[FIELD_ATTEMPT] != attempt:
				return self.release(current[FIELD_STATUS])
			return self.write(invoice, {FIELD_STATUS: STATUS_PENDING})
		except Exception:
			return self.no_result(invoice)
		try:
			status = self.provider.status(document.ettn)
			pdf = self.provider.pdf(document.ettn) if status in DELIVERED_STATUSES else None
		except Exception:
			return self.no_result(invoice)
		if status not in DELIVERED_STATUSES:
			return self.no_result(invoice)

		# A parallel try may have refused meanwhile, so a known result also replaces ``Pending``.
		# A parallel try that already wrote its result keeps it and its files.
		current = self.lock(invoice)[FIELD_STATUS]
		if current not in QUEUED_STATUSES:
			return self.release(current)
		values = {FIELD_STATUS: status}
		for field, extension, content in ((FIELD_XML, "xml", xml), (FIELD_PDF, "pdf", pdf)):
			attachment = self.save_file(
				f"{document.ettn}.{extension}", content, SALES_INVOICE, invoice.name, is_private=1
			)
			values[field] = attachment.file_url
		return self.write(invoice, values)

	@staticmethod
	def lock(invoice) -> dict:
		"""Lock and read the row again after the provider call."""
		return frappe.db.get_value(
			SALES_INVOICE, invoice.name, [FIELD_STATUS, FIELD_ATTEMPT], as_dict=True, for_update=True
		)

	@staticmethod
	def release(status: str) -> str:
		frappe.db.commit()
		return status

	@staticmethod
	def write(invoice, values: dict) -> str:
		invoice.db_set(values)
		frappe.db.commit()
		return values[FIELD_STATUS]

	@staticmethod
	def no_result(invoice) -> str:
		frappe.log_error(
			_("The electronic document send ended without a result."),
			reference_doctype=SALES_INVOICE,
			reference_name=invoice.name,
			defer_insert=True,
		)
		return STATUS_SENDING


def configured_provider() -> EDocumentProvider | None:
	"""Return the provider the site config names. Only ``fake`` exists in this app."""
	if frappe.conf.get(PROVIDER_KEY) != "fake":
		return None
	if not (frappe.conf.get("developer_mode") or frappe.conf.get(TRIAL_SITE_KEY)):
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
	"""``doc_events`` hook: reserve the ETTN now and send after the submit commits."""
	service = delivery()
	if service is None:
		return
	if doc.get("is_return"):
		frappe.throw(
			_("A return invoice can not be sent as an electronic document yet. Do not submit it."),
			frappe.ValidationError,
		)
	doc.check_permission("submit")
	frappe.get_doc("Company", doc.company).check_permission("read")
	service.reserve(doc)
	frappe.db.after_commit.add(lambda: send_after_commit(doc.name))


def send_after_commit(name: str) -> str:
	"""Send a freshly submitted invoice. A failure leaves it in the queue for the manual retry.

	The submit is already committed, so an error here is logged and not shown to the user.
	"""
	try:
		return retry_invoice(name)
	except Exception:
		frappe.db.rollback()
		frappe.log_error(
			_("The electronic document retry of this invoice failed."),
			reference_doctype=SALES_INVOICE,
			reference_name=name,
		)
		return FAILED


def retry_invoice(name: str) -> str:
	"""Retry one queued invoice under a row lock. Anything else is skipped."""
	doc = frappe.get_doc(SALES_INVOICE, name, for_update=True)
	doc.check_permission("submit")
	service = delivery()
	queued = (
		service is not None
		and doc.docstatus == 1
		and doc.get(FIELD_STATUS) in QUEUED_STATUSES
		and bool(doc.get(FIELD_ETTN))
	)
	previous_attempt = doc.get(FIELD_ATTEMPT)
	try:
		frappe.get_doc("Company", doc.company).check_permission("read")
		if not queued:
			return SKIPPED
		return service.deliver(doc)
	except Exception:
		if queued and doc.get(FIELD_ATTEMPT) == previous_attempt:
			frappe.db.rollback()
			current = EDocumentDelivery.lock(doc)
			if (
				current
				and current[FIELD_STATUS] in QUEUED_STATUSES
				and current[FIELD_ATTEMPT] == previous_attempt
			):
				doc.db_set(FIELD_LAST_TRY, now_datetime())
			frappe.db.commit()
		raise


def queued_invoices() -> list[str]:
	"""The least recently tried queued invoices the user may submit, at most ``RETRY_BATCH``."""
	permitted = []
	start = 0
	while len(permitted) < RETRY_BATCH:
		names = frappe.get_list(
			SALES_INVOICE,
			filters={"docstatus": 1, FIELD_STATUS: ["in", QUEUED_STATUSES]},
			pluck="name",
			order_by=f"{FIELD_LAST_TRY} asc, name asc",
			limit_start=start,
			limit=RETRY_BATCH,
		)
		for name in names:
			if frappe.has_permission(SALES_INVOICE, "submit", name):
				permitted.append(name)
				if len(permitted) == RETRY_BATCH:
					return permitted
		if len(names) < RETRY_BATCH:
			break
		start += len(names)
	return permitted


def protected_value(field: str, moment):
	"""Normalize a protected field value so Desk text and database datetime compare equal."""
	if field != FIELD_LAST_TRY:
		return moment or None
	if moment in (None, ""):
		return None
	if not isinstance(moment, datetime | str):
		return object()
	try:
		parsed = get_datetime(moment)
	except ValueError:
		return object()
	except OverflowError:
		return object()
	return parsed if parsed is not None else object()


def protect_e_document_fields(doc, method=None):
	"""``validate`` and ``before_update_after_submit`` hook: users may not set or change the fields."""
	before = doc.get_doc_before_save()
	for field in PROTECTED_FIELDS:
		old = protected_value(field, before.get(field) if before else None)
		if protected_value(field, doc.get(field)) != old:
			frappe.throw(
				_("The electronic document fields are set by the system. You can not change them."),
				frappe.ValidationError,
			)


def stop_cancel_of_sent_document(doc, method=None):
	"""``before_cancel`` hook: a sent or possibly sent e-document blocks the cancel."""
	values = frappe.db.get_value(
		SALES_INVOICE, doc.name, [FIELD_ETTN, FIELD_STATUS], as_dict=True, for_update=True
	)
	ettn = values and values.get(FIELD_ETTN)
	status = values and values.get(FIELD_STATUS)
	if not ettn or status in (STATUS_PENDING, *RESOLVED_STATUSES):
		return
	if status == STATUS_SENDING:
		frappe.throw(
			_(
				"The electronic document of this invoice is being sent or its result is not known yet. "
				"Retry the queue, resolve the electronic document, then cancel the invoice."
			),
			frappe.ValidationError,
		)
	provider = configured_provider()
	provider_status = provider.status(ettn) if provider is not None else None
	if provider_status in RESOLVED_STATUSES:
		doc.db_set(FIELD_STATUS, provider_status)
		return
	frappe.throw(
		_(
			"The electronic document of this invoice was sent. Cancel or reject it at the provider "
			"first, then cancel the invoice."
		),
		frappe.ValidationError,
	)


def drop_unsent_document(doc, method=None):
	"""``on_cancel`` hook: an invoice cancelled before its send leaves the queue."""
	if doc.get(FIELD_ETTN) and doc.get(FIELD_STATUS) == STATUS_PENDING:
		doc.db_set(FIELD_STATUS, STATUS_DROPPED)
