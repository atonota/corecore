# SPDX-License-Identifier: MIT
"""Manual, permission-checked cancel of a sent e-invoice (CC-P424). The request owns the transaction."""

import frappe
from frappe import _

from tr_localization.e_invoice_cancel import DOCTYPE, EInvoiceCancelService, FrappeSalesInvoiceCancelStore


def e_invoice_provider():
    from platform_core.sdk.locale_providers import ProviderNotFoundError, provider_for

    try:
        return provider_for("e_invoice")
    except ProviderNotFoundError:
        frappe.throw(_("No e-invoice service is set up on this site. Ask your administrator."))


@frappe.whitelist(methods=["POST"])
def cancel_invoice(invoice: str, reason: str) -> dict:
    """Cancel the invoice at Nilvera and reverse it in ERPNext, or say why it is not cancelled."""
    if frappe.session.user == "Guest":
        frappe.throw(_("Sign in to cancel an e-invoice."), frappe.PermissionError)
    if not isinstance(invoice, str) or not frappe.db.exists(DOCTYPE, invoice):
        frappe.throw(_("The Sales Invoice does not exist."), frappe.DoesNotExistError)
    # Record permission also applies the user's company restrictions on this invoice.
    if not frappe.has_permission(DOCTYPE, ptype="cancel", doc=invoice):
        frappe.throw(_("Sales Invoice cancel permission is required."), frappe.PermissionError)
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 500:
        frappe.throw(_("Write a cancel reason of 1 to 500 characters."))
    service = EInvoiceCancelService(e_invoice_provider(), FrappeSalesInvoiceCancelStore())
    cancel_answer = service.cancel(invoice, reason=reason)
    texts = {key: _(cancel_answer[key]) if cancel_answer[key] else "" for key in ("message", "guidance")}
    return {**cancel_answer, **texts}
