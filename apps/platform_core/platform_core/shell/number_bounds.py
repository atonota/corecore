# SPDX-License-Identifier: MIT
"""Lower and upper limits of a number field (CC-80).

The limits come from the field definition: `min_value` and `max_value`. A site sets them with a
Property Setter on the field (`Meta.apply_property_setters` copies any property onto the DocField),
so Frappe stays unchanged. A missing limit means no limit, and a limit itself is accepted.
The comparison never writes the value. The `validate` hook refuses a value outside the limits on
every save path, and the shell record save refuses it before the record is locked.
"""

from decimal import Decimal, InvalidOperation

import frappe

NUMBER_FIELDTYPES = {"Int", "Long Int", "Float", "Currency", "Percent"}
MAX_NUMBER_TEXT = 64
# Frappe stores numbers in at most 21 digits. A larger exponent would only cost time.
MAX_DIGITS = 30


class NumberOutOfRange(frappe.ValidationError):
	http_status_code = 417


def invalid_number() -> None:
	frappe.throw(
		frappe._("The number is not valid.", context="shell.number_bounds"),
		frappe.ValidationError,
	)


def read_number(raw: object) -> Decimal:
	"""Read a finite number from JSON or query text. Booleans are not numbers."""
	if isinstance(raw, bool) or not isinstance(raw, int | float | str | Decimal):
		invalid_number()
	text = str(raw).strip()
	if not text or len(text) > MAX_NUMBER_TEXT:
		invalid_number()
	try:
		number = Decimal(text)
	except InvalidOperation:
		invalid_number()
	if not number.is_finite() or abs(number.adjusted()) > MAX_DIGITS or number.as_tuple().exponent < -MAX_DIGITS:
		invalid_number()
	return number


def field_bounds(field) -> tuple[Decimal | None, Decimal | None]:
	"""Read the limits from the definition. An empty limit is no limit."""
	limits = []
	for key in ("min_value", "max_value"):
		raw = field.get(key)
		if raw is None or raw == "":
			limits.append(None)
			continue
		try:
			limits.append(read_number(raw))
		except frappe.ValidationError:
			# The member cannot fix a broken definition, so the message names the definition.
			frappe.throw(
				frappe._(
					"The limits of {0} are not valid. Ask a System Manager to correct the field definition.",
					context="shell.number_bounds",
				).format(field.fieldname),
				frappe.ValidationError,
			)
	return limits[0], limits[1]


def within_bounds(number: Decimal, minimum: Decimal | None, maximum: Decimal | None) -> bool:
	return (minimum is None or number >= minimum) and (maximum is None or number <= maximum)


def json_number(number: Decimal | None) -> int | float | None:
	if number is None:
		return None
	return int(number) if number == number.to_integral_value() else float(number)


def compare(payload: dict, fieldname: str, raw: object) -> dict:
	"""Compare a value with the limits of a readable number field. Nothing is written."""
	schema = payload["schema"]
	visible = next(
		(field for field in schema["fields"] if field["fieldname"] == fieldname and not field.get("hidden")),
		None,
	)
	if not visible or visible["fieldtype"] not in NUMBER_FIELDTYPES:
		frappe.throw(
			frappe._("Choose a readable number field.", context="shell.number_bounds"),
			frappe.ValidationError,
		)
	field = frappe.get_meta(schema["name"]).get_field(fieldname)
	number = read_number(raw)
	minimum, maximum = field_bounds(field)
	return {
		"doctype": schema["name"],
		"fieldname": fieldname,
		"value": json_number(number),
		"minimum": json_number(minimum),
		"maximum": json_number(maximum),
		"accepted": within_bounds(number, minimum, maximum),
	}


def check_value(field, raw: object) -> None:
	"""Refuse a value outside the limits before the record is saved.

	A field without limits and an empty value are left to Frappe.
	"""
	if field.fieldtype not in NUMBER_FIELDTYPES or raw is None or raw == "":
		return
	minimum, maximum = field_bounds(field)
	if minimum is None and maximum is None:
		return
	if within_bounds(read_number(raw), minimum, maximum):
		return
	label = frappe._(field.get("label") or field.fieldname)
	if maximum is None:
		message = frappe._("{0} must be at least {1}.", context="shell.number_bounds")
		limits = (json_number(minimum),)
	elif minimum is None:
		message = frappe._("{0} must be at most {1}.", context="shell.number_bounds")
		limits = (json_number(maximum),)
	else:
		message = frappe._("{0} must be between {1} and {2}.", context="shell.number_bounds")
		limits = (json_number(minimum), json_number(maximum))
	frappe.throw(message.format(label, *limits), NumberOutOfRange)


def check_document(doc, method=None) -> None:
	"""doc_events["*"]["validate"]: no save path writes a number outside its limits."""
	if any(getattr(frappe.flags, name, False) for name in ("in_install", "in_migrate", "in_patch")):
		return
	for row in (doc, *doc.get_all_children()):
		for field in frappe.get_meta(row.doctype).fields:
			if field.fieldtype in NUMBER_FIELDTYPES:
				check_value(field, row.get(field.fieldname))
