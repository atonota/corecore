"""G-10: install the read-only Invoice fields that keep the Turkish lira rate.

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
			],
		}
	)



def sync_billing_fields():
	"""Keep the exact field names consumed by the operations site's invoice endpoint."""
	create_custom_fields(
		{
			"Address": [
				{
					"fieldname": "tax_id",
					"fieldtype": "Data",
					"label": "Tax or Identity Number",
					"insert_after": "country",
				},
				{
					"fieldname": "tax_office",
					"fieldtype": "Data",
					"label": "Tax Office",
					"insert_after": "tax_id",
				},
			],
			"Team": [
				{
					"fieldname": "is_efatura_taxpayer",
					"fieldtype": "Check",
					"label": "e-Invoice Taxpayer",
					"insert_after": "custom_ptr_keycloak_org_id",
				},
				{
					"fieldname": "kep_address",
					"fieldtype": "Data",
					"label": "KEP Address",
					"insert_after": "is_efatura_taxpayer",
				},
			],
		}
	)
