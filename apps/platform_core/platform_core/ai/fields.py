"""Work out which fields the user may read and write, and clean the response."""

import json
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _

from platform_core.ai import policy
from platform_core.ai.errors import CONTEXT, ToolDenied
from platform_core.privacy import masking

if TYPE_CHECKING:
	from frappe.model.meta import Meta

STANDARD_FIELDS = ("name", "owner", "creation", "modified", "modified_by", "docstatus", "idx")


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


def readable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can read that are not secret."""
	permitted = _permitted(meta, "read", parenttype)
	names = {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted and not policy.is_secret_field(field)
	}
	return names | set(STANDARD_FIELDS)


def writable(meta: "Meta", parenttype: str | None = None) -> set[str]:
	"""Fields the user can write that are not secret."""
	permitted = _permitted(meta, "write", parenttype)
	return {
		field.fieldname
		for field in meta.fields
		if field.fieldname in permitted and not policy.is_secret_field(field)
	}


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


def is_personal(field) -> bool:
	"""Whether the field holds personal data by the shared masking dictionary (G-90)."""
	return masking.is_personal_field(field.fieldname, field.fieldtype, field.options)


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


def _visible_key(fieldname, field=None) -> bool:
	return (
		isinstance(fieldname, str)
		and not fieldname.startswith("_")
		and not policy.is_secret_fieldname(fieldname)
		and (field is None or not policy.is_secret_field(field))
		and masking.mask_text(fieldname) == fieldname
	)


def _mask_number(number: int | float | Decimal):
	text = str(number)
	if "e" in text.lower():
		decimal_number = Decimal(text)
		if 9 <= decimal_number.adjusted() <= 18:
			text = format(decimal_number, "f")
	return masking.REDACTED if masking.mask_text(text) != text else number


def _json_float(token: str):
	# Check the original digits before binary floating point can round a card number.
	if _mask_number(Decimal(token)) == masking.REDACTED:
		return masking.REDACTED
	return float(token)


def _mask_field(fieldname, content: Any, field=None) -> Any:
	if masking.is_personal_field(fieldname) or (field is not None and is_personal(field)):
		return masking.mask_value(content)
	if isinstance(content, dict):
		return {
			member_name: _mask_field(member_name, member_content)
			for member_name, member_content in content.items()
			if _visible_key(member_name)
		}
	if isinstance(content, list):
		return [_mask_field(None, member) for member in content]
	if isinstance(content, str):
		typed_json = field is not None and field.fieldtype == "JSON"
		encoded_container = content.lstrip().startswith(("{", "["))
		if typed_json or encoded_container:
			try:
				decoded = json.loads(content, parse_float=_json_float)
				return json.dumps(_mask_field(None, decoded), ensure_ascii=False, allow_nan=False)
			except json.JSONDecodeError:
				if typed_json or field is None:
					return masking.REDACTED
			except (InvalidOperation, ValueError, RecursionError):
				return masking.REDACTED
		return masking.mask_text(content)
	if isinstance(content, (int, float, Decimal)) and not isinstance(content, bool):
		return _mask_number(content)
	return content


def mask_row(row: dict[str, Any], meta: "Meta") -> dict[str, Any]:
	"""Mask personal fields and identifiers embedded in selected columns."""
	masked_row = {}
	for fieldname, column_content in row.items():
		field = meta.get_field(fieldname)
		if _visible_key(fieldname, field):
			masked_row[fieldname] = _mask_field(fieldname, column_content, field)
	return masked_row


def clean(data: dict[str, Any], meta: "Meta", parenttype: str | None = None) -> dict[str, Any]:
	"""Keep only the readable fields in a record dict. Child tables are cleaned too.

	Frappe empties the value of a field with a high permission level but leaves the key.
	Here the key is removed too. Secret fields and internal keys are removed too.
	A personal field keeps its key and loses its value to the mask marker (G-90).
	"""
	allowed = readable(meta, parenttype) | {"doctype"}
	if parenttype:
		allowed.update(("parent", "parenttype", "parentfield"))
	result = {}
	for key, value in data.items():
		field = meta.get_field(key)
		if not _visible_key(key, field):
			continue
		if key not in allowed:
			continue
		if (
			field is not None
			and field.fieldtype in ("Table", "Table MultiSelect")
			and isinstance(value, list)
		):
			if field.options in policy.READ_BLOCKED:
				continue
			child_meta = frappe.get_meta(field.options)
			if is_personal(field):
				result[key] = masking.mask_value(value)
			else:
				result[key] = [
					clean(row, child_meta, meta.name) if isinstance(row, dict) else _mask_field(None, row)
					for row in value
				]
			continue
		result[key] = _mask_field(key, value, field)
	return result
