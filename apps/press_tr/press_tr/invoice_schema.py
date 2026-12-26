"""G-10: install the read-only Invoice fields that keep the Turkish lira rate.

CC-P208 (G-20): the VAT fields of the invoice and the VAT rate of "Press Settings" are installed here
too. ``press_tr.invoice_tax.InvoiceVat`` fills the invoice fields.

``press_tr.exchange_rates.set_invoice_rate`` fills these fields once, when the invoice leaves
Draft. ``press_tr.ecb_rates.set_invoice_ecb_rate`` fills the ECB fields of an invoice in
another currency (CC-P337). No Turkish lira price field is created on Site Plan: plan prices stay in US dollars.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def sync_invoice_fields():
	create_custom_fields(
		{
			"Invoice": [
				{
					"fieldname": "try_exchange_rate",
					"fieldtype": "Float",
					"label": "Turkish Lira Rate",
					"precision": "4",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "exchange_rate",
					"description": "US dollar selling rate on the invoice day.",
				},
				{
					"fieldname": "try_exchange_rate_date",
					"fieldtype": "Date",
					"label": "Turkish Lira Rate Date",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_exchange_rate",
				},
				{
					"fieldname": "try_exchange_rate_source",
					"fieldtype": "Data",
					"label": "Turkish Lira Rate Source",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_exchange_rate_date",
				},
				{
					"fieldname": "try_total",
					"fieldtype": "Float",
					"label": "Total in Turkish Lira",
					"precision": "2",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_exchange_rate_source",
				},
				# CC-P337: an invoice in another currency keeps the ECB rate of its day.
				{
					"fieldname": "ecb_rate",
					"fieldtype": "Float",
					"label": "ECB Rate",
					"precision": "6",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_total",
					"description": "ECB reference rate on the invoice day: invoice currency for one euro.",
				},
				{
					"fieldname": "ecb_rate_date",
					"fieldtype": "Date",
					"label": "ECB Rate Date",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "ecb_rate",
					"description": "Date ECB published the rate written on this invoice.",
				},
				{
					"fieldname": "ecb_rate_source",
					"fieldtype": "Data",
					"label": "ECB Rate Source",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "ecb_rate_date",
					"description": "Source of the rate written on this invoice.",
				},
				{
					"fieldname": "ecb_first_invoice",
					"fieldtype": "Link",
					"options": "Invoice",
					"label": "First Invoice",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "ecb_rate_source",
					"description": "For a refund or a subscription change: the first invoice. Its ECB rate is used.",
				},
				{
					"fieldname": "vat_rate",
					"fieldtype": "Percent",
					"label": "VAT Rate",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "gst",
					"description": "VAT percentage used on this invoice. Zero when no VAT applies.",
				},
				{
					"fieldname": "vat_amount",
					"fieldtype": "Currency",
					"label": "VAT",
					"options": "currency",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_rate",
					"description": "VAT added to the amount due of a Turkish team's Turkish lira invoice.",
				},
			],
			"Press Settings": [
				{
					"fieldname": "vat_percentage",
					"fieldtype": "Percent",
					"label": "VAT Percentage",
					"insert_after": "gst_percentage",
					"description": "VAT percentage for Turkish lira invoices of teams in Türkiye.",
				},
			],
		}
	)
