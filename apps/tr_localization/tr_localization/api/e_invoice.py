# SPDX-License-Identifier: MIT
"""Nilvera e-invoice status read on the user's request (CC-P423). No job is scheduled."""

from __future__ import annotations

from urllib.parse import quote

import frappe
from frappe import _

from tr_localization.e_invoice_status import DOCTYPE, UUID_FIELD, EInvoiceStatusService, FrappeSalesInvoiceStatusStore

READ_ROLES = ("Accounts User", "Accounts Manager", "System Manager")
MAX_ANSWER_BYTES = 64 * 1024


class NilveraStatusClient:
    """Reads one invoice status from the Nilvera API set in the site config."""

    def fetch_status(self, invoice: str) -> dict:
        import requests

        base_url = (frappe.conf.get("nilvera_api_url") or "").rstrip("/")
        api_key = frappe.conf.get("nilvera_api_key")
        if not base_url.startswith("https://") or not api_key:
            frappe.throw(_("Nilvera is not configured for this site."))
        uuid = frappe.db.get_value(DOCTYPE, invoice, UUID_FIELD)
        if not uuid:
            frappe.throw(_("The invoice has not been sent to Nilvera."))
        try:
            response = requests.get(
                f"{base_url}/einvoice/Sale/{quote(uuid, safe='')}/Status",
                headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                timeout=(3, 10),
                allow_redirects=False,
            )
            if response.status_code != 200 or len(response.content) > MAX_ANSWER_BYTES:
                raise ValueError(response.status_code)
            return response.json()
        except (requests.RequestException, ValueError) as error:
            raise frappe.ValidationError(_("Nilvera did not answer the status request.")) from error


@frappe.whitelist(methods=["POST"])
def refresh_status(invoice: str) -> dict:
    """Read the invoice status from Nilvera now and store it on the Sales Invoice."""
    if not isinstance(invoice, str) or not invoice.strip():
        frappe.throw(_("An invoice is required."))
    # Guest holds none of the roles, so only_for refuses it too.
    frappe.only_for(READ_ROLES)
    # Record-level check: company user permissions decide whether this invoice is visible.
    if not frappe.has_permission(DOCTYPE, ptype="read", doc=invoice):
        frappe.throw(_("You cannot read the e-invoice status of this invoice."), frappe.PermissionError)
    service = EInvoiceStatusService(FrappeSalesInvoiceStatusStore())
    try:
        return service.refresh(invoice, NilveraStatusClient())
    except LookupError as error:
        raise frappe.DoesNotExistError(_("The invoice does not exist.")) from error
    except ValueError as error:
        raise frappe.ValidationError(_("Nilvera did not answer the status request.")) from error
