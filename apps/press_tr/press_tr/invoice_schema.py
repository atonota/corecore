"""G-10: install the read-only Invoice fields that keep the Turkish lira rate.

CC-P208 (G-20): the VAT fields of the invoice and the VAT rate of "Press Settings" are installed here
too. ``press_tr.invoice_tax.InvoiceVat`` fills the invoice fields.

CC-P336: the read-only sales tax fields. ``press_tr.sales_tax.InvoiceSalesTax`` fills them.

CC-P217 (G-25): the Turkish lira team limit fields of "Press Settings" and the Turkish lira budget
alert field of "Team" are installed here too. ``press_tr.team_limits`` reads them.

CC-P335: the invoice also keeps the VAT country, the reverse charge flag and its note. The team
keeps its VAT number and whether an operator confirmed it. Only a confirmed number gives reverse
charge. No VIES request is sent.

``press_tr.exchange_rates.set_invoice_rate`` fills these fields once, when the invoice leaves
Draft. ``press_tr.ecb_rates.set_invoice_ecb_rate`` fills the ECB fields of an invoice in
another currency (CC-P337). No Turkish lira price field is created on Site Plan: plan prices stay in US dollars.

CC-P212 (G-22, SA-35): the read-only e-invoice fields. Only ``press_tr.e_invoice.record_result``
writes them, after it checked the signature of the operations site.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def sync_invoice_fields():
	create_custom_fields(
		{
			"Invoice": [
				*[
					{
						"fieldname": "gib_" + key,
						"fieldtype": fieldtype,
						"label": label,
						"read_only": 1,
						"no_copy": 1,
						"hidden": 1,
						"print_hide": 1,
					}
					for key, fieldtype, label in (
						("state", "Data", "GIB Delivery State"),
						("number", "Data", "GIB Document Number"),
						("ettn", "Data", "GIB UUID"),
						("response", "Long Text", "GIB Response"),
						("xml", "Long Text", "GIB Signed Invoice"),
					)
				],
				{
					"fieldname": "try_exchange_rate",
					"fieldtype": "Float",
					"label": "Turkish Lira Rate",
					"precision": "6",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "exchange_rate",
					"description": "US dollar selling rate on the invoice day. An invoice of a team in Türkiye in another currency "
					"keeps the TCMB buying rate of its tax day.",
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
					"label": "Reference Rate",
					"precision": "6",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_total",
					"description": "Reference rate on the invoice day: invoice currency for one euro.",
				},
				{
					"fieldname": "ecb_rate_date",
					"fieldtype": "Date",
					"label": "Reference Rate Date",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "ecb_rate",
					"description": "Date the bank published the rate written on this invoice.",
				},
				{
					"fieldname": "ecb_rate_source",
					"fieldtype": "Data",
					"label": "Reference Rate Source",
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
					"description": "For a refund or a subscription change: the first invoice. Its reference rate is used.",
				},
				{
					"fieldname": "e_invoice_type",
					"fieldtype": "Select",
					"label": "E-Invoice Type",
					"options": "\nE-Invoice\nE-Archive",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "try_total",
					"description": "E-invoice or e-archive invoice, as the operations site issued it.",
				},
				{
					"fieldname": "ettn",
					"fieldtype": "Data",
					"label": "ETTN",
					"read_only": 1,
					"no_copy": 1,
					"in_standard_filter": 1,
					"insert_after": "e_invoice_type",
					"description": "Unique e-invoice number (ETTN) that GIB knows the document by.",
				},
				{
					"fieldname": "gib_status",
					"fieldtype": "Select",
					"label": "GIB Status",
					"options": "\nPending\nApproved\nRejected\nCancelled",
					"read_only": 1,
					"no_copy": 1,
					"in_list_view": 1,
					"insert_after": "ettn",
					"description": "Last e-invoice status that the operations site reported from GIB.",
				},
				{
					"fieldname": "e_invoice_pdf",
					"fieldtype": "Attach",
					"label": "Approved E-Invoice PDF",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "gib_status",
					"description": "Private PDF of the approved e-invoice. The customer downloads this file.",
				},
				{
					"fieldname": "e_invoice_xml",
					"fieldtype": "Attach",
					"label": "Approved E-Invoice XML",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "e_invoice_pdf",
					"description": "Private UBL XML of the approved e-invoice.",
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
					"description": "VAT of the whole invoice. Zero when no VAT applies or under reverse charge.",
				},
				{
					"fieldname": "vat_base",
					"fieldtype": "Currency",
					"label": "VAT Base",
					"options": "currency",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_amount",
					"description": "Net amount that the VAT of a team in Türkiye is worked out on.",
				},
				{
					"fieldname": "gift_discount",
					"fieldtype": "Currency",
					"label": "Gift Credit Discount",
					"options": "currency",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_base",
					"description": "Gift credit used when the invoice was issued. The amount includes VAT.",
				},
				{
					"fieldname": "vat_base_try",
					"fieldtype": "Currency",
					"label": "VAT Base in Turkish Lira",
					"options": "TRY",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "gift_discount",
					"description": "VAT base of an invoice in another currency, at the TCMB buying rate.",
				},
				{
					"fieldname": "vat_amount_try",
					"fieldtype": "Currency",
					"label": "VAT in Turkish Lira",
					"options": "TRY",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_base_try",
					"description": "VAT of an invoice in another currency, at the TCMB buying rate.",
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
				{
					"fieldname": "sales_tax_amount",
					"fieldtype": "Currency",
					"label": "Sales Tax",
					"options": "currency",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "vat_amount",
					"description": "GST, HST, QST or US sales tax added to the amount due. Zero when none applies.",
				},
				{
					"fieldname": "sales_tax_lines",
					"fieldtype": "JSON",
					"label": "Sales Tax Lines",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "sales_tax_amount",
					"description": "One line per tax with its name, place, rate, amount and source.",
				},
				{
					"fieldname": "sales_tax_source",
					"fieldtype": "Data",
					"label": "Sales Tax Source",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "sales_tax_lines",
					"description": "Where the sales tax came from: the dated rate table or the US tax provider.",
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
				{
					"fieldname": "budget_alert_threshold_try",
					"fieldtype": "Currency",
					"label": "Monthly Alert Limit (TRY)",
					"options": "TRY",
					"insert_after": "monthly_alert_threshold",
					"description": "Monthly budget alert amount in Turkish lira. "
					"Monthly Alert Limit gets its US dollar value at the rate of the day.",
				},
			],
			"Press Settings": [
				{
					"fieldname": "vat_percentage",
					"fieldtype": "Percent",
					"label": "VAT Percentage",
					"insert_after": "gst_percentage",
					"description": "VAT percentage for invoices of teams in Türkiye.",
				},
				{
					"fieldname": "try_team_spending_limit",
					"fieldtype": "Currency",
					"label": "Team Spending Limit (TRY)",
					"options": "TRY",
					"insert_after": "vat_percentage",
					"description": "Spending limit of a new team in Türkiye, in Turkish lira. "
					"The team gets its US dollar value at the rate of the day.",
				},
				{
					"fieldname": "try_budget_alert_threshold",
					"fieldtype": "Currency",
					"label": "Budget Alert Threshold (TRY)",
					"options": "TRY",
					"insert_after": "try_team_spending_limit",
					"description": "Monthly budget alert amount of a new team in Türkiye, in Turkish lira. "
					"The team gets its US dollar value at the rate of the day.",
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
