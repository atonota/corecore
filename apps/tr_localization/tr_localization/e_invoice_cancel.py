# SPDX-License-Identifier: MIT
"""Cancel a sent Nilvera invoice and reverse its ERPNext record (CC-P424).

Nilvera's API cancels an e-Archive invoice (`PUT /earchive/Invoices/{UUID}/Cancel`). Its e-Invoice
API has no cancel call. Nilvera answers 422 when its business rules refuse a cancel, for example
after the cancel period. The provider raises `CancelRefusedError` with Nilvera's reason then.
This module sets no deadline itself: Nilvera's answer decides.

The ERPNext record is never deleted. It is cancelled, so ERPNext posts the reverse ledger entries.
The reversal is undone when Nilvera refuses, so both sides always show the same state.
A refused invoice keeps its records, and the answer tells the user to issue a return invoice.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

from tr_localization.e_invoice_status import DOCTYPE, STATUS_FIELD, UUID_FIELD, FrappeSalesInvoiceStatusStore

CANCELLED = "Cancelled"
RETURN_GUIDANCE = (
    "The invoice and its ledger entries were not changed. "
    "Create a return invoice (Credit Note) against this invoice to reverse it."
)
NOT_SUBMITTED = "Only a submitted Sales Invoice can be cancelled."
NOT_SENT = "The invoice has no Nilvera UUID, so Nilvera holds no document to cancel."
NOT_OFFERED = "Nilvera cannot cancel this invoice."
REFUSED = "Nilvera refused to cancel the invoice."
SAVEPOINT = "tr_localization_e_invoice_cancel"


class CancelRefusedError(RuntimeError):
    """The provider refused the cancel by its business rules. `reason` is the provider's text."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class CancelStore(Protocol):
    def read(self, invoice: str) -> Mapping | None: ...

    def reversal(self, invoice: str) -> AbstractContextManager: ...

    def write(self, invoice: str, values: dict) -> None: ...


class EInvoiceCancelService:
    """Cancels one invoice at the e-invoice provider and in ERPNext, or in neither."""

    def __init__(self, provider, store: CancelStore):
        self._provider = provider
        self._store = store

    def cancel(self, invoice: str, *, reason: str) -> dict:
        record = self._store.read(invoice)
        if record is None:
            raise LookupError(f"Sales Invoice {invoice} does not exist.")
        if record.get("docstatus") != 1:
            return _refused(invoice, NOT_SUBMITTED)
        if not record.get(UUID_FIELD):
            return _refused(invoice, NOT_SENT)
        if not self._provider.supports("cancel"):
            return _refused(invoice, NOT_OFFERED)
        try:
            with self._store.reversal(invoice):
                self._provider.cancel_invoice(record[UUID_FIELD], reason=reason)
                self._store.write(invoice, {STATUS_FIELD: CANCELLED})
        except CancelRefusedError as refusal:
            return _refused(invoice, REFUSED, refusal.reason)
        return {
            "invoice": invoice,
            "cancelled": True,
            "status": CANCELLED,
            "message": "",
            "guidance": "",
            "provider_reason": "",
        }


def _refused(invoice: str, message: str, provider_reason: str = "") -> dict:
    return {
        "invoice": invoice,
        "cancelled": False,
        "status": None,
        "message": message,
        "guidance": RETURN_GUIDANCE,
        "provider_reason": provider_reason,
    }


class FrappeSalesInvoiceCancelStore(FrappeSalesInvoiceStatusStore):
    """Reads the invoice and cancels it with ERPNext's own reverse ledger entries."""

    def read(self, invoice: str) -> Mapping | None:
        import frappe

        return frappe.db.get_value(DOCTYPE, invoice, ["docstatus", UUID_FIELD], as_dict=True, for_update=True)

    @contextmanager
    def reversal(self, invoice: str):
        import frappe

        frappe.db.savepoint(SAVEPOINT)
        try:
            # ERPNext's cancel keeps the invoice and posts reverse GL and stock entries.
            frappe.get_doc(DOCTYPE, invoice).cancel()
            yield
        except BaseException:
            frappe.db.rollback(save_point=SAVEPOINT)
            raise
