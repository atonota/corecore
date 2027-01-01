# SPDX-License-Identifier: MIT
"""Nilvera e-invoice status on the Sales Invoice record (CC-P423).

A sent invoice is not final at once. `record_status_response` writes Nilvera's later answer to it.
A rejection must carry a reason, and the reason is stored. The event key is derived from the
status and the reason, so the same answer arriving twice updates the record once.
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
# Nilvera's document UUID (ETTN). The sending step fills it; the status read needs it.
UUID_FIELD = "custom_trl_einvoice_uuid"
STATUS_FIELDS = (STATUS_FIELD, REASON_FIELD, EVENT_KEY_FIELD)
STATUSES = ("Pending", "Accepted", "Rejected")
NILVERA_STATUSES = {
    "waiting": "Pending",
    "pending": "Pending",
    "approved": "Accepted",
    "accepted": "Accepted",
    "succeed": "Accepted",
    "rejected": "Rejected",
}
MAX_REASON_LENGTH = 1000


class StatusStore(Protocol):
    def read(self, invoice: str) -> Mapping | None: ...

    def write(self, invoice: str, values: dict) -> None: ...


class StatusClient(Protocol):
    def fetch_status(self, invoice: str) -> Mapping: ...


def _text(raw) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def parse_status_response(response: Mapping) -> tuple[str, str]:
    """Answer the status and the rejection reason of one Nilvera answer."""
    if not isinstance(response, Mapping):
        raise ValueError("The e-invoice status answer must be an object.")
    status = NILVERA_STATUSES.get(_text(response.get("Status") or response.get("status")).lower())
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
        """Store the answer. Answer False when the record already holds the same event."""
        status, reason = parse_status_response(response)
        current = self._store.read(invoice)
        if current is None:
            raise LookupError(f"Sales Invoice {invoice} does not exist.")
        key = event_key(status, reason)
        if current.get(EVENT_KEY_FIELD) == key:
            return False
        self._store.write(invoice, {STATUS_FIELD: status, REASON_FIELD: reason, EVENT_KEY_FIELD: key})
        return True

    def refresh(self, invoice: str, client: StatusClient) -> dict:
        """Read the current answer from Nilvera on the user's request and store it."""
        response = client.fetch_status(invoice)
        changed = self.record(invoice, response)
        status, reason = parse_status_response(response)
        return {"invoice": invoice, "status": status, "rejection_reason": reason, "changed": changed}


class FrappeSalesInvoiceStatusStore:
    """Reads and writes the status fields of a Sales Invoice, also after submission."""

    def read(self, invoice: str) -> Mapping | None:
        import frappe

        return frappe.db.get_value(DOCTYPE, invoice, list(STATUS_FIELDS), as_dict=True, for_update=True)

    def write(self, invoice: str, values: dict) -> None:
        import frappe

        # db_set keeps the version history and needs allow_on_submit on submitted invoices.
        frappe.get_doc(DOCTYPE, invoice).db_set(values)


def record_status_response(invoice: str, response: Mapping, *, store: StatusStore | None = None) -> bool:
    """Write one Nilvera status answer to the invoice. Answer True when the record changed."""
    return EInvoiceStatusService(store or FrappeSalesInvoiceStatusStore()).record(invoice, response)


def status_field_definitions() -> list[dict]:
    common = {"allow_on_submit": 1, "read_only": 1, "no_copy": 1}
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
            "description": "Nilvera document UUID (ETTN) used to read the e-invoice status.",
            **common,
        },
    ]


def install_status_fields() -> None:
    """Add the status fields when ERPNext's Sales Invoice is installed. Repeated runs are safe."""
    import frappe
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    # Same ERPNext check as the tax templates; ERPNext stays an optional app.
    if "erpnext" in set(frappe.get_installed_apps() or ()):
        create_custom_fields({DOCTYPE: status_field_definitions()})
