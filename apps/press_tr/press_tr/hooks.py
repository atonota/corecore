app_name = "press_tr"
app_title = "Press TR"
app_publisher = "Platform"
app_description = "Keycloak identity integration for Press"
app_email = "noreply@example.test"
app_license = "AGPL-3.0"

# Apps
# ------------------

required_apps = ["press"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "press_tr",
# 		"logo": "/assets/press_tr/logo.png",
# 		"title": "Press TR",
# 		"route": "/press_tr",
# 		"has_permission": "press_tr.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/press_tr/css/press_tr.css"
# app_include_js = "/assets/press_tr/js/press_tr.js"

# include js, css files in header of web template
# web_include_css = "/assets/press_tr/css/press_tr.css"
# web_include_js = "/assets/press_tr/js/press_tr.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "press_tr/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "press_tr/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "press_tr.utils.jinja_methods",
# 	"filters": "press_tr.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "press_tr.install.before_install"
# AJA-421: the setup step opens the "Recovery Reviewer" role only when it is missing.
# The role is not a fixture: Frappe rewrites every fixture on each migrate (AJA-857).
# G-10: the read-only Invoice fields keep the Turkish lira rate of the invoice day.
after_install = [
	"press_tr.press_identity.recovery.ensure_reviewer_role",
	"press_tr.press_identity.operators.install_permissions",
	"press_tr.invoice_schema.sync_invoice_fields",
	"press_tr.invoice_schema.sync_billing_fields",
	"press_tr.pricing_schema.sync_pricing_fields",
	# CC-P218: the suspension and archival periods in "Press Settings".
	"press_tr.lifecycle_periods.sync_settings_fields",
	# CC-P358: the isolation tier of each "Site".
	"press_tr.isolation_tier.sync_site_fields",
	# CC-P349: the customer credit accounting classes in "Press Settings" and "Balance Transaction".
	"press_tr.press_billing.credit_accounting.sync_credit_accounting_fields",
]
# G-65: registration runs again after the operator creates both Marketplace App records.
# G-8: Frappe imports Press fixtures before after_migrate, so the cleanup runs on every migrate.
# Keep one list: a second after_migrate assignment would drop the steps above it.
after_migrate = [
	"press_tr.press_identity.recovery.ensure_reviewer_role",
	"press_tr.press_identity.operators.install_permissions",
	"press_tr.invoice_schema.sync_invoice_fields",
	"press_tr.invoice_schema.sync_billing_fields",
	"press_tr.pricing_schema.sync_pricing_fields",
	"press_tr.lifecycle_periods.sync_settings_fields",
	"press_tr.isolation_tier.sync_site_fields",
	"press_tr.press_billing.credit_accounting.sync_credit_accounting_fields",
	"press_tr.localization.register_localization",
	"press_tr.fixture_cleanup.disable_cloud_defaults",
]

# Uninstallation
# ------------

# before_uninstall = "press_tr.uninstall.before_uninstall"
# after_uninstall = "press_tr.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "press_tr.utils.before_app_install"
# after_app_install = "press_tr.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "press_tr.utils.before_app_uninstall"
# after_app_uninstall = "press_tr.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "press_tr.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "press_tr.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "press_tr.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["press_tr.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"press_tr.tasks.all"
# 	],
# 	"daily": [
# 		"press_tr.tasks.daily"
# 	],
# 	"hourly": [
# 		"press_tr.tasks.hourly"
# 	],
# 	"weekly": [
# 		"press_tr.tasks.weekly"
# 	],
# 	"monthly": [
# 		"press_tr.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "press_tr.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "press_tr.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "press_tr.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["press_tr.utils.before_request"]
# after_request = ["press_tr.utils.after_request"]

# Job Events
# ----------
# before_job = ["press_tr.utils.before_job"]
# after_job = ["press_tr.utils.after_job"]

# User Data Protection
# --------------------

# G-52: personal data download (Frappe) reads these records.
# press_identity/anonymization.py cleans them with its own steps.
# PTR Keycloak Session is left out: it holds live session ids, and anonymization deletes it.
# PTR MCP Call is left out: it is the service-account MCP audit log, not customer data.
user_data_fields = [
	{"doctype": "PTR Identity Link", "filter_by": "user"},
	{"doctype": "PTR Recovery Review", "filter_by": "identity_link.user", "redact_fields": ["review_note"]},
]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"press_tr.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

before_request = [
	"press_tr.ansible_bridge.activate",
	"press_tr.press_identity.request_policy.before_request",
	# CC-31: a share link of a closed company shows no record.
	"press_tr.press_identity.share_links.guard_share_link",
]
# CC-P218: a Press scheduled job reads its suspension and archival period from "Press Settings".
before_job = [
	"press_tr.ansible_bridge.activate",
	"press_tr.lifecycle_periods.before_job",
	# CC-P762: Press's archive job leaves the sites of a closing organization out.
	"press_tr.press_identity.organization_closure.before_job",
]

auth_hooks = [
	"press_tr.press_identity.service.authorize_identity_sync",
	"press_tr.press_identity.request_policy.enforce_guest_allowlist",
	"press_tr.press_identity.operators.guard_request",
	"press_tr.press_identity.financial_policy.guard_request",
	# CC-30: a session of a closed organization does not work.
	"press_tr.press_identity.organization_closure.guard_request",
]

before_login = "press_tr.press_identity.request_policy.block_native_login"
on_logout = "press_tr.press_identity.sessions.remove_mapping"
doc_events = {
	"Remote File": {"after_insert": "press_tr.press_identity.organization_closure.on_remote_file"},
	"Site Backup": {"on_update": "press_tr.press_identity.organization_closure.on_backup_update"},
	"Press Settings": {
		"validate": [
			"press_tr.lifecycle_periods.validate_settings",
			"press_tr.press_billing.credit_accounting.validate_credit_accounting_settings",
			# CC-P761: real tenant erasure stays off until its three parts work.
			"press_tr.press_identity.tenant_erasure.validate_real_erasure_setting",
		]
	},
	# CC-P349: every credit movement carries its accounting class from "Press Settings".
	"Balance Transaction": {
		"validate": "press_tr.press_billing.credit_accounting.classify_balance_transaction",
		"before_submit": "press_tr.press_billing.credit_accounting.classify_balance_transaction",
	},
	"User": {
		"on_update": "press_tr.press_identity.accounts.revoke_disabled_user_keys",
		# AJA-421: only Administrator gives or takes the Recovery Reviewer role.
		"validate": [
			"press_tr.press_identity.accounts.guard_reviewer_role",
			"press_tr.press_identity.operators.validate_user_roles",
		],
	},
	"Support Access": {
		"validate": "press_tr.support.service.validate_support_access",
		"on_update": "press_tr.support.service.audit_support_access",
	},
	# G-49: Press's own key format check never runs, so press_tr checks it on every Site save.
	# G-7: Press never calls Agent.complete_setup_wizard, so press_tr starts it once per new site.
	# CC-P189: a saved Active site, or a saved settings job, ends the company site setup request.
	"Site": {
		# CC-P358: a blank isolation tier is tier 1.
		"validate": [
			"press_tr.backup_keys.validate_site_keys",
			"press_tr.isolation_tier.validate_site_tier",
		],
		"on_update": [
			"press_tr.setup_wizard.start_setup_wizard",
			"press_tr.site_setup.settle_site_setup",
		],
	},
	"Agent Job": {
		"on_update": "press_tr.site_setup.settle_settings_job",
		# CC-P762: Press's suspended-site job and a manual archive leave a closing team's site alone.
		"before_insert": "press_tr.press_identity.organization_closure.guard_archive_job",
	},
	# G-10: an issued invoice keeps the Turkish lira rate of its day.
	# CC-P337: an invoice in another currency keeps the ECB rate of its day.
	# G-17: an issued invoice sends the ptr_invoice e-mail once.
	"Invoice": {
		"validate": ["press_tr.exchange_rates.set_invoice_rate", "press_tr.ecb_rates.set_invoice_ecb_rate"],
		"on_update": "press_tr.outbound_email.invoice.send_invoice_email",
		"on_change": "press_tr.gib_delivery.enqueue_invoice",
	},
	# G-10: a Turkish lira plan keeps a US dollar price for Press's own checks.
	"Site Plan": {
		"validate": ["press_tr.pricing.reject_price_edit", "press_tr.pricing.require_usd_equivalent"],
		"on_update": "press_tr.pricing.move_subscriptions_on_activation",
	},
	"Subscription": {"validate": "press_tr.pricing.reject_early_subscription"},
	# G-10: a new Turkish team opens in Turkish lira.
	"Address": {"validate": "press_tr.billing_address.validate_address"},
	# CC-P217 (G-25): its spending limit and budget alert are lira amounts turned into US dollars.
	"Team": {
		"before_insert": [
			"press_tr.pricing.set_team_currency",
			"press_tr.team_limits.set_new_team_limits",
		],
		"validate": "press_tr.team_limits.convert_budget_alert_threshold",
		# CC-P762: a withdrawal opens the team again and clears its closure.
		"on_update": "press_tr.press_identity.organization_closure.on_team_update",
	},
	# CC-05: a ready trial site gets its first admin, the owner of its company.
	"Product Trial Request": {"on_update": "press_tr.press_identity.accounts.on_trial_request_update"},
}
extend_doctype_class = {
	"Subscription": ["press_tr.renewal.SubscriptionPeriod"],
	"Scheduled Deploy Settings": ["press_tr.scheduled_deploy.ScheduledDeploySettingsPolicy"],
	"Account Request": ["press_tr.press_identity.accounts.AccountRequestPolicy"],
	# CC-P220: a trial site moves to a paid plan only with a stored card.
	"Site": ["press_tr.support.service.SiteSupportPolicy", "press_tr.trial_upgrade.TrialUpgradeCardPolicy"],
	"Site Plan": ["press_tr.pricing.SitePlanPricing"],
	# CC-P208 (G-20): a Turkish team's Turkish lira invoice gets VAT.
	# CC-P207 (G-20): an iyzico team's "Card" invoice is charged from its stored card.
	# CC-P336: Canadian and Australian GST lines, and US sales tax from a provider.
	"Invoice": [
		"press_tr.invoice_tax.InvoiceVat",
		"press_tr.sales_tax.InvoiceSalesTax",
		"press_tr.invoice_charge.InvoiceCardCharge",
		# The outermost step: no country is invoiced with a silent zero tax.
		"press_tr.country_tax.InvoiceCountryTaxCheck",
	],
}

override_whitelisted_methods = {
	# CC-P762: an account withdrawal must preserve independent site suspensions.
	"press.api.account.reactivate_account": "press_tr.press_identity.organization_closure.reactivate_account",
	"press.api.developer.marketplace.get_subscription_info": "press_tr.renewal.get_subscription_info",
	"press.api.site.get_site_plans": "press_tr.pricing.get_panel_plans",
	# White label B4 (AJA-5417): the customer's browser sees neutral names, not the app folder.
	# The edge opens only these names (deploy/compose/site.caddy.template, O-55).
	"account.sign_in": "press_tr.api.auth.get_login_url",
	"account.sign_in_complete": "press_tr.api.auth.keycloak_callback",
	"account.delete": "press_tr.api.account.request_deletion",
	"account.recover": "press_tr.api.account.request_recovery",
	# B4b (AJA-5545): the identity server and the payment provider send their notices to neutral
	# names too. The methods keep their rate limits and checks; only the address changes.
	"account.signed_out": "press_tr.api.keycloak_backchannel_logout",
	"email.feedback": "press_tr.outbound_email.feedback.receive",
	"billing.payment_notice": "press_tr.api.billing.iyzico_webhook",
	# CC-P357: Paddle sends its signed payment notice here.
	"billing.paddle_notice": "press_tr.api.billing.paddle_webhook",
	# CC-P344: YooKassa's signed payment notice comes here.
	"billing.yookassa_notice": "press_tr.api.billing.yookassa_webhook",
	# AJA-5545: the trial pages post to neutral names (G-79).
	"trial.request": "press_tr.api.trial.request_signup",
	"trial.start": "press_tr.api.trial.start",
	"team.invite": "press_tr.api.team.invite",
	# CC-08: the single-use team invitation link.
	"team.create_invitation": "press_tr.api.team.create_invitation",
	"team.accept_invitation": "press_tr.api.team.accept_invitation",
	# CC-32: a team admin lists the invitations and cancels a pending one.
	"team.list_invitations": "press_tr.api.team.list_invitations",
	"team.cancel_invitation": "press_tr.api.team.cancel_invitation",
	# CC-04: the panel opens a company site through a neutral name.
	"site_setup.request": "press_tr.api.site_setup.request_company_site",
	# CC-70: the panel shows the setup progress through a neutral name.
	"site_setup.progress": "press_tr.api.site_setup.company_site_progress",
	"account.closure_backup": "press_tr.press_identity.closure_download.get_backup_links",
	"subscription.stop_renewal": "press_tr.renewal.stop_renewal",
	# CC-P173: a team admin starts a plan payment and reads its status.
	"billing.start_plan_checkout": "press_tr.api.billing.start_plan_checkout",
	"billing.checkout_status": "press_tr.api.billing.get_checkout_status",
	# CC-P212: a team admin downloads the approved e-invoice PDF.
	"billing.invoice_pdf": "press_tr.api.billing.download_e_invoice_pdf",
	# CC-P206: a team admin lists and removes the team's stored cards.
	"billing.list_stored_cards": "press_tr.api.billing.list_stored_cards",
	"billing.delete_stored_card": "press_tr.api.billing.delete_stored_card",
	# CC-P209: a team admin reads the installment terms of a plan for a card prefix.
	"billing.installment_options": "press_tr.api.billing.get_installment_options",
	# CC-P290: a team admin reads the open payment methods of a market.
	"billing.payment_methods": "press_tr.api.billing.list_payment_methods",
	# CW-P40: a team owner lists the open support requests of the own teams.
	"support.list_access": "press_tr.api.support_requests.list_open_requests",
	# CW-P47: the panel band reads the service announcements.
	"service.announcements": "press_tr.api.announcements.list_service_announcements",
}

# G-10: Frappe's own scheduler fetches the US dollar rate once a day. No system cron is used.
scheduler_events = {"daily": ["press_tr.exchange_rates.update_rate"]}

ai_write_closed_doctypes = [
	"PTR Bank Transfer",
	"PTR Deletion History",
	"PTR Identity Link",
	"PTR Keycloak Session",
	"PTR Exchange Rate",
	"PTR ECB Rate",
	"PTR Revenue Line",
	"PTR Iyzico Payment Record",
	"PTR Iyzico Stored Card",
	"PTR Iyzico Refund",
	"PTR Iyzico Webhook Log",
	"PTR Email Suppression",
	"PTR Team Invitation",
	"PTR MCP Call",
	"PTR Site Setup Request",
	"PTR Status Announcement",
	"PTR Subscription Period",
	"PTR Withholding Certificate",
]

fixtures = [
	{
		# AJA-2854: every tenant key the customer must not write is listed here with internal: 1.
		"dt": "Site Config Key",
		"filters": [
			[
				"key",
				"in",
				[
					"ai_agent_audience",
					"atonota_verification_secret",
					"backup_encryption_key",
					"encryption_key",
					"host_name",
					"identity_brand_name",
					"identity_console_url",
					"identity_keycloak_only",
					"identity_oidc_extra_hosts",
					"identity_oidc_issuer",
					"identity_service_azp",
					"keycloak_client_id",
					"keycloak_client_secret",
					"keycloak_internal_url",
					"keycloak_organization_id",
					"keycloak_public_url",
					"keycloak_realm",
					"keycloak_service_client_id",
					"keycloak_service_client_secret",
					"kimlik_deletion_hmac_key",
					"kimlik_mobil_azp",
					"mail_password",
					"mcp_oauth_client_ids",
					"mcp_oauth_enabled",
					"mcp_oauth_introspection_secret",
					"mcp_oauth_resource",
					"mobile_allow_development_http",
					"mobile_cursor_key",
					"mobile_disabled_commands",
					"mobile_identity_sync_url",
					"model_gateway_endpoints",
					"model_gateway_user_requests_per_minute",
					"panel_manifest_path",
					"plan_limit",
					"platform_company_closing",
					"platform_company_keep_suspended",
					"platform_company_status",
					"platform_company_withdraw_until",
					"platform_panel_url",
					"server_script_enabled",
					"shell_mobile_doctypes",
					"shell_navigation_hosts",
					"shell_restricted_doctypes",
					"shell_restricted_fields",
				],
			],
		],
	},
]

# G-17 and G-47 (AJA-103, O-69): checked delivery and Turkish subjects for outgoing e-mail.
notification_email_blocked = "press_tr.outbound_email.hooks.is_blocked"
override_email_send = "press_tr.outbound_email.hooks.send_queued"
make_email_body_message = "press_tr.outbound_email.hooks.localize_subject"
# G-17: the e-mail templates check their own data and links, because Press renders them directly.
jinja = {"methods": ["press_tr.outbound_email.template_methods"]}
