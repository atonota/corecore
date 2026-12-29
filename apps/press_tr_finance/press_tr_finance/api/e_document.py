# SPDX-License-Identifier: MIT
"""Manual retry of the e-document queue.

Run it with ``bench --site <site> execute press_tr_finance.api.e_document.retry_e_documents`` or
send ``POST /api/method/press_tr_finance.api.e_document.retry_e_documents``. The contract is
``contracts/press_tr_finance.openapi.yaml``.
"""

import frappe
from frappe import _

from press_tr_finance.e_document.delivery import SALES_INVOICE, queued_invoices, retry_invoice


@frappe.whitelist(methods=["POST"])
def retry_e_documents(invoice=None):
	"""Retry one queued Sales Invoice, or every queued one the caller may read."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Sign in to retry electronic documents."), frappe.PermissionError)
	if not frappe.has_permission(SALES_INVOICE, "submit"):
		frappe.throw(_("You may not retry electronic documents on this site."), frappe.PermissionError)
	names = [invoice] if invoice else queued_invoices()
	return {name: retry_invoice(name) for name in names}
