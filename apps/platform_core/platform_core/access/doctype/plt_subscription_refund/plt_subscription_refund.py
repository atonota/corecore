# SPDX-License-Identifier: MIT
import frappe
from frappe.model.document import Document

TRANSLATION_CONTEXT = "platform_core.billing"


class PLTSubscriptionRefund(Document):
	"""Immutable record of one subscription payment refund."""

	def validate(self) -> None:
		if (
			not self.is_new()
			or self.get_doc_before_save() is not None
			or bool(frappe.db.exists(self.doctype, self.name))
		):
			frappe.throw(
				frappe._("A recorded refund cannot be modified.", context=TRANSLATION_CONTEXT),
				frappe.ValidationError,
			)

	def db_update(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded refund cannot be modified.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def db_set(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded refund cannot be modified.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def before_rename(self, *unused_args, **unused_kwargs) -> None:
		frappe.throw(
			frappe._("A recorded refund cannot be renamed.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)

	def on_trash(self) -> None:
		frappe.throw(
			frappe._("A recorded refund cannot be deleted.", context=TRANSLATION_CONTEXT),
			frappe.ValidationError,
		)
