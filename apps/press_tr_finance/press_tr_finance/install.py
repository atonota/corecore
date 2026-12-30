# SPDX-License-Identifier: MIT
"""Install the Customer and Sales Invoice fields of the Press finance app.

``custom_ptf_press_team`` ties an ERPNext customer to one Press team (CC-P210). The e-document
fields hold the e-Fatura or e-Arsiv result of a submitted Sales Invoice (CC-P211).
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

CUSTOM_FIELDS = {
	"Customer": [
		{
			"fieldname": "custom_ptf_press_team",
			"label": "Press Team",
			"fieldtype": "Data",
			"insert_after": "customer_name",
			"unique": 1,
			"read_only": 1,
			"no_copy": 1,
			"description": "Press team name. The Press finance receiver fills it.",
		},
		{
			"fieldname": "custom_ptf_e_invoice_registered",
			"label": "Registered for E-Invoice",
			"fieldtype": "Check",
			"insert_after": "tax_id",
			"description": (
				"Tick when the customer is an e-Fatura taxpayer. With a ten digit tax number the "
				"invoice goes out as e-Fatura, otherwise as e-Arsiv."
			),
		},
	],
	"Sales Invoice": [
		{
			"fieldname": fieldname,
			"label": label,
			"fieldtype": fieldtype,
			"insert_after": insert_after,
			"read_only": 1,
			"no_copy": 1,
			# Without allow_on_submit Frappe also refuses a change after submit. The app writes
			# the fields with db_set, which skips that check.
			"allow_on_submit": 0,
			"in_standard_filter": int(fieldname == "custom_ptf_e_document_status"),
			"description": description,
		}
		for fieldname, label, fieldtype, insert_after, description in (
			(
				"custom_ptf_e_document_type",
				"Electronic Document Type",
				"Data",
				"customer",
				"E-Invoice or E-Archive. The app picks it when the invoice is submitted.",
			),
			(
				"custom_ptf_ettn",
				"ETTN",
				"Data",
				"custom_ptf_e_document_type",
				"Universal identifier of the electronic document. Only the system sets it.",
			),
			(
				"custom_ptf_e_document_status",
				"Electronic Document Status",
				"Data",
				"custom_ptf_ettn",
				(
					"Provider status. Pending and Sending mean the invoice waits in the retry queue. "
					"Dropped means the invoice was cancelled before the send."
				),
			),
			(
				"custom_ptf_e_document_xml",
				"Electronic Document XML",
				"Attach",
				"custom_ptf_e_document_status",
				"Private XML file the provider returned.",
			),
			(
				"custom_ptf_e_document_pdf",
				"Electronic Document PDF",
				"Attach",
				"custom_ptf_e_document_xml",
				"Private PDF file the provider returned.",
			),
			(
				"custom_ptf_e_document_attempt",
				"Electronic Document Attempt",
				"Int",
				"custom_ptf_e_document_pdf",
				"Number of the last send try. Only the system sets it.",
			),
			(
				"custom_ptf_e_document_last_try",
				"Electronic Document Last Try",
				"Datetime",
				"custom_ptf_e_document_attempt",
				"Time of the last send try. The retry queue starts with the oldest one.",
			),
		)
	],
}


def after_install():
	create_custom_fields(CUSTOM_FIELDS, update=True)


def after_migrate():
	create_custom_fields(CUSTOM_FIELDS, update=True)
