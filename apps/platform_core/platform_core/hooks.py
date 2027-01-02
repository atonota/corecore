app_name = "platform_core"
app_title = "Platform Core"
app_publisher = "Platform"
app_description = "Platform backend modules"
app_email = "noreply@example.test"
app_license = "mit"

# Identity: Keycloak sign-in, service tokens and the local sign-in gate (identity/README.md).
# Other tasks append to the same list keys; do not replace them.
before_login = ["platform_core.identity.login_policy.before_login"]
before_request = [
	# G-40: refuse System Console and test endpoints first, unless the site opts in.
	"platform_core.development_access.guard_development_endpoints",
	# G-149: start the Server-Timing clock right after the G-40 guard, before the other hooks.
	"platform_core.observability.server_timing.start_request_timer",
	# CC-68: fix the site from the registered domain table before any hook reads site data.
	# No fallback to the first site. Only the G-40 refusal and the clock run earlier.
	"platform_core.net.site_routing.pin_request_site",
	# CC-P196: keep the edge's X-Request-Id for logs, error tracking and outbound calls.
	"platform_core.observability.request_id.remember_request_id",
	# D-19: a closed language never reaches the texts, formats or errors of the later hooks.
	"platform_core.request_language.keep_open_language",
	"platform_core.identity.login_policy.before_request",
	"platform_core.identity.session_policy.before_request",
	"platform_core.shell.native_metadata.guard_website_rpc_before_request",
	# CC-53: a direct call into a closed module is refused before Frappe runs it.
	"platform_core.shell.app_modules.guard_closed_module_request",
	# CC-P395: Builder's assistant stays closed until its model call shows in the gateway ledger.
	"platform_core.ai.builder_assistant_api.guard_bob_requests",
	# G-53: users without the Platform Operator role go from /app and /desk to the panel.
	"platform_core.config.desk_policy.before_request",
	# CC-P215: a linked user who has not accepted the current terms gets 403 on the panel and the API.
	"platform_core.identity.terms_acceptance.check_request",
	# G-146: Frappe paths that fetch a user-supplied address use the shared guard.
	"platform_core.net.frappe_egress.install",
	# G-51: the PDF renderer loads no outside address and no local file.
	"platform_core.net.pdf_guard.install",
	# CC-P277: regional paper size and lang/dir on the PDF document root.
	"platform_core.config.pdf_locale.install",
	# CC-P231: a background job that a support session starts keeps that session.
	"platform_core.identity.support_jobs.install",
]
on_session_creation = ["platform_core.identity.session_policy.on_session_creation"]
on_logout = ["platform_core.identity.session_policy.on_logout"]
# Keep the idle clock across site cache clears. Frappe matches prefixes.
persistent_cache_keys = [
	"kimlik_activity:",
	"kimlik_kc_check:",
	"kimlik_kc_closed:",
	"kimlik_kc_refresh:",
	"kimlik_kc_refresh_lock:",
	"plt_support_approval:",
	"plt_support_impersonation:",
	"plt_support_open:record:",
]
# Keep a single list assignment. Credential hooks must precede the metadata guard (platform-core-kabuk).
auth_hooks = [
	"platform_core.access.service_keys.authenticate_request",
	"platform_core.identity.service_token.validate",
	"platform_core.ai.agent_token.authenticate_request",
	"platform_core.ai.oauth.authenticate_request",
	# CC-P762: after every credential hook, a token of a suspended or closed company is refused.
	"platform_core.identity.session_policy.refuse_token_of_inactive_company",
	# D-19: the language check again, after a credential hook named the user.
	"platform_core.request_language.keep_open_language",
	# G-18 (O-65): after every credential hook, recheck the support user's consent on Press.
	"platform_core.identity.support_session.check_request",
	# CW-P42: verify the support session that a customer write names, before any endpoint runs.
	"platform_core.identity.support_link.check_request",
	# CC-176: a listed service account runs only the allowlisted operations of its own site.
	"platform_core.access.service_scope.check_request",
	# CC-P439: a user without an active membership reaches no Raven entry, with a token too.
	"platform_core.access.raven_access.guard_request",
	# CC-P400: Frappe Assistant Core's own HTTP entries stay closed. External apps use the core's MCP endpoint.
	"platform_core.ai.assistant_core_adapter.guard_request",
	# CC-P434: an Insights request that carries written SQL is refused, with a token too.
	"platform_core.access.insights_access.guard_request",
	"platform_core.shell.native_metadata.guard_native_metadata",
	# G-53: the Desk check again, after API keys and OAuth tokens named the user.
	# CC-P215: the terms gate again, after API keys and OAuth tokens named the user.
	# The G-53 Desk check stays near the end, because only the guest probe may follow it.
	"platform_core.identity.terms_acceptance.check_request",
	"platform_core.config.desk_policy.after_auth",
	# White label (AJA-5427): a guest who comes through the edge gets no answer from the probe.
	"platform_core.config.guest_probe.after_auth",
]
# AU-19: local sign-in functions are replaced by gated wrappers (identity/login_policy.py).
override_whitelisted_methods = {
	"frappe.core.doctype.user.user.reset_password": "platform_core.identity.login_policy.reset_password",
	"frappe.core.doctype.user.user.update_password": "platform_core.identity.login_policy.update_password",
	"frappe.core.doctype.user.user.sign_up": "platform_core.identity.login_policy.sign_up",
	"frappe.www.login.send_login_link": "platform_core.identity.login_policy.send_login_link",
	"frappe.www.login.login_via_key": "platform_core.identity.login_policy.login_via_key",
	"frappe.www.login.login_via_token": "platform_core.identity.login_policy.login_via_token",
	"frappe.integrations.oauth2_logins.login_via_google": "platform_core.identity.login_policy.login_via_google",
	"frappe.integrations.oauth2_logins.login_via_github": "platform_core.identity.login_policy.login_via_github",
	"frappe.integrations.oauth2_logins.login_via_facebook": "platform_core.identity.login_policy.login_via_facebook",
	"frappe.integrations.oauth2_logins.login_via_frappe": "platform_core.identity.login_policy.login_via_frappe",
	"frappe.integrations.oauth2_logins.login_via_office365": "platform_core.identity.login_policy.login_via_office365",
	"frappe.integrations.oauth2_logins.login_via_salesforce": "platform_core.identity.login_policy.login_via_salesforce",
	"frappe.integrations.oauth2_logins.login_via_fairlogin": "platform_core.identity.login_policy.login_via_fairlogin",
	"frappe.integrations.oauth2_logins.login_via_keycloak": "platform_core.identity.login_policy.login_via_keycloak",
	"frappe.integrations.oauth2_logins.custom": "platform_core.identity.login_policy.custom",
	"frappe.integrations.doctype.ldap_settings.ldap_settings.login": "platform_core.identity.login_policy.ldap_login",
	# Access rule engine: on a document type with Access Rules every custom link search is refused.
	# There is no allow-list.
	"frappe.desk.search.search_link": "platform_core.access.link_search.search_link",
	"frappe.desk.search.search_widget": "platform_core.access.link_search.search_widget",
	# Link validation hands a search function from the request to the same search.
	"frappe.client.validate_link_and_fetch": "platform_core.access.link_search.validate_link_and_fetch",
	# The realtime room check. The list room is closed to a user whom an access rule narrows (G-121).
	"frappe.realtime.has_permission": "platform_core.access.realtime.has_permission",
	# White label B4 (AJA-5417): the browser sees neutral names for the sign-in start and return.
	"sign_in.start": "platform_core.api.auth.start_login",
	"sign_in.complete": "platform_core.api.auth.keycloak_callback",
	# CC-191: a member marks only their own notification as read.
	"frappe.desk.doctype.notification_log.notification_log.mark_as_read": "platform_core.notification_inbox.mark_as_read",
	# CC-P244: "mark all as read" marks only the signed-in member's rows and returns the new count.
	"frappe.desk.doctype.notification_log.notification_log.mark_all_as_read": "platform_core.notification_inbox.mark_all_as_read",
	# CC-P231: impersonation opens only inside an active scoped support session with target user consent.
	"frappe.core.doctype.user.user.impersonate": "platform_core.api.auth.impersonate",
}

