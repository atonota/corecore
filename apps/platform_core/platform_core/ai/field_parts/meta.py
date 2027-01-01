# SPDX-License-Identifier: MIT
"""DocType meta access: permitted and masked field names and the personal data test."""

from typing import TYPE_CHECKING

import frappe
from frappe import _

from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.privacy import masking

if TYPE_CHECKING:
	from frappe.model.meta import Meta



def get_meta(doctype: str) -> "Meta":
	try:
		return frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		frappe.clear_messages()
		raise ToolDenied(
			"unknown_doctype", _("DocType {0} does not exist.", context=CONTEXT).format(doctype)
		) from None


def _permitted(meta: "Meta", ptype: str, parenttype: str | None) -> set[str]:
	"""Permitted field names. A child table field is also included by its permission level.

	Frappe's `get_permitted_fieldnames` function does not count table fields. A table field is
	permitted when its permission level is open to the user.
	"""
	names = set(meta.get_permitted_fieldnames(parenttype=parenttype, permission_type=ptype))
	if not meta.istable:
		levels = set(meta.get_permlevel_access(permission_type=ptype))
		names |= {field.fieldname for field in meta.get_table_fields() if (field.permlevel or 0) in levels}
	return names


def _masked(meta: "Meta", parenttype: str | None) -> set[str]:
	"""Fields Frappe masks for the session user. The user's mask permission decides it per role."""
	finder = getattr(meta, "get_masked_fields", None)
	return {field.fieldname for field in (finder(parenttype) or ())} if callable(finder) else set()


def is_personal(field) -> bool:
	"""Whether the field holds personal data by the shared masking dictionary (G-90)."""
	return masking.is_personal_field(field.fieldname, field.fieldtype, field.options)
