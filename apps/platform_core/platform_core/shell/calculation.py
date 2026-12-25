# SPDX-License-Identifier: MIT
"""Run read-only field calculations on the server (CC-84).

An installed app declares a calculation with the `read_only_calculations` hook. One entry names
the DocType, the read-only target field, the calculation type and the source fields:

	read_only_calculations = [
		{"doctype": "Sample Record", "fieldname": "total", "type": "sum", "sources": ["a", "b"]},
	]

The calculator chooses the handler by the calculation type. The core ships the "sum" handler. An
app adds a handler class with the `read_only_calculation_handlers` hook. The result is always
built from the source values. A value the client sends for the target field is never used.
Nothing is saved.
"""

from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import frappe

NUMBER_FIELD_TYPES = {"Int", "Float", "Currency", "Percent"}


class InvalidCalculationRequest(frappe.ValidationError):
	http_status_code = 400


class CalculationHandler:
	"""One calculation type. A subclass sets `type` and builds the result from the source numbers."""

	type: str = ""

	def calculate(self, sources: list[Decimal]) -> Decimal | int:
		raise NotImplementedError


class SumHandler(CalculationHandler):
	type = "sum"

	def calculate(self, sources: list[Decimal]) -> Decimal:
		return sum(sources, Decimal(0))


def configuration_error(message: str) -> None:
	"""A wrong declaration is a developer error. It never turns into a zero result."""
	frappe.throw(message, frappe.ValidationError)


def invalid_sources(fieldname: object) -> str:
	return frappe._("The calculation for {0} has invalid source fields.", context="shell.calculation").format(
		fieldname
	)


def to_number(field_value: object) -> Decimal:
	"""An empty value counts as zero, like an empty Frappe number field."""
	if field_value is None or (isinstance(field_value, str) and not field_value.strip()):
		return Decimal(0)
	if isinstance(field_value, bool) or not isinstance(field_value, int | float | str):
		raise InvalidCalculationRequest
	try:
		number = Decimal(str(field_value).strip())
	except InvalidOperation:
		raise InvalidCalculationRequest from None
	if not number.is_finite():
		raise InvalidCalculationRequest
	return number


def to_json_number(number: Decimal | int) -> int | float:
	number = Decimal(number)
	return int(number) if number == number.to_integral_value() else float(number)


class Calculator:
	"""Choose the handler by type and calculate each declared read-only field of one DocType."""

	def __init__(self, handlers: Iterable[CalculationHandler], declarations: Iterable[Mapping[str, Any]]):
		self.handlers: dict[str, CalculationHandler] = {}
		for calculation_handler in handlers:
			if not calculation_handler.type or calculation_handler.type in self.handlers:
				configuration_error(
					frappe._(
						"The calculation type {0} is registered twice or has no name.",
						context="shell.calculation",
					).format(calculation_handler.type)
				)
			self.handlers[calculation_handler.type] = calculation_handler
		self.declarations = list(declarations)

	@classmethod
	def current(cls) -> "Calculator":
		"""Build the calculator from the hooks of the installed apps."""
		handlers: list[CalculationHandler] = [SumHandler()]
		for path in frappe.get_hooks("read_only_calculation_handlers") or []:
			handler_class = frappe.get_attr(path)
			if not isinstance(handler_class, type) or not issubclass(handler_class, CalculationHandler):
				configuration_error(
					frappe._("{0} is not a calculation handler.", context="shell.calculation").format(path)
				)
			handlers.append(handler_class())
		return cls(handlers, frappe.get_hooks("read_only_calculations") or [])

	def calculate(self, payload: dict, values: Mapping[str, Any], *, read_only_fields: set[str]) -> dict:
		"""Calculate from the authorized schema. A source the user cannot read gives no result.

		`read_only_fields` holds the fields that the DocType definition marks as read-only.
		"""
		schema = payload["schema"]
		visible = {field["fieldname"]: field for field in schema["fields"]}
		results = {}
		for declaration in self.declarations:
			if declaration.get("doctype") != schema["name"]:
				continue
			fieldname = declaration.get("fieldname")
			sources = declaration.get("sources")
			selected = self.handlers.get(declaration.get("type"))
			if selected is None:
				configuration_error(
					frappe._(
						"The calculation type {0} is not registered.", context="shell.calculation"
					).format(declaration.get("type"))
				)
			if not isinstance(sources, list) or not sources or fieldname in sources or fieldname in results:
				configuration_error(invalid_sources(fieldname))
			target = visible.get(fieldname)
			if target is None or not target.get("read_only") or fieldname not in read_only_fields:
				continue
			if any(source not in visible for source in sources):
				continue
			if any(visible[source]["fieldtype"] not in NUMBER_FIELD_TYPES for source in sources):
				configuration_error(invalid_sources(fieldname))
			numbers = [to_number(values.get(source)) for source in sources]
			results[fieldname] = to_json_number(selected.calculate(numbers))
		return {"doctype": schema["name"], "values": results}


def calculate(payload: dict, values: Mapping[str, Any]) -> dict:
	"""Run the declared calculations for an authorized metadata payload."""
	meta = frappe.get_meta(payload["schema"]["name"])
	read_only_fields = {
		field["fieldname"]
		for field in payload["schema"]["fields"]
		if (definition := meta.get_field(field["fieldname"])) is not None
		and definition.get("read_only") in (True, 1, "1")
	}
	try:
		return Calculator.current().calculate(payload, values, read_only_fields=read_only_fields)
	except InvalidCalculationRequest:
		frappe.throw(
			frappe._("Each source value must be a number.", context="shell.calculation"),
			InvalidCalculationRequest,
		)