# Identity: Frappe idle timeout of 1 hour (O-25, identity/session_policy.py).
# Mobile sync tables must exist before the sequence row is created.
# The access rule engine switches off Auto Email Reports on governed data in the same two hooks.
# The AI access layer turns off Frappe's built-in MCP endpoint.
# CC-55: a module that does not support this core version is refused before the install writes.
# CC-P406: a module that does not support this SDK version is refused right after the core check.
# CC-67: a module name or version that is not on the organisation's approved list is refused there too.
before_app_install = [
	"platform_core.shell.core_compatibility.refuse_incompatible_install",
	"platform_core.sdk.compatibility.refuse_incompatible_sdk",
	"platform_core.shell.approved_extensions.refuse_unapproved_install",
]

# CC-P475: a module removal deletes its records only after a separate deletion approval.
# CC-P600: detach links only after the data loss check has allowed the removal.
before_app_uninstall = [
	"platform_core.shell.module_data_deletion.refuse_unapproved_removal",
	"platform_core.party_reference.before_app_uninstall",
]

# CC-P439, CC-P434: the "Raven User" and Insights roles get no Desk access; Raven's model calls stay off.
# CC-P399: the record link fields of the Suite Writer document, once Suite is on the site.
# CC-P399: Suite Sheets' own model calls stay off; model calls go through the model gateway.
# CC-P400: every Frappe Assistant Core tool outside the read gate is switched off.
after_app_install = [
	"platform_core.setup.support.ensure_fields",
	"platform_core.access.raven_access.apply_settings",
	"platform_core.setup.writer_fields.ensure_record_fields",
	"platform_core.setup.suite_model.close_model_calls",
	"platform_core.ai.assistant_core_adapter.apply_settings",
	"platform_core.access.insights_access.apply_settings",
]

after_install = [
	"platform_core.setup.support.ensure_fields",
	"platform_core.identity.session_policy.apply",
	"platform_core.mobile.store.seed_sequence",
	"platform_core.access.reports.switch_off_governed_auto_email_reports",
	"platform_core.ai.setup.disable_builtin_mcp",
	# G-62, G-168, G-169, G-170: the panel roles and profiles, only the missing ones (AJA-899).
	"platform_core.setup.panel_roles.ensure",
	# G-62: the permission rows of the "Tenant Admin" role.
	"platform_core.access.tenant_admin.ensure_permissions",
	# G-53: Desk notices off, the panel is the home page.
	"platform_core.config.desk_policy.apply",
	# G-64: change tracking on the types that installed apps list in `audited_doctypes` (AJA-3164).
	"platform_core.setup.audited_doctypes.ensure",
	# G-132: the surrogate ID field of User, Contact and Employee, and the missing values.
	"platform_core.record_identity.ensure",
	# G-97: initial single records and Tenant Admin permissions for PLT Tenant Settings and PLT Tenant Branding.
	"platform_core.shell.tenant_settings_setup.ensure",
	# CC-165: an app without a plan gets its one free plan. A paid plan stays.
	"platform_core.subscription.assign_free_plan",
	# CC-P338: version 1 of the sub-processor list, only when no list is published.
	"platform_core.privacy.data_protection.ensure_first_list",
	# CC-P340: seed the initial dated reseller commission rate when none exists yet.
	"platform_core.reseller.commissions.ensure_commission_rates",
	# CC-P334: the market languages and their regional formats. Closes the other languages once.
	"platform_core.config.market_languages.ensure",
]
# G-146: a webhook that a patch fires during migrate runs inline and uses the shared guard.
# CC-67: a new module version that is not approved stops the migration, the current version stays.
# CC-P719: refuse upgrades with field type conflicts and restore tenant customizations after migrate.
before_migrate = [
	"platform_core.net.frappe_egress.install",
	"platform_core.shell.approved_extensions.keep_approved_versions",
	"platform_core.access.tenant_customizations.guard_upgrade_customizations",
]
after_migrate = [
	"platform_core.setup.support.ensure_fields",
	"platform_core.identity.session_policy.apply",
	"platform_core.mobile.store.seed_sequence",
	"platform_core.access.reports.switch_off_governed_auto_email_reports",
	"platform_core.ai.setup.disable_builtin_mcp",
	"platform_core.config.turkey_setup.apply",
	"platform_core.config.market_languages.ensure",
	"platform_core.setup.panel_roles.ensure",
	"platform_core.access.tenant_admin.ensure_permissions",
	"platform_core.config.desk_policy.apply",
	"platform_core.setup.audited_doctypes.ensure",
	"platform_core.record_identity.ensure",
	"platform_core.shell.tenant_settings_setup.ensure",
	# G-51: Print Settings use the Chrome engine; at most two PDFs render at once.
	"platform_core.config.pdf_settings.apply",
	"platform_core.privacy.data_protection.ensure_first_list",
	"platform_core.reseller.commissions.ensure_commission_rates",
	"platform_core.access.raven_access.apply_settings",
	"platform_core.setup.writer_fields.ensure_record_fields",
	"platform_core.setup.suite_model.close_model_calls",
	"platform_core.ai.assistant_core_adapter.apply_settings",
	"platform_core.access.insights_access.apply_settings",
	"platform_core.access.tenant_customizations.restore_upgrade_customizations",
	# CC-P409: module approval declarations become Frappe Workflows.
	"platform_core.sdk.approval.install_workflows",
]

