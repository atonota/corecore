app_name = "tr_localization"
app_title = "Turkey Localization"
app_publisher = "Platform"
app_description = "Turkish locale and address support"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["frappe"]

after_install = "tr_localization.install.after_install"
after_migrate = "tr_localization.install.after_migrate"

# CC-P431: the SMS provider of this app. The site setting "sms_provider" chooses it.
sms_providers = {"http_json": "tr_localization.sms_gateway.HttpSmsProvider"}

doc_events = {
    "Company": {"on_update": "tr_localization.company.install_tax_templates"},
    "Address": {"validate": "tr_localization.address.validate_address"},
    # CC-P381: the basic financial profile keeps new items and invoices without stock.
    "Item": {"before_insert": "tr_localization.financial_profile.keep_item_without_stock"},
    "Sales Invoice": {
        "before_validate": "tr_localization.financial_profile.keep_invoice_without_stock",
        "validate": "tr_localization.e_invoice_status.protect_system_fields",
        "before_cancel": "tr_localization.e_invoice_status.protect_system_fields",
    },
    "Purchase Invoice": {"before_validate": "tr_localization.financial_profile.keep_invoice_without_stock"},
}

user_data_fields = [
    {
        "doctype": "Address",
        "filter_by": "email_id",
        "redact_fields": [
            "custom_trl_tax_id",
            "custom_trl_identity_number",
            "custom_trl_tax_office",
            "custom_trl_district",
        ],
    }
]
