# SPDX-License-Identifier: MIT
app_name = "press_tr_finance"
app_title = "Press TR Finance"
app_publisher = "Platform"
app_description = "Turkish electronic document delivery for ERPNext"
app_email = "noreply@example.test"
app_license = "MIT"
required_apps = ["erpnext"]

after_install = "press_tr_finance.install.setup_fields"
after_migrate = "press_tr_finance.install.setup_fields"
doc_events = {"Sales Invoice": {"on_submit": "press_tr_finance.delivery.on_submit"}}
