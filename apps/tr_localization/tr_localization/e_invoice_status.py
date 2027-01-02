# SPDX-License-Identifier: MIT
"""Nilvera e-invoice status on the Sales Invoice record (CC-P423).

A sent invoice is not final at once. `record_status_response` writes Nilvera's later answer to it.
A rejection must carry a reason, and the reason is stored. The event key is derived from the
status and the reason, so the same answer arriving twice updates the record once.
A cancel is final: a late answer does not replace it, nor the mark of a cancel in progress (CC-P424).

Only the system writes these fields, always with `db_set`. The sender of an invoice writes the UUID
and the document type together. `protect_system_fields` refuses a change made through a form or API,
because the UUID decides which Nilvera document a cancel request reaches.
The codes in `NILVERA_STATUSES` wait for the provider's confirmation. Unknown codes are refused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Protocol

DOCTYPE = "Sales Invoice"
STATUS_FIELD = "custom_trl_einvoice_status"
REASON_FIELD = "custom_trl_einvoice_rejection_reason"
EVENT_KEY_FIELD = "custom_trl_einvoice_last_event_key"
UUID_FIELD = "custom_trl_einvoice_uuid"
TYPE_FIELD = "custom_trl_einvoice_type"
STATUS_FIELDS = (STATUS_FIELD, REASON_FIELD, EVENT_KEY_FIELD, UUID_FIELD, TYPE_FIELD)
CANCELLED = "Cancelled"
CANCEL_PENDING = "Cancel Pending"
# Nilvera gave no answer to the send (CC-P422). Its later status answer replaces this one.
UNKNOWN = "Unknown"
STATUSES = ("Pending", "Accepted", "Rejected", CANCEL_PENDING, CANCELLED, UNKNOWN)
E_ARCHIVE = "E-Archive"
DOCUMENT_TYPES = ("E-Invoice", E_ARCHIVE)
NILVERA_STATUSES = {
    "waiting": "Pending",
    "pending": "Pending",
    "approved": "Accepted",
    "accepted": "Accepted",
    "succeed": "Accepted",
    "rejected": "Rejected",
    "canceled": CANCELLED,
    "cancelled": CANCELLED,
}
MAX_REASON_LENGTH = 1000


class StatusStore(Protocol):
    def read(self, invoice: str) -> Mapping | None: ...

    def write(self, invoice: str, values: dict) -> None: ...


def _text(raw) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def status_code(response) -> str | None:
    """The stored status of one Nilvera answer, or None when the answer names no known status."""
    if not isinstance(response, Mapping):
        return None
    return NILVERA_STATUSES.get(_text(response.get("Status") or response.get("status")).lower())


def parse_status_response(response: Mapping) -> tuple[str, str]:
    """Answer the status and the rejection reason of one Nilvera answer."""
    if not isinstance(response, Mapping):
        raise ValueError("The e-invoice status answer must be an object.")
    status = status_code(response)
    if status is None:
        raise ValueError("The e-invoice status code is unknown.")
    reason = _text(response.get("Reason") or response.get("reason"))[:MAX_REASON_LENGTH]
    if status == "Rejected" and not reason:
        raise ValueError("A rejected e-invoice answer must carry a reason.")
    return status, reason if status == "Rejected" else ""


def event_key(status: str, reason: str) -> str:
    return hashlib.sha256(f"{status}\n{reason}".encode()).hexdigest()[:40]


class EInvoiceStatusService:
    """Writes Nilvera answers to Sales Invoice records through an injected store."""

    def __init__(self, store: StatusStore):
        self._store = store

    def record(self, invoice: str, response: Mapping) -> bool:
        """Store the answer. Answer False when the same event or a cancel is already on the record."""
        status, reason = parse_status_response(response)
        current = self._store.read(invoice)
        if current is None:
            raise LookupError(f"Sales Invoice {invoice} does not exist.")
        held = current.get(STATUS_FIELD)
        if held == CANCELLED or (held == CANCEL_PENDING and status != CANCELLED):
            return False
        key = event_key(status, reason)
        if current.get(EVENT_KEY_FIELD) == key:
            return False
        self._store.write(invoice, {STATUS_FIELD: status, REASON_FIELD: reason, EVENT_KEY_FIELD: key})
        return True


class FrappeSalesInvoiceStatusStore:
    """Reads and writes the status fields of a Sales Invoice, also after submission."""

    def read(self, invoice: str) -> Mapping | None:
        import frappe

        return frappe.db.get_value(DOCTYPE, invoice, list(STATUS_FIELDS), as_dict=True, for_update=True)

    def write(self, invoice: str, values: dict) -> None:
        import frappe

        # db_set skips the form checks, so it also writes to submitted and cancelled invoices.
        frappe.get_doc(DOCTYPE, invoice).db_set(values)


def record_status_response(invoice: str, response: Mapping, *, store: StatusStore | None = None) -> bool:
    """Write one Nilvera status answer to the invoice. Answer True when the record changed."""
    return EInvoiceStatusService(store or FrappeSalesInvoiceStatusStore()).record(invoice, response)


def protect_system_fields(doc, method=None) -> None:
    """Keep the status fields out of reach of forms and the API (save and cancel of Sales Invoice)."""
    import frappe
    from frappe import _

    if doc.is_new():
        # An amended or copied invoice brings the values of its source. It was not sent itself.
        for field in STATUS_FIELDS:
            doc.set(field, None)
        return
    stored = doc.get_doc_before_save()
    if any((doc.get(field) or "") != (stored.get(field) or "") for field in STATUS_FIELDS):
        frappe.throw(_("The system writes the e-invoice fields. They cannot be changed by hand."))


def status_field_definitions() -> list[dict]:
    # Frappe refuses a change after submission only while allow_on_submit is 0. The explicit 0 also
    # corrects the field on installed sites at the next migration.
    common = {"allow_on_submit": 0, "read_only": 1, "no_copy": 1}
    return [
        {
            "fieldname": STATUS_FIELD,
            "label": "E-Invoice Status",
            "fieldtype": "Select",
            "options": "\n" + "\n".join(STATUSES),
            "insert_after": "status",
            "description": "Latest e-invoice status answered by Nilvera.",
            **common,
        },
        {
            "fieldname": REASON_FIELD,
            "label": "E-Invoice Rejection Reason",
            "fieldtype": "Small Text",
            "insert_after": STATUS_FIELD,
            "description": "Reason given by the buyer when the e-invoice is rejected.",
            **common,
        },
        {
            "fieldname": EVENT_KEY_FIELD,
            "label": "E-Invoice Last Event Key",
            "fieldtype": "Data",
            "insert_after": REASON_FIELD,
            "hidden": 1,
            "description": "Key of the last stored status answer. A repeated answer is ignored.",
            **common,
        },
        {
            "fieldname": UUID_FIELD,
            "label": "E-Invoice UUID",
            "fieldtype": "Data",
            "insert_after": EVENT_KEY_FIELD,
            "unique": 1,
            "description": "UUID of the document at Nilvera. A cancel request names this document.",
            **common,
        },
        {
            "fieldname": TYPE_FIELD,
            "label": "E-Document Type",
            "fieldtype": "Select",
            "options": "\n" + "\n".join(DOCUMENT_TYPES),
            "insert_after": UUID_FIELD,
            "description": "Type of the document at Nilvera. Nilvera cancels only e-Archive invoices.",
            **common,
        },
    ]


def install_status_fields() -> None:
    """Add the status fields when ERPNext's Sales Invoice is installed. Repeated runs are safe."""
    import frappe
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    from tr_localization.nilvera import account_field_definition

    # Same ERPNext check as the tax templates; ERPNext stays an optional app.
    if "erpnext" in set(frappe.get_installed_apps() or ()):
        create_custom_fields({DOCTYPE: status_field_definitions(), "Company": [account_field_definition()]})
