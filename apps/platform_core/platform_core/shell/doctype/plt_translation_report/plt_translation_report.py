# SPDX-License-Identifier: MIT
"""A wrong translation reported by a signed-in user, with its MQM errors (CC-P312)."""

import frappe
from frappe.model.document import Document

from platform_core.shell.translation_quality import ERROR_TYPES, SEVERITY_WEIGHTS


class PLTTranslationReport(Document):
	def validate(self):
		# The weight always follows the severity, also when a reviewer edits the rows at the desk.
		for row in self.get("errors") or []:
			if row.error_type not in ERROR_TYPES or row.severity not in SEVERITY_WEIGHTS:
				frappe.throw(
					frappe._(
						"Select a valid MQM error type and severity.", context="shell.translation_report"
					),
					frappe.ValidationError,
				)
			row.weight = SEVERITY_WEIGHTS[row.severity]
