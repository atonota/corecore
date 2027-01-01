# SPDX-License-Identifier: MIT
"""Field read and write permissions, personal data masking and response cleaning."""

from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.ai.field_parts.meta import (
	_masked,
	_permitted,
	is_personal,
)
from platform_core.ai.field_parts.type_policy import (
	STANDARD_FIELDS,
	field_policy_service,
)
from platform_core.privacy import masking

if TYPE_CHECKING:
	from frappe.model.meta import Meta


def readable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can read unmasked that are not secret and allow outbound AI transfer."""
	service = field_policy_service()
	doctype = getattr(meta, "name", "") or ""
	permitted = _permitted(meta, "read", parenttype) - _masked(meta, parenttype)
	names = {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted
		and not policy.is_secret_field(field)
		and service.allows_outbound(doctype, field)
	}
	return names | set(STANDARD_FIELDS)


def writable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can write that are not secret and allow AI write proposals."""
	service = field_policy_service()
	doctype = getattr(meta, "name", "") or ""
	permitted = _permitted(meta, "write", parenttype)
	return {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted
		and not policy.is_secret_field(field)
		and service.allows_write(doctype, field)
	}


def allows_report_column(source: "Meta", fieldname: str, fieldtype: str) -> bool:
	"""Whether a report column may leave to the model under the field AI policy."""
	service = field_policy_service()
	source_field = source.get_field(fieldname)
	if source_field is not None:
		return service.allows_outbound(getattr(source, "name", "") or "", source_field)
	if not isinstance(fieldname, str) or not fieldname.strip():
		return False
	granted, capabilities = service.approvals.grant(getattr(source, "name", "") or "", fieldname)
	if not granted or (capabilities is not None and "read" not in capabilities):
		return False
	cleaned_type = fieldtype.strip()
	if cleaned_type:
		return service.classifier.classify(cleaned_type).approved
	return True


def check_readable(meta: "Meta", fieldname: str) -> None:
	"""Refuse the call if the field cannot be read. Filter and sort fields pass through here too."""
	if fieldname in STANDARD_FIELDS:
		return
	field = meta.get_field(fieldname)
	if field is None or not fieldname.isidentifier():
		raise ToolDenied("invalid_arguments", _("Unknown field: {0}", context=CONTEXT).format(fieldname))
	if policy.is_secret_field(field):
		raise ToolDenied("secret_field", _("Field {0} is secret.", context=CONTEXT).format(fieldname))
	if fieldname not in readable(meta):
		raise ToolDenied(
			"field_not_permitted", _("You may not read field {0}.", context=CONTEXT).format(fieldname)
		)


def check_filterable(meta: "Meta", fieldname: str) -> None:
	"""Refuse a filter or sort on a field that cannot be read or that is masked.

	A filter on a masked field would still tell the client its raw value, one guess at a time.
	"""
	check_readable(meta, fieldname)
	field = meta.get_field(fieldname)
	if field is not None and is_personal(field):
		raise ToolDenied(
			"field_not_permitted",
			_("Field {0} holds personal data. It cannot filter or sort.", context=CONTEXT).format(fieldname),
		)


def check_not_masked(field, submitted: Any) -> None:
	"""Refuse to write the mask marker into a personal field. The client read only the marker."""
	if is_personal(field) and submitted == masking.REDACTED:
		raise ToolDenied(
			"invalid_arguments",
			_(
				"Field {0} shows a masked value. Send the real value or leave the field out.", context=CONTEXT
			).format(field.fieldname),
		)


def mask_row(row: dict[str, Any], meta: "Meta") -> dict[str, Any]:
	"""Mask the personal fields of a list row. Other values stay as they are."""
	return {
		key: masking.mask_value(cell)
		if (field := meta.get_field(key)) is not None and is_personal(field)
		else cell
		for key, cell in row.items()
	}


def clean(record: dict[str, Any], meta: "Meta", parenttype: str | None = None) -> dict[str, Any]:
	"""Keep only the readable fields in a record dict. Child tables are cleaned too.

	Frappe empties the value of a field with a high permission level but leaves the key.
	Here the key is removed too. Secret fields and internal keys are removed too.
	A personal field keeps its key and loses its value to the mask marker (G-90).
	"""
	allowed = readable(meta, parenttype)
	cleaned = {}
	for key, field_value in record.items():
		field = meta.get_field(key)
		if key.startswith("_") or policy.is_secret_fieldname(key):
			continue
		if field is not None and key not in allowed:
			continue
		if (
			field is not None
			and field.fieldtype in ("Table", "Table MultiSelect")
			and isinstance(field_value, list)
		):
			if field.options in policy.READ_BLOCKED:
				continue
			child_meta = frappe.get_meta(field.options)
			field_value = [
				clean(row, child_meta, meta.name) if isinstance(row, dict) else row for row in field_value
			]
		cleaned[key] = masking.mask_value(field_value) if field is not None and is_personal(field) else field_value
	return cleaned
