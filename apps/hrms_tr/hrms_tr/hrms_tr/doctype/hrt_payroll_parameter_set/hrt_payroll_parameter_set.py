"""The legal values of a payroll period (G-108)."""

from frappe.model.document import Document

from hrms_tr.payroll_settings import validate_parameter_set


class HRTPayrollParameterSet(Document):
	def validate(self):
		validate_parameter_set(self)
