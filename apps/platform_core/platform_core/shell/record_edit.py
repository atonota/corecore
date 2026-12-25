# SPDX-License-Identifier: MIT
"""Save a form only when the member read the latest version of the record (CC-34).

The form sends the record's `modified` value as `version` (contracts/idempotency.md, section 7).
`update_with_version` locks the record, checks the write right and compares the versions. An old
form changes nothing; the member is told to open the latest version. Changes are never merged.
"""

import json
import re
from typing import Any

import frappe
from frappe.model import NO_VALUE_FIELDS, get_permitted_fields

from platform_core.version_check import update_with_version

FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_NAME_LENGTH = 140
MAX_VERSION_LENGTH = 32
MAX_VALUES = 100
MAX_VALUES_BYTES = 65_536
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
SCALAR_TYPES = (str, int, float, bool, type(None))


class InvalidSaveRequest(frappe.ValidationError):
	http_status_code = 400


def invalid() -> None:
	frappe.throw(
		frappe._("The record save parameters are invalid.", context="shell.record_edit"),
		InvalidSaveRequest,
	)


def short_text(parameter: object, limit: int) -> str:
	if not isinstance(parameter, str) or not parameter.strip() or len(parameter) > limit:
		invalid()
	return parameter.strip()


def read_values(raw: object) -> dict[str, Any]:
	"""The form values arrive as a JSON object, or as its text in a form-encoded request."""
	if isinstance(raw, str):
		if len(raw) > MAX_VALUES_BYTES or len(raw.encode("utf-8", errors="replace")) > MAX_VALUES_BYTES:
			invalid()
		try:
			raw = json.loads(raw)
		except (ValueError, RecursionError):
			invalid()
	if not isinstance(raw, dict) or not raw or len(raw) > MAX_VALUES:
		invalid()
	for fieldname, field_value in raw.items():
		if not isinstance(fieldname, str) or not FIELD_PATTERN.fullmatch(fieldname):
			invalid()
		if not isinstance(field_value, SCALAR_TYPES):
			invalid()
	# JSON requests arrive already decoded. Bound the UTF-8 object representation too.
	try:
		encoded = json.dumps(raw, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
	except ValueError:
		invalid()
	if len(encoded) > MAX_VALUES_BYTES:
		invalid()
	return raw


def writable_fields(meta, doctype: str, user: str) -> set[str]:
	"""Resolve on the server the fields this member may write (CC-83).

	Frappe lists the fields by permission level. A masked field that the member cannot unmask is
	also protected: the member reads only its mask, so the form cannot change it. The metadata
	reply leaves the same fields out of `writable` (shell/metadata.visible_schema).
	"""
	permitted = set(get_permitted_fields(doctype, user=user, permission_type="write", ignore_virtual=True))
	return permitted - {field.fieldname for field in meta.get_masked_fields()}


def check_writable(doctype: str, user: str, values: dict[str, Any]) -> None:
	"""Allow only plain fields of this DocType that the member may write."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	for fieldname in values:
		field = meta.get_field(fieldname)
		if (
			not field
			or field.read_only
			or field.fieldtype == "Read Only"
			or field.fieldtype in TABLE_FIELDTYPES
			or field.fieldtype in NO_VALUE_FIELDS
		):
			invalid()
	if not writable_fields(meta, doctype, user).issuperset(values):
		frappe.throw(
			frappe._("You cannot change one of these fields.", context="shell.record_edit"),
			frappe.PermissionError,
		)


def save_record(user: str) -> dict[str, str]:
	"""Save the changed fields of one record. Return its name and its new version."""
	form = frappe.form_dict
	doctype = short_text(form.get("doctype"), MAX_NAME_LENGTH)
	name = short_text(form.get("name"), MAX_NAME_LENGTH)
	version = short_text(form.get("version"), MAX_VERSION_LENGTH)
	values = read_values(form.get("values"))
	check_writable(doctype, user, values)
	try:
		return update_with_version(
			doctype,
			name,
			version,
			values,
			message=frappe._(
				"Another member changed this record after you opened it. Open the latest version and save again.",
				context="shell.record_edit",
			),
		)
	except frappe.PermissionError:
		# The detailed permission message may identify another organization.
		frappe.clear_messages()
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
