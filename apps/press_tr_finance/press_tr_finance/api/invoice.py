# SPDX-License-Identifier: MIT
"""HTTP entry for Press's ``create-fc-invoice`` call.

``hooks.override_whitelisted_methods`` maps the Press method name to this function. The
contract is ``contracts/press_tr_finance-events.md``.
"""

import frappe
from frappe import _

from press_tr_finance.receiver import (
	LINK_DOCTYPE,
	PressInvoiceReceiver,
	ReceiverSettings,
	parse_json_object,
)


@frappe.whitelist(methods=["POST"])
def create_fc_invoice(team=None, address=None, invoice=None):
	"""Turn one paid Press invoice into one ERPNext document and return its name."""
	if not frappe.has_permission(LINK_DOCTYPE, "create"):
		frappe.throw(_("You may not receive Press invoices on this site."), frappe.PermissionError)
	receiver = PressInvoiceReceiver(ReceiverSettings.load())
	return receiver.receive(
		team=parse_json_object(team, "team"),
		address=parse_json_object(address, "address", allow_empty=True),
		invoice=parse_json_object(invoice, "invoice"),
	)
