"""Send the `ptr_invoice` e-mail when an invoice is issued (G-17).

Press v0.154.1 sends no invoice e-mail of its own. Press opens a Draft invoice at the start of each period
and fills it during the period, so a Draft is not ready. The invoice is issued when its status first becomes
Unpaid or Paid. An Empty invoice has no amount and sends nothing.
"""

import frappe

from press_tr.outbound_email import messages

ISSUED = ("Unpaid", "Paid")


def _amount(doc):
	# G-10: an issued invoice keeps its Turkish lira total. Show it when the invoice has one.
	if doc.get("vat_base"):
		# An invoice of a team in Türkiye. The customer pays the amount with VAT.
		# A foreign currency invoice is not issued without its lira amounts.
		fields = ("vat_base", "vat_amount") if doc.currency == "TRY" else ("vat_base_try", "vat_amount_try")
		return frappe.utils.fmt_money(
			sum(frappe.utils.flt(doc.get(field)) for field in fields), currency="TRY"
		)
	if doc.get("try_total"):
		return frappe.utils.fmt_money(doc.get("try_total"), currency="TRY")
	return doc.get_formatted("total")


def send_invoice_email(doc, method=None):
	"""`on_update` event of Invoice. An e-mail problem is logged and never stops the invoice."""
	before = doc.get_doc_before_save()
	if doc.get("status") not in ISSUED or (before and before.get("status") in ISSUED):
		return
	recipient = doc.get("billing_email") or doc.get("customer_email")
	if not recipient:
		return
	try:
		prepared = messages.prepare(
			"ptr_invoice",
			{
				"invoice_name": doc.get("name"),
				"amount": _amount(doc),
				"billing_link": frappe.utils.get_url("/dashboard/billing"),
			},
			translate=frappe._,
		)
		frappe.sendmail(
			recipients=[recipient],
			subject=prepared["subject"],
			template=prepared["template"],
			args=prepared["args"],
			reference_doctype="Invoice",
			reference_name=doc.get("name"),
		)
	except Exception:
		frappe.log_error(
			title=frappe._("Invoice e-mail was not sent", context="press_tr"),
			message=str(doc.get("name") or ""),
		)
