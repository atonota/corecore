# SPDX-License-Identifier: MIT
app_name = "press_tr_finance"
app_title = "Press Finance"
app_publisher = "Platform"
app_description = "Receives paid Press invoices on the operations ERPNext site"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["frappe", "erpnext"]

after_install = "press_tr_finance.install.after_install"
after_migrate = "press_tr_finance.install.after_migrate"

# Press posts a paid invoice to /api/method/create-fc-invoice. See contracts/press_tr_finance-events.md.
override_whitelisted_methods = {
	"create-fc-invoice": "press_tr_finance.api.invoice.create_fc_invoice",
}

# CC-P211: a submitted Sales Invoice is sent as e-Fatura or e-Arsiv. See e_document/delivery.py.
# Users may not change the e-document fields, and a sent e-document blocks the cancel.
doc_events = {
	"Sales Invoice": {
		"validate": "press_tr_finance.e_document.delivery.protect_e_document_fields",
		"before_update_after_submit": "press_tr_finance.e_document.delivery.protect_e_document_fields",
		"on_submit": "press_tr_finance.e_document.delivery.on_submit",
		"before_cancel": "press_tr_finance.e_document.delivery.stop_cancel_of_sent_document",
		"on_cancel": "press_tr_finance.e_document.delivery.drop_unsent_document",
	},
}
