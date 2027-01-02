# SPDX-License-Identifier: MIT
"""Nilvera as the Turkish `e_invoice` provider: send a Sales Invoice to the test environment (CC-P422).

Each company uses its own Nilvera account. Its API key is a Password field on Company, so Frappe
keeps it encrypted outside the record. The key is sent only in the `Authorization` header.

Only Nilvera's test environment is reachable from this code. Sending to the live one is out of scope.
The invoice UUID is derived from the company and the invoice, so a repeat reaches the same document.
A lost answer leaves the invoice "Unknown". Nothing sends it again by itself: Nilvera decides first.
"""

from __future__ import annotations

import json
import uuid

from platform_core.sdk.locale_providers import EInvoiceProvider

from tr_localization.e_invoice_status import (
    DOCTYPE,
    STATUS_FIELD,
    STATUS_FIELDS,
    TYPE_FIELD,
    UNKNOWN,
    UUID_FIELD,
)

BASE_URL = "https://apitest.nilvera.com/einvoice"
KEY_FIELD = "custom_trl_nilvera_api_key"
TIMEOUT_SECONDS = 30
UUID_NAMESPACE = uuid.UUID("5b0f4d1e-6f0e-4c39-9c0a-2c2d1a6b7e42")
UNKNOWN_GUIDANCE = "Nilvera gave no answer. Ask Nilvera for the invoice status before sending it again."


class AccountMismatchError(PermissionError):
    """A company asked to send with another company's Nilvera account."""


class AccountMissingError(LookupError):
    """The company has no Nilvera API key."""


class NilveraUnreachableError(RuntimeError):
    """Nilvera gave no usable answer. The invoice may or may not exist there."""


class NilveraRefusedError(ValueError):
    """Nilvera refused the invoice. `detail` is Nilvera's answer."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"Nilvera refused the invoice ({status}): {detail}")
        self.detail = detail


def http_request(method: str, url: str, *, headers: dict, body: bytes, timeout: int) -> tuple[int, bytes]:
    import requests

    # requests.RequestException is an OSError, so a timeout reaches the caller as one.
    response = requests.request(method, url, headers=headers, data=body, timeout=timeout, allow_redirects=False)
    return response.status_code, response.content


def company_api_key(company: str) -> str:
    from frappe.utils.password import get_decrypted_password

    key = get_decrypted_password("Company", company, KEY_FIELD, raise_exception=False)
    if not key:
        raise AccountMissingError(f"Company {company} has no Nilvera API key.")
    return key


class NilveraEInvoiceProvider(EInvoiceProvider):
    """Sends `document["model"]` (Nilvera's SendModelCommand) with the account of `document["company"]`."""

    def find_invoice(self, invoice_key: str) -> dict | None:
        # The account is known only with the document. Nilvera answers 409 to a repeated UUID.
        return None

    def issue_invoice(self, *, invoice_key: str, document: dict) -> dict:
        company = document.get("company")
        if not company:
            raise ValueError("The e-invoice document must name its company.")
        if document.get("account_company", company) != company:
            raise AccountMismatchError("A company can send only with its own Nilvera account.")
        model = json.loads(json.dumps(document["model"]))
        document_id = str(uuid.uuid5(UUID_NAMESPACE, f"{company}\n{invoice_key}"))
        model["EInvoice"]["InvoiceInfo"]["UUID"] = document_id
        headers = {"Authorization": f"Bearer {company_api_key(company)}", "Content-Type": "application/json"}
        try:
            status, body = http_request(
                "POST", f"{BASE_URL}/Send/Model", headers=headers, body=json.dumps(model).encode(),
                timeout=TIMEOUT_SECONDS,
            )
        except OSError as error:
            raise NilveraUnreachableError("Nilvera did not answer.") from error
        if status == 409:
            return {"tracking_id": document_id, "invoice_number": None, "status": "Pending"}
        if status >= 500:
            raise NilveraUnreachableError(f"Nilvera answered {status}.")
        if status != 200:
            raise NilveraRefusedError(status, body.decode(errors="replace")[:1000])
        answer = json.loads(body)
        return {"tracking_id": answer["UUID"], "invoice_number": answer.get("InvoiceNumber"), "status": "Pending"}


class FrappeSalesInvoiceSendStore:
    def read(self, invoice: str) -> dict | None:
        import frappe

        fields = ["company", "docstatus", *STATUS_FIELDS]
        return frappe.db.get_value(DOCTYPE, invoice, fields, as_dict=True, for_update=True)

    def allowed(self, invoice: str) -> bool:
        import frappe

        # Record permission also applies the user's company restrictions on this invoice.
        return bool(frappe.has_permission(DOCTYPE, ptype="submit", doc=invoice))

    def write(self, invoice: str, values: dict) -> None:
        import frappe

        frappe.get_doc(DOCTYPE, invoice).db_set(values)


def send_sales_invoice(invoice: str, model: dict, *, account_company: str | None = None, store=None, provider=None) -> dict:
    """Send the invoice once with its company's account. Answer `status`, `tracking_id` and `sent`."""
    store = store or FrappeSalesInvoiceSendStore()
    record = store.read(invoice)
    if record is None:
        raise LookupError(f"Sales Invoice {invoice} does not exist.")
    company = record["company"]
    if account_company is not None and account_company != company:
        raise AccountMismatchError("A company can send only with its own Nilvera account.")
    if not store.allowed(invoice):
        raise PermissionError("Sales Invoice submit permission is required.")
    if record.get(UUID_FIELD) or record.get(STATUS_FIELD) == UNKNOWN:
        status = record.get(STATUS_FIELD)
        guidance = UNKNOWN_GUIDANCE if status == UNKNOWN else ""
        return {"status": status, "tracking_id": record.get(UUID_FIELD), "sent": False, "guidance": guidance}
    if record.get("docstatus") != 1:
        raise ValueError("Only a submitted Sales Invoice can be sent.")
    if provider is None:
        from platform_core.sdk.locale_providers import provider_for

        provider = provider_for("e_invoice")
    try:
        answer = provider.send_invoice(invoice_key=invoice, document={"company": company, "model": model})
    except NilveraUnreachableError:
        store.write(invoice, {STATUS_FIELD: UNKNOWN})
        return {"status": UNKNOWN, "tracking_id": None, "sent": False, "guidance": UNKNOWN_GUIDANCE}
    store.write(invoice, {UUID_FIELD: answer["tracking_id"], TYPE_FIELD: "E-Invoice", STATUS_FIELD: "Pending"})
    return {"status": "Pending", "tracking_id": answer["tracking_id"], "sent": True, "guidance": ""}


def account_field_definition() -> dict:
    return {
        "fieldname": KEY_FIELD,
        "label": "Nilvera API Key",
        "fieldtype": "Password",
        "insert_after": "tax_id",
        "no_copy": 1,
        "description": "API key of this company's own Nilvera test account. Stored encrypted.",
    }
