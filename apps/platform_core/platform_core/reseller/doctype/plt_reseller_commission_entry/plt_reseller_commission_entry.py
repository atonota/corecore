# SPDX-License-Identifier: MIT
"""Immutable reseller commission ledger entry record (CC-P340)."""

import frappe
from frappe.model.document import Document

TRANSLATION_CONTEXT = "platform_core.reseller"


class PLTResellerCommissionEntry(Document):
	"""Frozen earned or reversal commission row. Cannot be modified, renamed or deleted."""

	def validate(self) -> None:
		if (
			not self.is_new()
			or self.get_doc_before_save() is not None
			or bool(frappe.db.exists(self.doctype, self.name))
		):
			frappe.throw(
				frappe._("A recorded commission entry cannot be modified.", context=TRANSLATION_CONTEXT),
				frappe.ValidationError,
			)

	def db_update(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded commission entry cannot be modified.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def db_set(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded commission entry cannot be modified.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def before_rename(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded commission entry cannot be renamed.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def on_trash(self) -> None:
		frappe.throw(
			frappe._("A recorded commission entry cannot be deleted.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)


def on_doctype_update() -> None:
	frappe.db.add_index("PLT Reseller Commission Entry", ["reseller_tenant", "occurred_on"])
	frappe.db.add_index("PLT Reseller Commission Entry", ["invoice_number"])