# G-41: the setup wizard overwrites some defaults, so the Türkiye defaults run after it.
setup_wizard_complete = ["platform_core.config.turkey_setup.apply"]

# The panel roles and profiles are not fixtures: Frappe rewrites every fixture on each migrate,
# and a Role Profile write leaves a lock (AJA-857). `platform_core.setup.panel_roles` opens them.
# CC-P323: only the legal hold manager places or releases a legal hold.
fixtures = [
	{
		"dt": "Role",
		"filters": [["name", "in", ["PLT AI Manager", "PLT Support Session", "PLT Legal Hold Manager"]]],
	},
	{"dt": "Custom DocPerm", "filters": [["parent", "=", "User"], ["role", "=", "PLT Support Session"]]},
]

# Access Rules change only through the engine's own AI tools, not the generic write tools (O-28).
# O-28: the identity link changes only through the identity endpoints, never through generic AI writes.
ai_write_closed_doctypes = [
	"PLT Identity Link",
	# CC-P323: a legal hold changes only through the legal hold manager's endpoints.
	"PLT Legal Hold",
	"PLT Identity Deletion",
	"PLT AI API",
	"PLT AI Account",
	"PLT Mobile Revoked Session",
	"PLT Mobile Installation",
	"PLT Mobile Account State",
	"PLT Access Rule",
	# G-164: verification notices and cases change only through the signed provider notice and its queue job.
	"PLT Verification Notice",
	"PLT Verification Case",
	# G-156: file jobs and their chunks change only through the large file queue steps.
	"PLT AI File Job",
	"PLT AI File Chunk",
	# G-169: only the Platform Operator changes reseller links, never a generic AI write.
	"PLT Reseller Customer Link",
	"PLT Reseller Customer Request",
	"PLT Reseller Commission Rate",
	"PLT Reseller Commission Entry",
	# G-131: record links and access requests change only through the access service.
	"PLT Record Link",
	"PLT Record Access Request",
	# CC-36: the role history is written only by the User save event.
	"PLT Role Change",
	# CC-69: a company address is written only by the reserve_company_address endpoint.
	"PLT Company Address",
	# G-97: the customization types change only through the panel's guarded paths.
	"Custom Field",
	"Property Setter",
	"Workspace",
	# AJA-2633: the site's layer of a standard workspace changes only through the layout endpoints.
	"Custom Workspace",
	# G-97: tenant settings sync to System Settings and branding holds CSS and logo tokens.
	"PLT Tenant Settings",
	"PLT Tenant Branding",
	# AJA-5886: the Panel path switch of a SaaS owner changes only by a System Manager in the desk.
	"PLT SaaS Connection",
	# CC-P175: issued invoices and refund ledgers are immutable records written only by the billing services.
	"PLT Tax Invoice",
	"PLT Tax Refund",
	"PLT Subscription Refund",
	# CC-P179: quota counters change only through the locked reservation in quota_counter.
	"PLT Quota Counter",
	# CC-P359: a payment start record is written once by platform_core.api.billing.start_payment.
	"PLT Payment Start",
	# CC-P216: a consent record changes only through the consent endpoints, which write the audit history.
	"PLT Consent Preference",
	# CC-P229: support session audit records are immutable and written only by support_session.
	"PLT Support Session",
	# CC-P241: subscriptions and undelivered notifications change only through the webhook endpoints and jobs.
	"PLT Event Subscription",
	"PLT Undelivered Event",
	# CC-P419: module payments change only through platform_core.sdk.payments and its provider.
	"PLT Module Payment",
	# CC-P362: browser web push subscriptions change only through the web_push endpoints and delivery pruning.
	"PLT Web Push Subscription",
	# CC-P325: age classifications and verified guardian consents change only through parental_consent.
	"PLT Age Consent Status",
	"PLT Parental Consent",
	# CC-P329: a country review is opened only by the purchase check in country_check.
	"PLT Country Review",
	# CC-P433: delivery results are written only by the notification channels.
	"PLT Notification Delivery",
	"PLT Party Organization",
]
# Personal fields of this app for the data download and account deletion (docs/contracts.md section 7,
# identity/anonymization_scope.py).
# G-56: the AI action log keeps its decision record; the network address and client text of the person are cleared.
# G-70: a saved list view keeps the label, search text and filter value the user typed.
user_data_fields = [
	{"doctype": "PLT Discovery State", "filter_by": "user"},
	{"doctype": "PLT Notification Delivery", "filter_by": "recipient"},  # CC-P433
	{
		"doctype": "PLT AI Action Log",
		"filter_by": "user",
		"redact_fields": ["ip", "client_info"],
		"clear_fields": ["ip", "client_info"],
	},
	{
		"doctype": "PLT Saved List View",
		"filter_by": "user",
		"redact_fields": ["label", "search", "filter_value"],
		"clear_fields": ["search", "filter_value"],
	},
	# G-97 KVKK (AJA-2493): Frappe's personal data download reads the same list.
	# Entries without redact_fields only replace the user's e-mail and full name in deletion.
	# dev/tests/test_platform_user_data_fields.py names the records left out and why.
	{"doctype": "PLT Tour Progress", "filter_by": "user"},
	{"doctype": "PLT Terms Acceptance", "filter_by": "user"},
	{"doctype": "PLT Role Change", "filter_by": "member", "redact_fields": ["changed_by"]},
	{"doctype": "PLT Organization Membership", "filter_by": "user"},
	{"doctype": "PLT Identity Link", "filter_by": "user"},
	{"doctype": "PLT Mobile Account State", "filter_by": "account"},
	{"doctype": "PLT AI Usage Log", "filter_by": "user"},
	# CC-P216: the consent record of a signed-in user. A visitor's record has no user.
	{"doctype": "PLT Consent Preference", "filter_by": "user"},
	# CC-P312: the translation reports a user wrote.
	{"doctype": "PLT Translation Report", "filter_by": "reported_by"},
	{
		"doctype": "PLT Age Consent Status",
		"filter_by": "user",
		"redact_fields": ["pending_guardian_email"],
		"clear_fields": ["pending_guardian_email"],
	},
	{"doctype": "PLT Parental Consent", "filter_by": "user", "redact_fields": ["guardian_email"]},
]
# CC-P439, CC-P434: checks that allow a Website User more methods. Each gets the resolved method and returns a bool.
website_user_method_checks = [
	"platform_core.access.raven_access.method_allowed",
	"platform_core.access.insights_access.method_allowed",
]
# Website User method allow list (docs/sozlesmeler.md). Identity adds only the method a portal user calls.
website_user_allowed_methods = [
	"platform_core.api.auth.logout",
	"platform_core.api.auth.get_csrf_token",
	# CC-P215: a panel account reads and accepts the current terms. The subject comes from the session.
	"platform_core.identity.terms_acceptance.current_terms",
	"platform_core.identity.terms_acceptance.accept_terms",
	# CC-P338: public data protection rule and sub-processor list; they name no person and never write.
	"platform_core.api.data_protection.country_rule",
	"platform_core.api.data_protection.subprocessors",
	# `atonota_login` reads (AJA-459). The server takes the person from the session, never from the request.
	"platform_core.api.auth.list_login_providers",
	"platform_core.api.auth.list_linked_accounts",
	# AJA-473: the link flow returns to the callback while the panel session is open. Guests may call it anyway.
	"platform_core.api.auth.start_link",
	"platform_core.api.auth.keycloak_callback",
	"platform_core.api.auth.unlink_account",
	# CC-P231: a signed-in member grants and withdraws explicit impersonation consent for own account only.
	"platform_core.api.auth.grant_impersonation_consent",
	"platform_core.api.auth.revoke_impersonation_consent",
	# Decision 0046: the “Identity” section. The service checks the role, the session person and the organization.
	"platform_core.api.identity_console.list_organizations",
	"platform_core.api.identity_console.create_organization",
	"platform_core.api.identity_console.list_applications",
	"platform_core.api.identity_console.get_application",
	"platform_core.api.identity_console.register_application",
	"platform_core.api.identity_console.add_return_address",
	"platform_core.api.identity_console.list_invitations",
	"platform_core.api.identity_console.invite_member",
	"platform_core.api.identity_console.get_usage",
	"platform_core.api.shell.get_bootstrap",
	# CC-P272: the reply holds only a language and region suggestion built from request headers.
	"platform_core.api.locale.suggest_locale",
	# CC-P445: the reply holds only published guest Wiki pages. The search text is not stored.
	"platform_core.api.articles.search_public_articles",
	# G-130 and G-131: the services check the session user against the target record.
	"platform_core.api.shell.record_preview_image",
	# CC-P623 (PUBLIC-06): signed time-limited draft and snapshot page previews isolated from live pages.
	"platform_core.api.shell.create_page_preview_link",
	"platform_core.api.shell.open_page_preview",
	# CC-P618 (PUBLIC-01): public published page projection and authenticated source summary.
	"platform_core.api.shell.get_public_page",
	"platform_core.api.shell.get_public_page_source",
	"platform_core.activity_feed.list_events",
	"platform_core.api.access.create_record_link",
	"platform_core.api.access.open_record_link",
	"platform_core.api.access.revoke_record_link",
	"platform_core.api.access.request_record_access",
	# CC-189: the service checks the session user against the record of the file on every read.
	"platform_core.api.access.create_file_download_link",
	"platform_core.api.access.download_file",
	# CC-P320: only a user who may read the stored file and its attached record verifies its signature.
	"platform_core.api.signature_verification.verify_file_signature",
	"platform_core.subscription.feature_decision",
	# CC-40: only an authorized member of the site's company downloads that company's own invoice.
	"platform_core.api.invoices.download_invoice",
	# CC-P359: the panel reads team billing data through these. They call Press with the site identity.
	"platform_core.api.billing.list_plans",
	"platform_core.api.billing.start_payment",
	"platform_core.api.billing.list_invoices",
	"platform_core.api.billing.download_invoice_pdf",
	"platform_core.api.billing.list_payment_methods",
	"platform_core.api.billing.get_credit",
	# CC-P234, CC-P315: active company members open routed tickets, reply, attach verified chunks and edit by version.
	"platform_core.api.support.create_ticket",
	# CC-P233: active company members list their readable company tickets on this site.
	"platform_core.api.support.list_tickets",
	"platform_core.api.support.get_ticket",
	"platform_core.api.support.add_reply",
	"platform_core.api.support.upload_attachment_chunk",
	"platform_core.api.support.update_ticket",
	# CC-P354: a panel account uploads a file. Only a clean virus scan saves it (G-48).
	"platform_core.api.panel_upload.upload_scanned_file",
	# CC-P246: the report run asks the GuardedReport gate. The PDF checks the record and the print format.
	"platform_core.api.reports.run_report",
	"platform_core.api.reports.download_pdf",
	# CC-P265: a signed-in member of the site's company reads the billing address form format by country.
	"platform_core.api.billing.get_address_format",
	# CC-39: a move to a smaller plan is refused while the active members exceed its limit.
	"platform_core.subscription.select_plan",
	"platform_core.api.app_modules.get_manifest",
	# CC-P360: the panel's application store reads the Press catalog, plans and install preview/confirm.
	"platform_core.api.app_modules.list_marketplace_apps",
	"platform_core.api.app_modules.get_marketplace_app_plans",
	"platform_core.api.app_modules.install_marketplace_app",
	# CC-53: module calls are refused while the module is closed. Closing a module is for the System Manager.
	"platform_core.api.app_modules.call",
	# CC-P779: the panel's action menu part; the server checks membership, role and record again.
	"platform_core.api.app_modules.run_extension_action",
	"platform_core.api.collection.group_summary",
	# G-70: the list export keeps record rules and never writes hidden or password fields.
	"platform_core.api.collection.export_list",
	# O-85: one list page holds at most 20 rows; a child table is read within one readable parent.
	"platform_core.api.collection.list_records",
	# CC-P411: module views open only with existing fields the user may read.
	"platform_core.api.collection.list_views",
	# CC-34: a form saves only at the latest version. The record lock checks the write right first.
	"platform_core.api.collection.save_record",
	# CC-P380: a draft is submitted and a submitted document cancelled only at the opened version.
	"platform_core.api.collection.submit_record",
	"platform_core.api.collection.cancel_record",
	# CC-82: a child table order names every row once. The record lock checks the write right first.
	"platform_core.api.collection.reorder_rows",
	"platform_core.api.meta.get_doctype",
	# CC-78: the shared schema reuses the same DocType and field permission check.
	"platform_core.api.meta.get_schema",
	# CC-79: the required field check reuses the same DocType and field permission check and saves nothing.
	"platform_core.api.meta.validate_required",
	# CC-80: the number limit check reuses the same check and never writes the value.
	"platform_core.api.meta.check_number",
	# CC-84: read-only calculations reuse the same DocType and field permission check and save nothing.
	"platform_core.api.meta.calculate",
	# G-138: field help reuses the shell metadata check. The coverage report is for the System Manager.
	"platform_core.api.help.get_field_help",
	"platform_core.api.help.get_component_help",
	"platform_core.api.help.get_route_help",
	# CC-P314: release notes are the same for every signed-in user and change no record.
	"platform_core.api.help.get_release_notes",
	# CC-P312: each signed-in user writes only the own translation report. Scoring is for reviewers.
	"platform_core.api.help.report_translation",
	# G-139: each user reads and writes only their own tour progress.
	"platform_core.api.tour.get_tour_progress",
	"platform_core.api.tour.save_tour_progress",
	# G-97 KVKK (AJA-2493): each user asks only for a copy of their own personal data.
	"platform_core.api.privacy.request_personal_data",
	# CC-P325: digital consent age classification and guardian e-mail confirmation.
	"platform_core.api.privacy.submit_age_consent",
	"platform_core.api.privacy.get_parental_consent_status",
	"platform_core.api.privacy.confirm_parental_consent",
	# CC-P245 (G-99): each user reads and changes only their own profile and notification settings.
	"platform_core.api.profile.get_my_profile",
	"platform_core.api.profile.update_my_profile",
	"platform_core.api.profile.get_my_notification_settings",
	"platform_core.api.profile.update_my_notification_settings",
	# CC-P362: each user reads, stores and removes only their own browser web push subscriptions.
	"platform_core.api.web_push.get_web_push_status",
	"platform_core.api.web_push.save_web_push_subscription",
	"platform_core.api.web_push.delete_web_push_subscription",
	# G-140: each user reads and dismisses only their own suggestions. The report is for the System Manager.
	"platform_core.api.discovery.list_suggestions",
	"platform_core.api.discovery.dismiss_suggestion",
	# G-70: each user reads and changes only their own saved list views.
	"platform_core.api.list_view.get_saved_views",
	"platform_core.api.list_view.save_saved_view",
	# G-132: the panel resolves a surrogate ID. The endpoint checks the read permission on the record.
	"platform_core.api.record_identity.resolve_record",
	# CC-P216: each person saves, reads and withdraws only the own measurement consent.
	"platform_core.identity.consent_preferences.save_preferences",
	"platform_core.identity.consent_preferences.get_preferences",
	"platform_core.identity.consent_preferences.withdraw_consent",
	"platform_core.identity.consent_preferences.measure",
	"frappe.auth.get_logged_user",
	"logout",
	"frappe.desk.search.search_link",
	# AI access layer: an end user talks to the layer and decides on their own proposals.
	# `purge_logs` and `set_specialist_enabled` are for the System Manager role and stay off this list.
	"platform_core.api.ai.mcp",
	"platform_core.api.ai.mcp_resource_metadata",
	"platform_core.api.ai.issue_agent_token",
	# CC-P364: the end user talks to the conductor, the single AI assistant.
	"platform_core.api.ai.ask_conductor",
	# CC-P393: a panel account sees, corrects and deletes its own conductor memory.
	"platform_core.api.ai.manage_memory",
	# CC-P399: a panel account opens, drafts and applies a Writer document; each checks its own rights.
	"platform_core.ai.writer_assistant_api.open_document",
	"platform_core.ai.writer_assistant_api.draft_document",
	"platform_core.ai.writer_assistant_api.apply_draft",
	"platform_core.api.ai.list_proposals",
	"platform_core.api.ai.list_second_approvals",
	"platform_core.api.ai.get_proposal",
	"platform_core.api.ai.approve_proposal",
	"platform_core.api.ai.reject_proposal",
	"platform_core.api.ai.resolve_proposal",
	"platform_core.api.ai.propose_revert",
	"platform_core.api.mobile.v1_activity",
	"platform_core.api.mobile.v1_language_pack",
	"platform_core.api.mobile.v1_list_installations",
	"platform_core.api.mobile.v1_pull",
	"platform_core.api.mobile.v1_push",
	"platform_core.api.mobile.v1_register",
	"platform_core.api.mobile.v1_revoke",
	"platform_core.api.mobile.v1_revoke_installation",
	"platform_core.api.mobile_pwa.v1_activity",
	"platform_core.api.mobile_pwa.v1_list_installations",
	"platform_core.api.mobile_pwa.v1_pull",
	"platform_core.api.mobile_pwa.v1_push",
	"platform_core.api.mobile_pwa.v1_register",
	"platform_core.api.mobile_pwa.v1_revoke",
	"platform_core.api.mobile_pwa.v1_revoke_installation",
	# The user's own rule scopes.
	"platform_core.api.access.get_access_summary",
	# G-62: the endpoint itself refuses a Website User without the “Tenant Admin” role.
	# Rule detail goes only to a System Manager.
	"platform_core.api.access.explain_permission",
	# G-62: the role permission rows. The endpoints refuse everyone but the two manager roles.
	"platform_core.api.access.list_role_permissions",
	"platform_core.api.access.set_role_permission",
	"platform_core.api.access.remove_role_permission",
	# G-98: the panel's user management. The endpoints refuse everyone but the two manager roles.
	"platform_core.api.access.list_permission_logs",
	"platform_core.api.access.create_api_key",
	"platform_core.api.access.list_api_keys",
	"platform_core.api.access.revoke_api_key",
	# G-64: the panel's AI action log. The endpoint refuses everyone but the two manager roles.
	"platform_core.api.access.list_ai_action_logs",
	# CC-P228: the panel's audit records and their CSV export. The endpoints refuse everyone but the two manager roles.
	"platform_core.api.access.list_audit_records",
	"platform_core.api.access.export_audit_records",
	# CC-P361: the operator's access audit report. The endpoint refuses everyone but an approved support operator.
	"platform_core.api.access.list_operator_audit_records",
	# CC-P361: the company administrator allows and takes back that report. The endpoints refuse everyone else.
	"platform_core.api.support_consent.allow_operator_audit_report",
	"platform_core.api.support_consent.list_operator_audit_report_approvals",
	"platform_core.api.support_consent.revoke_operator_audit_report",
	# CC-P433: notification delivery results. The endpoint refuses everyone but the two manager roles.
	"platform_core.api.notification_deliveries.list_notification_deliveries",
	"platform_core.api.identity.set_user_role_profiles",
	"platform_core.api.identity.get_user_role_profiles",
	"platform_core.api.identity.invite_user",
	# CC-72: the member switches company. The server reads the membership of this site's company again.
	"platform_core.api.identity.switch_company",
	# CC-74: the company administrator proves and binds a custom domain. The endpoints refuse other roles.
	"platform_core.api.domains.request_domain_verification",
	"platform_core.api.domains.confirm_domain_verification",
	# `atonota_login` action decisions (G-161, G-166). The server collects the evidence; roles are not read.
	"platform_core.api.atonota_login.evaluate",
	"platform_core.api.atonota_login.open_paid_plan",
	# G-169, G-170: the reseller endpoints. `approve_customer_request` is for the Desk operator.
	"platform_core.api.reseller.list_customers",
	"platform_core.api.reseller.customer_status",
	"platform_core.api.reseller.request_customer",
	"platform_core.api.reseller.list_commissions",
	# G-97: field labels and hidden flags. The endpoints refuse everyone but the two manager roles.
	"platform_core.api.customization.list_field_properties",
	"platform_core.api.customization.set_field_property",
	"platform_core.api.customization.remove_field_property",
	# AJA-2633: the hidden flag and the order of a standard shared workspace. Same two roles.
	"platform_core.api.customization.list_workspaces",
	"platform_core.api.customization.set_workspace_layout",
	"platform_core.api.customization.reset_workspace_layout",
	# CC-P304: the tenant's own terms. Same two roles.
	"platform_core.api.customization.list_term_overrides",
	"platform_core.api.customization.set_term_override",
	"platform_core.api.customization.remove_term_override",
	# G-149: the web-vitals beacon. It names no person.
	"platform_core.api.observability.collect_rum",
	# CC-25: per-company response-time summary. Refuses everyone but the two manager roles.
	"platform_core.api.observability.get_response_times",
	"platform_core.api.observability.get_label_fallbacks",
]


