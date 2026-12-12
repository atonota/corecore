"""Work out which fields the user may read and write, and clean the response."""

import json
from decimal import Decimal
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


def _contains_marker(value: Any) -> bool:
	if isinstance(value, str):
		return masking.REDACTED in value
	if isinstance(value, dict):
		return any(_contains_marker(key) or _contains_marker(member) for key, member in value.items())
	if isinstance(value, (list, tuple)):
		return any(_contains_marker(member) for member in value)
	return False


def check_not_masked(field, submitted: Any, *, updating: bool = False) -> None:
	"""Reject a placeholder when there is no matching stored display to restore."""
	if (updating and _contains_marker(submitted)) or (is_personal(field) and submitted == masking.REDACTED):
		raise _ambiguous_edit(field)


def _ambiguous_edit(field):
	return ToolDenied(
		"invalid_arguments",
		_(
			"Field {0} shows a masked value. Send the real value or leave the field out.", context=CONTEXT
		).format(field.fieldname),
	)


def _same_display(left, right):
	# Python considers True and 1 equal, including inside lists and objects.
	if type(left) is not type(right):
		return False
	if isinstance(left, dict):
		return left.keys() == right.keys() and all(_same_display(left[key], right[key]) for key in left)
	if isinstance(left, (list, tuple)):
		return len(left) == len(right) and all(_same_display(a, b) for a, b in zip(left, right))
	return left == right


def _unique_members(pairs):
	result = dict(pairs)
	if len(result) != len(pairs):
		raise ValueError("Duplicate JSON member")
	return result


def _load_json(value):
	return json.loads(value, parse_float=Decimal, object_pairs_hook=_unique_members)


def _record_text(value):
	return isinstance(value, str) and value.lstrip().startswith(("{", "["))


def _lossy_display(stored, display):
	if stored == display:
		return False
	if _record_text(stored) and _record_text(display):
		try:
			return not _same_display(_load_json(stored), _load_json(display))
		except (ValueError, RecursionError):
			pass
	return True


def _merge_display(field, submitted, stored, display):
	if _same_display(submitted, display):
		return stored
	if not _lossy_display(stored, display):
		check_not_masked(field, submitted, updating=True)
		return submitted
	if isinstance(stored, dict) and isinstance(display, dict) and isinstance(submitted, dict):
		hidden = stored.keys() - display.keys()
		if hidden & submitted.keys():
			raise _ambiguous_edit(field)
		merged = {key: stored[key] for key in hidden}
		for key in display.keys() - submitted.keys():
			if _lossy_display(stored[key], display[key]):
				raise _ambiguous_edit(field)
		for key, value in submitted.items():
			if key in display:
				merged[key] = _merge_display(field, value, stored[key], display[key])
			else:
				check_not_masked(field, {key: value}, updating=True)
				merged[key] = value
		return merged
	if _record_text(stored) and _record_text(display) and _record_text(submitted):
		try:
			merged = _merge_display(field, _load_json(submitted), _load_json(stored), _load_json(display))
			return masking.dump_json(merged)
		except (ValueError, RecursionError):
			raise _ambiguous_edit(field) from None

	# A text column supports an explicit replacement with plain text. A changed
	# record or array needs a reliable mapping to its hidden members.
	if isinstance(submitted, (dict, list)) or (
		isinstance(display, (dict, list)) or _record_text(stored)
	) and (field.fieldtype == "JSON" or not isinstance(submitted, str) or _record_text(submitted)):
		raise _ambiguous_edit(field)
	if isinstance(stored, str) and isinstance(submitted, str):
		if any(char in stored for char in "{[") and any(char in submitted for char in "{["):
			raise _ambiguous_edit(field)
	check_not_masked(field, submitted, updating=True)
	return submitted


def has_masked_record(field, stored: Any) -> bool:
	"""An omitted child field may hold JSON members hidden from the model."""
	if not isinstance(stored, (dict, list)) and not _record_text(stored):
		return False
	return _lossy_display(stored, mask_field(field.fieldname, stored, field))


def restore_value(field, submitted: Any, stored: Any) -> Any:
	"""Apply visible edits while preserving members omitted from the display."""
	display = mask_field(field.fieldname, stored, field)
	return _merge_display(field, submitted, stored, display)


def _visible_key(fieldname, field=None) -> bool:
	return masking.visible_key(fieldname) and (field is None or not policy.is_secret_field(field))


def mask_field(fieldname, content: Any, field=None) -> Any:
	return masking.mask_content(
		content,
		personal=masking.is_personal_field(fieldname) or (field is not None and is_personal(field)),
		typed_json=field is not None and field.fieldtype == "JSON",
	)


def mask_row(row: dict[str, Any], meta: "Meta") -> dict[str, Any]:
	"""Mask personal fields and identifiers embedded in selected columns."""
	masked_row = {}
	for fieldname, column_content in row.items():
		field = meta.get_field(fieldname)
		if _visible_key(fieldname, field):
			masked_row[fieldname] = mask_field(fieldname, column_content, field)
	return masked_row


def clean(record: dict[str, Any], meta: "Meta", parenttype: str | None = None) -> dict[str, Any]:
	"""Keep only the readable fields in a record dict. Child tables are cleaned too.

	Frappe empties the value of a field with a high permission level but leaves the key.
	Here the key is removed too. Secret fields and internal keys are removed too.
	A personal field keeps its key and loses its value to the mask marker (G-90).
	"""
	allowed = readable(meta, parenttype) | {"doctype"}
	if parenttype:
		allowed.update(("parent", "parenttype", "parentfield"))
	cleaned_record = {}
	for fieldname, field_content in record.items():
		field = meta.get_field(fieldname)
		if not _visible_key(fieldname, field):
			continue
		if fieldname not in allowed:
			continue
		if (
			field is not None
			and field.fieldtype in ("Table", "Table MultiSelect")
			and isinstance(field_content, list)
		):
			if field.options in policy.READ_BLOCKED:
				continue
			child_meta = frappe.get_meta(field.options)
			if is_personal(field):
				cleaned_record[fieldname] = masking.mask_value(field_content)
			else:
				cleaned_record[fieldname] = [
					clean(row, child_meta, meta.name) if isinstance(row, dict) else mask_field(None, row)
					for row in field_content
				]
			continue
		cleaned_record[fieldname] = mask_field(fieldname, field_content, field)
	return cleaned_record
