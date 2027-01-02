# SPDX-License-Identifier: MIT
"""Cancel a sent Nilvera invoice and reverse its ERPNext record (CC-P424).

Nilvera's API cancels an e-Archive invoice (`PUT /earchive/Invoices/{UUID}/Cancel`). Its e-Invoice
API has no cancel call, so only a record marked as e-Archive is sent. Nilvera answers 422 when its
business rules refuse a cancel, for example after the cancel period. The provider raises
`CancelRefusedError` with Nilvera's reason then. This module sets no deadline itself.

The ERPNext record is never deleted. It is cancelled, so ERPNext posts the reverse ledger entries.

The two systems share no transaction. "Cancel Pending" is therefore committed on the invoice before
Nilvera is called. After a refusal, a timeout or an unexpected answer, Nilvera's status query decides:

- The document is cancelled: the ERPNext cancel is completed.
- The refusal is confirmed: the reversal is undone and the user is told to issue a return invoice.
- Nothing is certain: the reversal is undone and the mark stays. A later request asks Nilvera first.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

from tr_localization.e_invoice_status import (
    CANCEL_PENDING,
    CANCELLED,
    DOCTYPE,
    E_ARCHIVE,
    STATUS_FIELD,
    TYPE_FIELD,
    UUID_FIELD,
    FrappeSalesInvoiceStatusStore,
    status_code,
)

RETURN_GUIDANCE = (
    "The invoice and its ledger entries were not changed. "
    "Create a return invoice (Credit Note) against this invoice to reverse it."
)
NOT_SUBMITTED = "Only a submitted Sales Invoice can be cancelled."
NOT_SENT = "The invoice has no Nilvera UUID, so Nilvera holds no document to cancel."
UNKNOWN_TYPE = "The e-document type of this invoice is unknown. The cancel was not sent to Nilvera."
NOT_OFFERED = "Nilvera cannot cancel this invoice."
REFUSED = "Nilvera refused to cancel the invoice. The cancel period may have ended."
UNCONFIRMED = "Nilvera has not confirmed the cancel yet. Send the cancel request again later."


class CancelRefusedError(RuntimeError):
    """The provider refused the cancel by its business rules. `reason` is the provider's text."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _NotCancelledError(RuntimeError):
    """The document is not known to be cancelled. `status` is set when the refusal is certain."""

    def __init__(self, status: str | None):
        super().__init__("The provider did not cancel the invoice.")
        self.status = status


class CancelStore(Protocol):
    def read(self, invoice: str) -> Mapping | None: ...

    def write_now(self, invoice: str, values: dict) -> None: ...

    def reversal(self, invoice: str, *, docstatus: int) -> AbstractContextManager: ...

    def write(self, invoice: str, values: dict) -> None: ...

    def add_reason(self, invoice: str, reason: str) -> None: ...

    def log_failure(self, invoice: str) -> None: ...