ai_tools = [
	"platform_core.model_gateway.management_tools.declare",
	"platform_core.mobile.ai_tools.declarations",
	# AI tools of the access rule engine (D-9).
	"platform_core.access.ai_tools.declare",
	# CC-P623 (PUBLIC-06): read tool issuing signed time-limited draft page preview links.
	"platform_core.shell.ai_tools.declare",
	# CC-P618 (PUBLIC-01): read tools for the headless public page publication contract.
	"platform_core.shell.public_page_ai_tools.declare",
	# CC-P396: separate HUF visual workflow trial service registered as an HTTP specialist.
	"platform_core.ai.huf_specialist.declare",
	# CC-P399: the Suite Writer tool only drafts; a human applies the draft.
	"platform_core.ai.writer_ai_tools.declare",
	# CC-P400: the read tool of Frappe Assistant Core, only while its read gate is open.
	"platform_core.ai.assistant_core_adapter.declare",
	# CC-P390: ERPNext, Helpdesk and CRM records for the conductor, only through Corecore tools.
	"platform_core.ai.record_app_tools.declare",
]

# Shell permission generations. Keep other modules' hook entries alongside these.
clear_cache = ["platform_core.shell.cache.clear_cache", "platform_core.subscription.subscription_update_hook"]

# CC-P433: Frappe's Log Settings clean-up removes expired delivery results. This app adds no scheduled job.
default_log_clearing_doctypes = {"PLT Notification Delivery": 90}

