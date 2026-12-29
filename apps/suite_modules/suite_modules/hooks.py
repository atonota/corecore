# SPDX-License-Identifier: AGPL-3.0
app_name = "suite_modules"
app_title = "Suite Modules"
app_publisher = "Platform"
app_description = "Runs the Suite products as modules of the core"
app_license = "AGPL-3.0"
app_email = "noreply@example.test"

# The core never imports this app. Install it BEFORE Suite: request checks and routes run in install
# order, so the core's rules answer first. Installing Suite first would let its file sync and its
# sign-in page answer before them.
required_apps = ["platform_core"]

# The same products as in `products.py`. A test compares the two lists.
app_module_screens = [
	{"id": "mail", "title": "Mail"},
	{"id": "calendar", "title": "Calendar"},
	{"id": "drive", "title": "Drive"},
	{"id": "writer", "title": "Writer"},
	{"id": "sheets", "title": "Sheets"},
	{"id": "slides", "title": "Slides"},
	{"id": "draw", "title": "Draw"},
	{"id": "meet", "title": "Meet"},
]
# The panel reaches these through `platform_core.api.app_modules.call`.
app_module_actions = {
	"list_products": "suite_modules.gate.list_products",
	"set_product_state": "suite_modules.gate.set_product_state",
	"open_mailbox": "suite_modules.mailbox.open_mailbox",
}
# A portal user may read the list. The function itself checks the Suite role.
website_user_allowed_methods = ["suite_modules.gate.list_products"]
before_request = ["suite_modules.gate.before_request", "suite_modules.account_mail.install_mails"]
before_install = "suite_modules.gate.before_install"

website_route_rules = [{"from_route": "/login", "to_route": "login"}]
get_website_user_home_page = "suite_modules.gate.home_page"
after_request = ["suite_modules.person.after_request"]
doc_events = {
	"User": {
		"before_insert": "suite_modules.people.before_user_insert",
		"before_save": "suite_modules.people.before_user_save",
		"on_update": "suite_modules.people.on_user_update",
	}
}
# Account mails. See `account_mail.py`.
extend_doctype_class = {
	"User": ["suite_modules.account_mail.EnglishAccountMail"],
	"User Invitation": ["suite_modules.account_mail.EnglishInvitation"],
	"Mail Account Request": ["suite_modules.account_mail.EnglishAccountRequest"],
	"Mail Exchange": ["suite_modules.account_mail.EnglishExportNotice"],
	"Contacts Exchange": ["suite_modules.account_mail.EnglishExportNotice"],
	"Calendar Exchange": ["suite_modules.account_mail.EnglishExportNotice"],
}
welcome_email = "suite_modules.account_mail.welcome_subject"
before_job = ["suite_modules.account_mail.set_job_language", "suite_modules.account_mail.install_mails"]
before_login = ["suite_modules.account_mail.install_mails"]
make_email_body_message = ["suite_modules.account_mail.clean_message"]
override_whitelisted_methods = {
	"frappe.twofactor.reset_otp_secret": "suite_modules.account_mail.reset_otp_secret"
}
# Short addresses for the links in the mails. The checks stay in the target functions.
website_redirects = [
	{
		"source": "/login-link",
		"target": "/api/method/frappe.www.login.login_via_key",
		"redirect_http_status": 302,
		"forward_query_parameters": True,
	},
	{
		"source": "/accept-invitation",
		"target": "/api/method/frappe.core.api.user_invitation.accept_invitation",
		"redirect_http_status": 302,
		"forward_query_parameters": True,
	},
	{
		"source": "/download-data",
		"target": "/api/method/frappe.utils.file_manager.download_file",
		"redirect_http_status": 302,
		"forward_query_parameters": True,
	},
	{
		"source": "/confirm-deletion",
		"target": "/api/method/frappe.website.doctype.personal_data_deletion_request"
		".personal_data_deletion_request.confirm_deletion",
		"redirect_http_status": 302,
		"forward_query_parameters": True,
	},
]