class EInvoiceCancelService:
    """Cancels one invoice at the e-invoice provider and in ERPNext."""

    def __init__(self, provider, store: CancelStore):
        self._provider = provider
        self._store = store

    def cancel(self, invoice: str, *, reason: str) -> dict:
        record = self._store.read(invoice)
        if record is None:
            raise LookupError(f"Sales Invoice {invoice} does not exist.")
        uuid, previous = record.get(UUID_FIELD), record.get(STATUS_FIELD)
        if _is_done(record):
            return _answer(invoice, CANCELLED)
        if record.get("docstatus") not in (1, 2):
            return _answer(invoice, message=NOT_SUBMITTED)
        if not uuid:
            return _answer(invoice, message=NOT_SENT, guidance=RETURN_GUIDANCE)

        # An earlier request, or Nilvera's own message, may have cancelled the document already.
        unfinished = previous in (CANCEL_PENDING, CANCELLED)
        known = self._provider_status(invoice, uuid) if unfinished else None
        if unfinished and known is None:
            return _answer(invoice, CANCEL_PENDING, UNCONFIRMED)
        confirmed = known == CANCELLED
        guidance = RETURN_GUIDANCE if record["docstatus"] == 1 else ""
        if not confirmed:
            if not record.get(TYPE_FIELD):
                return _answer(invoice, message=UNKNOWN_TYPE)
            if record[TYPE_FIELD] != E_ARCHIVE or not self._provider.supports("cancel"):
                return _answer(invoice, message=NOT_OFFERED, guidance=guidance)
            self._store.write_now(invoice, {STATUS_FIELD: CANCEL_PENDING})
            # The commit released the row lock, so another request may have run in between.
            record = self._store.read(invoice)
            if _is_done(record):
                return _answer(invoice, CANCELLED)
            if record.get(STATUS_FIELD) != CANCEL_PENDING:
                return _answer(invoice, CANCEL_PENDING, UNCONFIRMED)

        sent = confirmed
        try:
            with self._store.reversal(invoice, docstatus=record["docstatus"]):
                if not confirmed:
                    sent = True
                    self._cancel_at_provider(invoice, uuid, reason)
                self._store.write(invoice, {STATUS_FIELD: CANCELLED})
                self._store.add_reason(invoice, reason)
        except _NotCancelledError as outcome:
            if outcome.status is None:
                return _answer(invoice, CANCEL_PENDING, UNCONFIRMED)
            self._clear_mark(invoice, outcome.status)
            return _answer(invoice, message=REFUSED, guidance=guidance)
        except Exception:
            # ERPNext stopped the cancel before Nilvera was called, so nothing is pending.
            if not sent and not unfinished:
                self._clear_mark(invoice, previous)
            raise
        return _answer(invoice, CANCELLED)

    def _clear_mark(self, invoice: str, status: str | None) -> None:
        # Nilvera's own cancel message may have replaced the mark meanwhile.
        if self._store.read(invoice).get(STATUS_FIELD) == CANCEL_PENDING:
            self._store.write_now(invoice, {STATUS_FIELD: status})

    def _cancel_at_provider(self, invoice: str, uuid: str, reason: str) -> None:
        """Return only when the provider shows the document as cancelled."""
        refused = False
        try:
            if status_code(self._provider.cancel_invoice(uuid, reason=reason)) == CANCELLED:
                return
        except Exception as error:
            refused = isinstance(error, CancelRefusedError)
            self._store.log_failure(invoice)
        status = self._provider_status(invoice, uuid)
        if status != CANCELLED:
            raise _NotCancelledError(status if refused else None)

    def _provider_status(self, invoice: str, uuid: str) -> str | None:
        try:
            return status_code(self._provider.invoice_status(uuid))
        except Exception:
            self._store.log_failure(invoice)
            return None


def _is_done(record: Mapping) -> bool:
    """A cancelled invoice has nothing left to do, unless Nilvera still holds its document."""
    return record.get("docstatus") == 2 and (
        not record.get(UUID_FIELD) or record.get(STATUS_FIELD) == CANCELLED
    )


def _answer(invoice: str, status: str | None = None, message: str = "", guidance: str = "") -> dict:
    return {
        "invoice": invoice,
        "cancelled": status == CANCELLED,
        "status": status,
        "message": message,
        "guidance": guidance,
    }


class FrappeSalesInvoiceCancelStore(FrappeSalesInvoiceStatusStore):
    """Reads the invoice and cancels it with ERPNext's own reverse ledger entries."""

    def read(self, invoice: str) -> Mapping | None:
        import frappe

        fields = ["docstatus", STATUS_FIELD, TYPE_FIELD, UUID_FIELD]
        return frappe.db.get_value(DOCTYPE, invoice, fields, as_dict=True, for_update=True)

    def write_now(self, invoice: str, values: dict) -> None:
        """Write and commit, so the value survives a failure in the rest of the request."""
        import frappe

        self.write(invoice, values)
        frappe.db.commit()  # nosemgrep: frappe-request-commit

    @contextmanager
    def reversal(self, invoice: str, *, docstatus: int):
        """Cancel the ERPNext record. Undo everything since the last commit when the block fails."""
        import frappe

        try:
            if docstatus == 1:
                # ERPNext's cancel keeps the invoice and posts reverse GL and stock entries.
                frappe.get_doc(DOCTYPE, invoice).cancel()
            yield
        except BaseException:
            # A full rollback also drops the queued after_commit callbacks; a savepoint keeps them.
            frappe.db.rollback()
            # Frappe keeps its webhook list apart from the callbacks. Left alone, a later webhook of
            # this request would announce the undone cancel or never leave.
            frappe.local._webhook_queue = []
            raise

    def add_reason(self, invoice: str, reason: str) -> None:
        import frappe
        from frappe import _
        from frappe.utils import escape_html

        text = _("The e-invoice was cancelled at Nilvera. Reason: {0}").format(escape_html(reason))
        frappe.get_doc(DOCTYPE, invoice).add_comment("Info", text)

    def log_failure(self, invoice: str) -> None:
        """Keep the provider's error for the operator. The user gets a fixed message."""
        import frappe
        from frappe import _

        # The deferred insert survives the rollback of this transaction.
        frappe.log_error(
            title=_("The e-invoice cancel failed at Nilvera"),
            message=frappe.get_traceback(),
            reference_doctype=DOCTYPE,
            reference_name=invoice,
            defer_insert=True,
        )