doc_events = {
	# CC-P434: Insights reads only the site database, with each reader's permissions, no SQL and no alert.
	"Insights Query v3": {"validate": "platform_core.access.insights_access.validate_query"},
	"Insights Chart v3": {"validate": "platform_core.access.insights_access.validate_chart"},
	"Insights Dashboard v3": {"validate": "platform_core.access.insights_access.validate_dashboard"},
	"Insights Data Source v3": {"validate": "platform_core.access.insights_access.validate_data_source"},
	"Insights Alert": {"validate": "platform_core.access.insights_access.validate_alert"},
	# CC-P394: a renamed Studio App moves its pages without the page hook, so the drafts would open.
	"Studio App": {"before_rename": ["platform_core.ai.studio_drafts_api.keep_app_name"]},
	# CC-P621: a published page address is unique within its language and company site.
	"Web Page": {"validate": "platform_core.shell.public_route.validate_unique_public_route"},
	"Builder Page": {"validate": "platform_core.shell.public_route.validate_unique_public_route"},
	"Raven Message": {"after_insert": "platform_core.ai.raven_conductor.on_message"},  # CC-P398
	# CC-P662: only a publisher role publishes a Webshop Website Item; Stock User may only hide it.
	"Website Item": {"validate": ["platform_core.access.webshop_publication.validate_website_item"]},
	# CC-P711: a recipient who leaves after queueing is removed from the unsent Email Queue rows.
	"Email Unsubscribe": {"after_insert": "platform_core.bulk_email_consent.drop_after_unsubscribe"},
	"Email Group Member": {"on_update": "platform_core.bulk_email_consent.drop_after_member_leaves"},
	# G-145: rich text and email bodies are cleaned before save (AJA-2282).
	# G-106: a read-only application refuses record writes (AJA-2488). Deletion stays open.
	# CC-77: inside its own maintenance window a company site refuses record writes and deletion.
	# CC-P400: no record of Frappe Assistant Core is written or deleted outside install and migration.
	"*": {
		# CC-53: a closed module gets no new record from any entry. Its existing records stay.
		"before_insert": [
			"platform_core.shell.app_modules.refuse_closed_module_insert",
			"platform_core.identity.impersonation.guard_impersonated_write",
		],
		"before_validate": [
			"platform_core.maintenance_window.guard_document",
			"platform_core.ai.raven_conductor.guard_bot_write",  # CC-P398: Raven's AI bots write nothing
			"platform_core.ai.assistant_core_adapter.guard_document",
			"platform_core.subscription.guard_document",
			"platform_core.identity.impersonation.guard_impersonated_write",
			# CC-P693: a child row changes only through its aggregate root.
			"platform_core.sdk.aggregates.guard_document",
		],
		"validate": [
			# CC-P254: plain-text fields are normalized to NFC; code, password and JSON stay untouched.
			"platform_core.shell.text_normalization.normalize_document_text",
			"platform_core.html_sanitize.sanitize_rich_text",
			# CC-02: a link must point to an existing record of the type in the field schema.
			"platform_core.sdk.links.check_links",
			# CC-80: a number outside the min_value and max_value of its field is never saved.
			"platform_core.shell.number_bounds.check_document",
			"platform_core.party.validate_organization",
		],
		"before_cancel": [
			"platform_core.maintenance_window.guard_document",
			"platform_core.ai.raven_conductor.guard_bot_write",  # CC-P398: Raven's AI bots write nothing
			"platform_core.ai.assistant_core_adapter.guard_document",
			"platform_core.subscription.guard_document",
			"platform_core.identity.impersonation.guard_impersonated_write",
		],
		"before_update_after_submit": [
			"platform_core.maintenance_window.guard_document",
			"platform_core.ai.assistant_core_adapter.guard_document",
			"platform_core.subscription.guard_document",
			"platform_core.identity.impersonation.guard_impersonated_write",
			"platform_core.html_sanitize.sanitize_rich_text_after_submit",
		],
		"before_rename": [
			"platform_core.maintenance_window.guard_document",
			"platform_core.ai.assistant_core_adapter.guard_document",
			"platform_core.subscription.guard_document",
			"platform_core.identity.impersonation.guard_impersonated_write",
			"platform_core.party.guard_organization_rename",
		],
		"after_rename": [
			"platform_core.identity.impersonation.audit_impersonated_rename",
			"platform_core.identity.support_link.audit_rename",
			"platform_core.party.rename_organization_reference",
		],
		"on_change": [
			"platform_core.identity.impersonation.audit_impersonated_write",
			"platform_core.identity.support_link.audit_write",
			"platform_core.party.sync_organization_reference",
			# FLOW-09: a module record change runs its automation rules once after the commit.
			"platform_core.sdk.automation.publish_record_change",
		],
		"on_trash": [
			"platform_core.maintenance_window.guard_document",
			"platform_core.ai.raven_conductor.guard_bot_write",  # CC-P398: Raven's AI bots write nothing
			"platform_core.ai.assistant_core_adapter.guard_document",
			"platform_core.sdk.aggregates.guard_document",
			# CC-P226: audit history records are append-only and refuse deletion on trash.
			"platform_core.audit_history.enforce_append_only_audit",
			# CC-P323: a record under legal hold is never deleted.
			"platform_core.privacy.legal_hold.guard_trash",
			"platform_core.identity.impersonation.audit_impersonated_delete",
			"platform_core.identity.support_link.audit_delete",
			"platform_core.party.delete_organization_reference",
		],
	},
	"User": {
		# G-132: a new record gets a surrogate ID, and a saved record keeps it.
		"before_insert": ["platform_core.record_identity.assign"],
		"before_validate": ["platform_core.record_identity.protect"],
		# G-62: only a System Manager gives or takes the two protected roles.
		"validate": ["platform_core.access.tenant_admin.guard_user"],
		"on_update": [
			"platform_core.shell.cache.invalidate_permissions",
			# CC-36: a saved role change goes to the role history.
			"platform_core.access.role_history.record_role_change",
			# CC-200: a saved role change makes open sessions compute their permissions again.
			"platform_core.identity.site_membership.roles_changed",
		],
		"on_trash": [
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.mobile.store.delete_user_state",
			# G-139: tour progress is personal data of the user.
			"platform_core.shell.tour.delete_user_progress",
			# G-140: discovery states are personal data of the user.
			"platform_core.shell.discovery.delete_user_states",
			# G-70: saved list views are personal data of the user.
			"platform_core.shell.list_view.delete_user_views",
			# CC-P362: browser web push subscriptions belong to the user and are deleted with the user.
			"platform_core.web_push.delete_user_subscriptions",
		],
	},
	# CC-P373: Flow opens no session started by a Trigger or with Auto-approve.
	# Without Flow the document type does not exist, so this entry never runs.
	"Flow Session": {
		"before_insert": ["platform_core.ai.flow_session_guard.refuse_unattended_session"],
	},
	# CC-P386: a ticket past its Helpdesk SLA time goes to the escalation contact once.
	# Without Helpdesk the document type does not exist, so this entry never runs.
	"HD Ticket": {"on_update": ["platform_core.support_escalation.on_ticket_update"]},
	# G-132: Employee comes with ERPNext. Without that document type its entry never runs.
	"Contact": {
		"before_insert": ["platform_core.record_identity.assign"],
		"before_validate": ["platform_core.record_identity.protect", "platform_core.party.clean_links"],
		# PARTY-01: the SDK person name rules hold for a person saved as a Contact.
		"validate": ["platform_core.party.check_contact_name"],
	},
	"Employee": {
		"before_insert": ["platform_core.record_identity.assign"],
		"before_validate": ["platform_core.record_identity.protect"],
	},
	"Role": {
		# Before Frappe's own validate: disabling a role deletes its user rows there.
		"before_validate": [
			"platform_core.access.tenant_admin.guard_role",
			# G-53: a clear message when the "Home Page" of a role is the Desk (AJA-971).
			"platform_core.config.desk_policy.guard_role_home_page",
		],
		"before_rename": ["platform_core.access.tenant_admin.guard_role"],
		"on_update": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_role",
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.access.rules.clear_cache",
		],
		# The access rule engine forgets the rules it read in this request.
		"after_rename": ["platform_core.access.rules.clear_cache"],
	},
	"Role Profile": {
		"validate": ["platform_core.access.tenant_admin.guard_role_profile"],
		"on_update": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_role_profile",
			"platform_core.shell.cache.invalidate_permissions",
		],
	},
	"User Permission": {
		"validate": ["platform_core.access.tenant_admin.guard_user_permission"],
		"on_update": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_user_permission",
			"platform_core.shell.cache.invalidate_permissions",
		],
	},
	"Custom DocPerm": {
		"before_insert": ["platform_core.access.tenant_admin.guard_custom_docperm"],
		"validate": ["platform_core.access.tenant_admin.guard_custom_docperm"],
		"on_update": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_custom_docperm",
			"platform_core.shell.cache.invalidate_permissions",
		],
	},
	"DocType": {
		"on_update": [
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.subscription.meta_changed",
		],
		"on_trash": [
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.access.rules.clear_cache",
			"platform_core.subscription.meta_changed",
		],
		"after_rename": ["platform_core.access.rules.clear_cache", "platform_core.subscription.meta_changed"],
	},
	"Custom Field": {
		# G-97: a tenant field stays on a business type, at level 0 and without code.
		"before_insert": ["platform_core.access.tenant_admin.guard_custom_field"],
		"validate": ["platform_core.access.tenant_admin.guard_custom_field"],
		"on_update": [
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.subscription.meta_changed",
		],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_custom_field",
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.subscription.meta_changed",
		],
	},
	"Property Setter": {
		# G-97: only the customization endpoints write the type.
		"before_insert": ["platform_core.access.customization.guard_property_setter"],
		"validate": ["platform_core.access.customization.guard_property_setter"],
		"on_update": [
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.subscription.meta_changed",
		],
		"on_trash": [
			"platform_core.access.customization.guard_property_setter",
			"platform_core.shell.cache.invalidate_permissions",
			"platform_core.subscription.meta_changed",
		],
	},
	# This DocType is installed with the access-rule module. Keep shell validators fresh after rule changes.
	"PLT Access Rule": {
		"validate": ["platform_core.access.tenant_admin.guard_access_rule"],
		"on_update": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_access_rule",
			"platform_core.shell.cache.invalidate_permissions",
		],
	},
	"DocShare": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Custom Role": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Workspace": {
		# G-97: the holder changes only the hidden flag and the order of a shared workspace.
		"validate": ["platform_core.access.tenant_admin.guard_workspace"],
		# A rename does not run `validate`.
		"before_rename": ["platform_core.access.tenant_admin.guard_workspace"],
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": [
			"platform_core.access.tenant_admin.guard_workspace",
			"platform_core.shell.cache.invalidate_permissions",
		],
	},
	"Custom Workspace": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Sidebar": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Custom Sidebar": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Page": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Report": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Dashboard": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Dashboard Chart": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Number Card": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Module Onboarding": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"Module Def": {
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	"System Settings": {"on_change": ["platform_core.shell.cache.invalidate_permissions"]},
	"Domain Settings": {"on_change": ["platform_core.shell.cache.invalidate_permissions"]},
	"Translation": {
		# CC-P304: a critical message keeps its text on every path.
		"validate": ["platform_core.access.term_overrides.guard_translation"],
		"on_change": ["platform_core.shell.cache.invalidate_permissions"],
		"on_trash": ["platform_core.shell.cache.invalidate_permissions"],
	},
	# CC-P399: a settings save cannot switch Suite Sheets' own model calls back on.
	"Sheets AI Settings": {"validate": ["platform_core.setup.suite_model.keep_model_calls_closed"]},
}

