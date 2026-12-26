# SPDX-License-Identifier: MIT
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def setup_fields():
    fields = [
        ("custom_document_kind", "Electronic Document Type", "Data"),
        ("custom_ettn", "ETTN", "Data"),
        ("custom_document_status", "Electronic Document Status", "Data"),
        ("custom_document_xml", "Electronic Document XML", "Attach"),
        ("custom_document_pdf", "Electronic Document PDF", "Attach"),
    ]
    create_custom_fields(
        {
            "Customer": [
                {
                    "fieldname": "custom_e_invoice_registered",
                    "label": "Registered for E-Invoice",
                    "fieldtype": "Check",
                    "insert_after": "tax_id",
                }
            ],
            "Sales Invoice": [
                {
                    "fieldname": name,
                    "label": label,
                    "fieldtype": kind,
                    "insert_after": fields[index - 1][0] if index else "customer",
                    "read_only": 1,
                    "no_copy": 1,
                    "in_standard_filter": int(name == "custom_document_status"),
                }
                for index, (name, label, kind) in enumerate(fields)
            ],
        }
    )
