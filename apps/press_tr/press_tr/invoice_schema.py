"""G-10: install the read-only Invoice fields that keep the Turkish lira rate.

CC-P208 (G-20): the VAT fields of the invoice and the VAT rate of "Press Settings" are installed here
too. ``press_tr.invoice_tax.InvoiceVat`` fills the invoice fields.

CC-P335: the invoice also keeps the VAT country, the reverse charge flag and its note. The team
keeps its VAT number and whether an operator confirmed it. Only a confirmed number gives reverse
charge. No VIES request is sent.

``press_tr.exchange_rates.set_invoice_rate`` fills these fields once, when the invoice leaves
Draft. No Turkish lira price field is created on Site Plan: plan prices stay in US dollars.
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
					"description": "VAT added to the amount due. Zero when no VAT applies or under reverse charge.",
				},
				{
					"fieldname": "vat_country",
					"fieldtype": "Link",
					"label": "VAT Country",
					"options": "Country",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_amount",
					"description": "Country whose VAT rule was used on this invoice.",
				},
				{
					"fieldname": "vat_reverse_charge",
					"fieldtype": "Check",
					"label": "Reverse Charge",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_country",
					"description": "Set when the business buyer accounts for the VAT itself.",
				},
				{
					"fieldname": "vat_note",
					"fieldtype": "Small Text",
					"label": "VAT Note",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_reverse_charge",
					"description": "Legal VAT note printed on the invoice, such as the reverse charge note.",
				},
			],
			"Team": [
				{
					"fieldname": "ptr_vat_number",
					"fieldtype": "Data",
					"label": "VAT Number",
					"insert_after": "country",
					"description": "VAT number of a business team, with its country prefix.",
				},
				{
					"fieldname": "ptr_vat_number_valid",
					"fieldtype": "Check",
					"label": "VAT Number Confirmed",
					"read_only": 1,
					"insert_after": "ptr_vat_number",
					"description": "Set by an operator after the VAT number is checked. Only a confirmed number gives reverse charge.",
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
