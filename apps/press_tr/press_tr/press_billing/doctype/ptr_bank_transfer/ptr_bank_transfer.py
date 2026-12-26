# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe.model.document import Document


class PTRBankTransfer(Document):
	pass


def on_doctype_update() -> None:
	# contracts/idempotency.md section 9: bank_account and bank_reference are unique together.
	frappe.db.add_unique(
		"PTR Bank Transfer",
		["bank_account", "bank_reference"],
		constraint_name="unique_bank_account_reference",
	)
