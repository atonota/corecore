# SPDX-License-Identifier: AGPL-3.0
import frappe
from frappe.model.document import Document


class PTRWithholdingCertificate(Document):
	pass


def on_doctype_update() -> None:
	# CC-P328: one team uses one certificate number once.
	frappe.db.add_unique(
		"PTR Withholding Certificate",
		["team", "certificate_number"],
		constraint_name="unique_team_certificate_number",
	)