after_request = [
	"platform_core.shell.headers.add_security_headers",
	# G-149: the app duration of the request.
	"platform_core.observability.server_timing.add_server_timing",
	# G-173: a deprecated stable endpoint tells its caller the removal version.
	"platform_core.api_stability.deprecation.add_deprecation_headers",
	# AJA-7004 (B3-2): the framework's info cookies stay inside the server; "sid" is untouched.
	"platform_core.identity.info_cookies.drop_info_cookies",
]

# Panel client routes (platform-core-kabuk): every /panel/<path> renders the /panel page.
website_route_rules = [{"from_route": "/panel/<path:app_path>", "to_route": "panel"}]
# G-53: the Desk check on the page Frappe resolves, such as the home page of "/" (AJA-963).
# Frappe calls every resolver hook in order and uses the result of the last one.
# A later hook would replace this check, so this list keeps one entry.
website_path_resolver = ["platform_core.config.desk_policy.resolve_website_path"]
# White label B4 (AJA-5417): the sign-in page files under the neutral /sign-in/ address.
page_renderer = ["platform_core.identity.sign_in_files.SignInFiles"]

after_build = ["platform_core.shell.assets.remove_panel_source_maps"]

# Access rule engine (erisim-kurali task). Decision note: docs/decisions/0006-access-rule.md
permission_query_conditions = {
	"*": "platform_core.access.hooks.query_conditions",
	# CC-P399: a record-linked Writer document opens only through its record, never from a list.
	"Writer Document": "platform_core.setup.writer_fields.query_conditions",
	# CC-P394: an unpublished Corecore Studio draft is listed only to its owner and publishers.
	"Studio Page": "platform_core.ai.studio_drafts_api.query_conditions",
}
has_permission = {
	"*": "platform_core.access.hooks.has_permission",
	"Writer Document": "platform_core.setup.writer_fields.has_permission",
	"Studio Page": "platform_core.ai.studio_drafts_api.has_permission",
}
# CC-P662: an unpublished Website Item stays out of the shop, also behind a cached route.
has_website_permission = {
	"Website Item": ["platform_core.access.webshop_publication.has_website_permission"],
}
# The access rule engine's link search overrides are in override_whitelisted_methods above.
# The report gate. Each extension class calls super(), so extensions of other apps keep running.
extend_doctype_class = {
	# CC-P196: an Error Log record keeps the request id of the edge in its metadata.
	"Error Log": ["platform_core.observability.request_id.RequestIdErrorLog"],
	"Personal Data Download Request": ["platform_core.identity.personal_data.OwnDownload"],
	"Report": ["platform_core.access.reports.GuardedReport"],
	"Prepared Report": ["platform_core.access.reports.GuardedPreparedReport"],
	"Auto Email Report": ["platform_core.access.reports.GuardedAutoEmailReport"],
	"File": [
		"platform_core.access.reports.GuardedFile",
		# G-48: an upload whose bytes do not match its name is refused (AJA-38).
		"platform_core.upload_guard.UploadContentGuard",
		# CC-197: a new file goes only to the storage area the organization selected.
		"platform_core.file_storage.TenantStorageFile",
	],
	# G-62: a “Tenant Admin” profile change reaches its users.
	"Role Profile": ["platform_core.access.tenant_admin.GuardedRoleProfile"],
	# G-97: the delete guard of a field runs before Frappe deletes the settings of the field.
	"Custom Field": ["platform_core.access.tenant_admin.GuardedCustomField"],
	# CC-P434: Insights checks each document right before it runs, whatever the request looked like.
	"Insights Query v3": ["platform_core.access.insights_access.GuardedInsightsQuery"],
	"Insights Chart v3": ["platform_core.access.insights_access.GuardedInsightsChart"],
	"Insights Data Source v3": ["platform_core.access.insights_access.GuardedInsightsDataSource"],
	"Insights Alert": ["platform_core.access.insights_access.GuardedInsightsAlert"],
	"Insights Dashboard v3": ["platform_core.access.insights_access.GuardedInsightsDashboard"],
	"Insights Table v3": ["platform_core.access.insights_access.GuardedInsightsTable"],
	"Insights Table Import Job": ["platform_core.access.insights_access.GuardedInsightsImportJob"],
	"Insights Team": ["platform_core.access.insights_access.GuardedInsightsTeam"],
	# CC-P373: a Flow agent saves and runs with Corecore tools only; Flow's execute is an unknown tool.
	"Flow Agent": ["platform_core.ai.flow_tool_guard.CorecoreFlowAgent"],
	"Flow Model": ["platform_core.ai.flow_tool_guard.CorecoreFlowModel"],
	"Flow Tool": ["platform_core.ai.flow_tool_guard.CorecoreFlowTool"],
}
# A Prepared Report queued before a rule existed is refused when its job starts.
before_job = [
	# CC-P231: first, so every later hook and the job itself see the support session.
	"platform_core.identity.support_jobs.restore_support_session",
	"platform_core.access.reports.refuse_prepared_report_job",
	# D-19: a job of a user with a closed language writes its texts in the open language.
	"platform_core.request_language.keep_open_job_language",
	# G-146: webhooks and thumbnails also run in background jobs.
	"platform_core.net.frappe_egress.install",
	# G-51: queued print jobs make PDFs too.
	"platform_core.net.pdf_guard.install",
	"platform_core.config.pdf_locale.install",
	# CC-60: a job of a closed module is refused before it starts.
	"platform_core.shell.app_modules.refuse_closed_module_job",
]

# CC-P320: registered electronic signature verifiers. A site picks one with `signature_verifier`.
signature_verifiers = {"fake": "platform_core.signature_verification.FakeSignatureVerifier"}
