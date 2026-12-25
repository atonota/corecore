# SPDX-License-Identifier: MIT
"""Save a form only when the member read the latest version of the record (CC-34).

The form sends the record's `modified` value as `version` (contracts/idempotency.md, section 7).
`update_with_version` locks the record, checks the write right and compares the versions. An old
form changes nothing; the member is told to open the latest version. Changes are never merged.

The form also sends the `schema_version` of the shared schema it was built from (CC-85). The
server compares it with the current field definition before anything else. A form from an old
definition saves nothing. The reply asks the member to refresh the form and returns the typed
values, so the refreshed form loses no field.
"""

import json
import re
from typing import Any

import frappe
from frappe.model import NO_VALUE_FIELDS, get_permitted_fields

from platform_core.shell.schema_version import schema_version
from platform_core.shell.session_locale import IdentityViewMasker
from platform_core.version_check import update_with_version

FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_NAME_LENGTH = 140
MAX_VERSION_LENGTH = 32
MAX_SCHEMA_VERSION_LENGTH = 64
MAX_VALUES = 100
MAX_VALUES_BYTES = 65_536
TABLE_FIELDTYPES = {"Table", "Table MultiSelect"}
SCALAR_TYPES = (str, int, float, bool, type(None))


class InvalidSaveRequest(frappe.ValidationError):
	http_status_code = 400


class SchemaVersionConflict(frappe.ValidationError):
	"""The field definition changed after the form was built."""

	http_status_code = 409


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


def check_schema_version(doctype: str, name: str, user: str, sent: str, values: dict[str, Any]) -> None:
	"""Refuse a form built from an old field definition. Only a reader learns the new version."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	current = schema_version(meta)
	if sent == current:
		return
	if not frappe.has_permission(doctype, "read", user=user):
		frappe.throw(frappe._("Permission denied"), frappe.PermissionError)
	frappe.local.response["schema_conflict"] = {
		"code": SchemaVersionConflict.__name__,
		"doctype": doctype,
		"name": name,
		"current_schema_version": current,
		"values": values,
	}
	frappe.throw(
		frappe._(
			"The form changed after you opened it. Refresh the form. Your entries are kept.",
			context="shell.record_edit",
		),
		SchemaVersionConflict,
	)


def check_writable(
	doctype: str,
	user: str,
	values: dict[str, Any],
	view_masker: IdentityViewMasker | None = None,
) -> None:
	"""Allow only plain fields of this DocType that the member may write."""
	meta = frappe.get_meta(doctype)
	if meta.istable:
		invalid()
	masker = IdentityViewMasker() if view_masker is None else view_masker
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
		if masker.rule_for(doctype, fieldname) is not None and masker.is_masked_placeholder(
			values[fieldname]
		):
			invalid()
	writable = set(get_permitted_fields(doctype, user=user, permission_type="write", ignore_virtual=True))
	writable -= masker.masked_fields_for_view(doctype, values.keys(), user)
	if not writable.issuperset(values):
		frappe.throw(
			frappe._("You cannot change one of these fields.", context="shell.record_edit"),
			frappe.PermissionError,
		)


def unique_field(error: Exception, doctype: str, name: str, values: dict[str, Any]) -> str | None:
	"""Map Frappe's database constraint only to a submitted, write-checked field."""
	if len(error.args) != 3 or error.args[:2] != (doctype, name):
		return None
	cause = error.args[2]
	constraint = getattr(getattr(cause, "diag", None), "constraint_name", None)
	if constraint:
		fieldname = constraint.removeprefix("unique_")
	else:
		# MariaDB reports the index at the end, after the (untrusted) duplicate value.
		if not isinstance(cause, Exception) or len(cause.args) != 2 or cause.args[0] != 1062:
			return None
		match = re.search(r"for key '(?:[^']+\.)?([A-Za-z_][A-Za-z0-9_]*)'$", str(cause.args[1]))
		if not match:
			return None
		fieldname = match[1]
	if fieldname in values and frappe.get_meta(doctype).get_field(fieldname).get("unique"):
		return fieldname
	return None


def save_record(user: str) -> dict[str, str]:
	"""Save the changed fields of one record. Return its name and its new version."""
	form = frappe.form_dict
	doctype = short_text(form.get("doctype"), MAX_NAME_LENGTH)
	name = short_text(form.get("name"), MAX_NAME_LENGTH)
	version = short_text(form.get("version"), MAX_VERSION_LENGTH)
	values = read_values(form.get("values"))
	sent_schema = form.get("schema_version")
	if sent_schema is not None:
		check_schema_version(doctype, name, user, short_text(sent_schema, MAX_SCHEMA_VERSION_LENGTH), values)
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
	except frappe.UniqueValidationError as error:
		frappe.clear_messages()
		fieldname = unique_field(error, doctype, name, values)
		if fieldname:
			frappe.local.response["field_error"] = {"fieldname": fieldname, "code": "unique"}

	# Raise outside the handler so the database error cannot enter the response traceback.
	frappe.throw(
		frappe._("This value is already in use. Enter a different value.", context="shell.record_edit"),
		frappe.ValidationError,
	)
