"""Read the payroll parameter record of a date and check its rows before a save."""

from datetime import date
from decimal import Decimal

import frappe
from frappe import _

from hrms_tr.payroll_parameters import STATUSES, VERIFIED, Parameter, ParameterError, ParameterSet

DOCTYPE = "HRT Payroll Parameter Set"
# A site holds a few sets per year. The newest matching set is among the first rows.
MAX_SETS = 100


def to_decimal(raw) -> Decimal:
	# str() keeps the digits the user entered. Decimal(float) would add binary noise.
	return Decimal(str(raw or 0))


def to_date(day) -> date:
	"""A request sends a date as text. A loaded record holds a date."""
	return day if isinstance(day, date) else date.fromisoformat(str(day))


def parameters_of(doc) -> ParameterSet:
	return ParameterSet(
		Parameter(
			key=row.parameter_key,
			number=to_decimal(row.value),
			verified=row.verification_status == VERIFIED,
			threshold=to_decimal(row.threshold),
		)
		for row in doc.parameters
	)


def row_message(code: str) -> str:
	if code == "duplicate":
		return _("Parameter {0} has two rows with the same threshold.", context="hrms_tr")
	if code == "threshold_on_scalar":
		return _("Parameter {0} holds a single value. Leave its threshold empty.", context="hrms_tr")
	if code == "negative":
		return _("Parameter {0} cannot have a negative value or threshold.", context="hrms_tr")
	return _("Parameter {0} is not a known payroll parameter.", context="hrms_tr")


def validate_parameter_set(doc, method=None):
	if doc.valid_to and to_date(doc.valid_to) < to_date(doc.valid_from):
		frappe.throw(_("The last valid day cannot be before the first valid day.", context="hrms_tr"))
	for row in doc.parameters:
		if row.verification_status not in STATUSES:
			frappe.throw(
				_("Parameter {0} has an unknown verification status.", context="hrms_tr").format(
					row.parameter_key
				)
			)
		if row.verification_status == VERIFIED and not (row.source or "").strip():
			frappe.throw(
				_("Parameter {0} is verified. Enter the source of its value.", context="hrms_tr").format(
					row.parameter_key
				)
			)
	try:
		parameters_of(doc)
	except ParameterError as error:
		frappe.throw(row_message(error.code).format(error.key))


def load(on_date: date) -> ParameterSet:
	"""Return the parameter set with the newest start date that covers `on_date`.

	The read checks the caller's permission on the record.
	"""
	candidates = frappe.get_list(
		DOCTYPE,
		filters={"valid_from": ("<=", on_date)},
		fields=["name", "valid_to"],
		order_by="valid_from desc",
		limit_page_length=MAX_SETS,
	)
	for candidate in candidates:
		if candidate.valid_to is None or candidate.valid_to >= on_date:
			doc = frappe.get_doc(DOCTYPE, candidate.name)
			doc.check_permission("read")
			return parameters_of(doc)
	frappe.throw(_("No payroll parameter set covers {0}.", context="hrms_tr").format(on_date))
