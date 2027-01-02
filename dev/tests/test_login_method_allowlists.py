"""Every atonota_login method is on the allow list its caller needs (AJA-480).

Two branches had the same bug on one day. A method was written, but it was not added to an
allow list, so the real backend answered 403 (AJA-459, AJA-410). This test reads the source
without Frappe, so the local gate finds a missing entry before a stack trial does.

The allow lists are these:

- Tenant panel account (a Frappe Website User): `website_user_allowed_methods` in the app hooks.
  `platform_core.shell.native_metadata` refuses every other method to a Website User.
- Press guest: `GUEST_METHODS` in `press_tr/press_identity/request_policy.py` and the
  `@press_customer` paths in `deploy/compose/site.caddy.template`. A method with a neutral public
  name in the `press_tr` override hook is opened at the edge by that name (AJA-5417).
- Press signed-in customer: `CUSTOMER_METHODS` in `request_policy.py` and the same Caddy paths.
- Press service (identity-sync): `SERVICE_PARAMETERS` in `press_tr/press_identity/service.py`.
- Press administrator: `ADMIN_METHOD` in `request_policy.py`. It answers only on Tailscale.
- Press support consent (G-18): `API_METHODS` in `press_tr/support/service.py`. A signed-in Press
  account calls it. It stays off the customer edge (O-55).
- Press dashboard account (AJA-136, AJA-5920): the values of `override_whitelisted_methods` in the
  `press_tr` hooks. The dashboard calls the Press address and the hook routes it to the method.
  The account is signed in and comes only over Tailscale. It stays off the customer edge (O-55).
- Tenant server to Press (G-18, O-65): `GUEST_METHODS` in `request_policy.py`, but not the Caddy
  paths. The tenant calls it over the private network with a site-bound secret.
- Tenant to identity-sync: the token routes in `identity_sync/server.py` and the preview relay
  targets in `e2e/preview/session_tls.py`.

`EXPECTED` names the caller of each method. A new whitelisted method that is not in `EXPECTED`
fails the test, so its author must decide the caller and the list. A guest flag that does not
match the caller fails too, so no method gets guest access by accident.

Every guest method (`allow_guest=True`) also needs a `rate_limit` decorator (AJA-487). The
whole `platform_core/api` folder is scanned for this, so a new file there is checked too.
`RATE_LIMIT_EXCEPTIONS` names the few methods that are limited in another way.
"""

import ast
import re
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
APPS = BACKEND / "apps"
PLATFORM = APPS / "platform_core/platform_core"
PRESS = APPS / "press_tr/press_tr"

# Callers. "guest" has no session: a browser before sign-in, or a provider with a signed body.
# "closed" is a Frappe local sign-in wrapper: guest by Frappe, refused by the Keycloak-only gate.
# "public" is called both without a session and by a signed-in panel account, so it is a guest
# method and it is on the Website User list too (AJA-516, AJA-473).
# "support" is a signed-in Press support consent route (G-18). "tenant" is a tenant server that
# calls Press over the private network with a site-bound secret, so Frappe sees a guest (O-65).
GUEST, CLOSED, PANEL, ADMIN, SERVICE, PUBLIC = "guest", "closed", "panel", "admin", "service", "public"
SUPPORT, TENANT = "support", "tenant"
# "dashboard" is a signed-in Press dashboard account that comes only over Tailscale (O-55). It
# calls a Press address, and `override_whitelisted_methods` routes that address to the method.
# Press's own function decides the access, so the method is on no request policy list (AJA-5920).
DASHBOARD = "dashboard"

LOCAL_SIGN_IN_WRAPPERS = (
    "reset_password",
    "update_password",
    "sign_up",
    "send_login_link",
    "login_via_key",
    "login_via_token",
    "login_via_google",
    "login_via_github",
    "login_via_facebook",
    "login_via_frappe",
    "login_via_office365",
    "login_via_salesforce",
    "login_via_fairlogin",
    "login_via_keycloak",
    "custom",
    "ldap_login",
)

EXPECTED = {
    # Tenant sign-in (platform_core.api.auth).
    "platform_core.api.auth.get_login_url": GUEST,
    "platform_core.api.auth.start_login": GUEST,
    # The account link returns here while the panel session is open (AJA-473). So it is on the list too.
    "platform_core.api.auth.keycloak_callback": PUBLIC,
    "platform_core.api.auth.logout": PANEL,
    "platform_core.api.auth.get_csrf_token": PANEL,
    "platform_core.api.auth.setup_keycloak_login": ADMIN,
    # The sign-in screen reads the platform list before sign-in (AJA-516, panel contract G-159).
    "platform_core.api.auth.list_login_providers": PUBLIC,
    "platform_core.api.auth.list_linked_accounts": PANEL,
    # A support agent's browser opens the consented tenant session with a Press ticket (G-18, O-65).
    "platform_core.api.auth.start_support_session": GUEST,
    # CC-P231: consent-bound impersonation runs only from an active scoped support session; members grant/revoke consent in the panel.
    "platform_core.api.auth.impersonate": ADMIN,
    "platform_core.api.auth.grant_impersonation_consent": PANEL,
    "platform_core.api.auth.revoke_impersonation_consent": PANEL,
    # The account page links and unlinks one platform of the signed-in person (G-160, AJA-473).
    "platform_core.api.auth.start_link": PANEL,
    "platform_core.api.auth.unlink_account": PANEL,
    # Keycloak's logout notice. The signed logout token authorizes it.
    "platform_core.api.keycloak_backchannel_logout": GUEST,
    # atonota_login decisions and the verification inbox.
    "platform_core.api.atonota_login.evaluate": PANEL,
    "platform_core.api.atonota_login.open_paid_plan": PANEL,
    "platform_core.api.atonota_login.verification_notice": GUEST,
    # identity-sync writes the tenant identity records with its service token.
    "platform_core.api.identity.list_identities": SERVICE,
    "platform_core.api.identity.provision": SERVICE,
    "platform_core.api.identity.set_enabled": SERVICE,
    "platform_core.api.identity.set_company_status": SERVICE,
    "platform_core.api.identity.change_email": SERVICE,
    "platform_core.api.identity.anonymize_user": SERVICE,
    # CC-69 company address. Only the System Manager reserves an address for an application.
    "platform_core.api.identity.reserve_company_address": ADMIN,
    # The tenant admin panel invites users, reads and assigns Role Profiles (G-98, AJA-791, AJA-913).
    "platform_core.api.identity.invite_user": PANEL,
    "platform_core.api.identity.set_user_role_profiles": PANEL,
    "platform_core.api.identity.switch_company": PANEL,
    "platform_core.api.identity.get_user_role_profiles": PANEL,
    # The company administrator proves and binds a custom domain in the panel (CC-74).
    "platform_core.api.domains.request_domain_verification": PANEL,
    "platform_core.api.domains.confirm_domain_verification": PANEL,
    "platform_core.api.notification_deliveries.list_notification_deliveries": PANEL,
    # CC-P361: the company administrator allows the support operator's access audit report.
    "platform_core.api.support_consent.allow_operator_audit_report": PANEL,
    "platform_core.api.support_consent.list_operator_audit_report_approvals": PANEL,
    "platform_core.api.support_consent.revoke_operator_audit_report": PANEL,
    # CC-P241 event subscriptions. Only a System Manager or Tenant Admin of the site calls them.
    "platform_core.api.webhooks.create_event_subscription": ADMIN,
    "platform_core.api.webhooks.redeliver_undelivered_event": ADMIN,
    # CC-P712: only a user who manages the Email Queue retries failed notification emails.
    "platform_core.api.notification_deliveries.retry_failed_notification_emails": ADMIN,
    # Decision 0046: the “Identity” section. The service checks the role and the session person.
    "platform_core.api.identity_console.list_organizations": PANEL,
    "platform_core.api.identity_console.create_organization": PANEL,
    "platform_core.api.identity_console.list_applications": PANEL,
    "platform_core.api.identity_console.get_application": PANEL,
    "platform_core.api.identity_console.register_application": PANEL,
    "platform_core.api.identity_console.add_return_address": PANEL,
    "platform_core.api.identity_console.list_invitations": PANEL,
    "platform_core.api.identity_console.invite_member": PANEL,
    "platform_core.api.identity_console.get_usage": PANEL,
    # Reseller endpoints (G-169, G-170, CC-P340). The reseller panel lists, reads, requests customers and lists own commissions.
    "platform_core.api.reseller.list_customers": PANEL,
    "platform_core.api.reseller.customer_status": PANEL,
    "platform_core.api.reseller.request_customer": PANEL,
    "platform_core.api.reseller.list_commissions": PANEL,
    # Only the Platform Operator approves a request or records commission rate/billing events, in Desk.
    "platform_core.api.reseller.approve_customer_request": ADMIN,
    "platform_core.api.reseller.set_commission_rate": ADMIN,
    "platform_core.api.reseller.record_paid_invoice": ADMIN,
    "platform_core.api.reseller.record_invoice_refund": ADMIN,
    # Corporate provider exceptions. System Manager only.
    "platform_core.identity.enterprise_membership.approve_exception": ADMIN,
    "platform_core.identity.enterprise_membership.revoke_exception": ADMIN,
    # CC-P183: the operator reads the active memberships for the comparison command.
    "platform_core.identity.enterprise_sync.active_memberships": ADMIN,
    # CC-P215: the panel reads and accepts the current terms. The terms gate leaves both open.
    "platform_core.identity.terms_acceptance.current_terms": PANEL,
    "platform_core.identity.terms_acceptance.accept_terms": PANEL,
    # CC-P216: the consent screen calls these before and after sign-in. Each person reaches the own record.
    "platform_core.identity.consent_preferences.save_preferences": PUBLIC,
    "platform_core.identity.consent_preferences.get_preferences": PUBLIC,
    "platform_core.identity.consent_preferences.withdraw_consent": PUBLIC,
    "platform_core.identity.consent_preferences.measure": PUBLIC,
    **{f"platform_core.identity.login_policy.{name}": CLOSED for name in LOCAL_SIGN_IN_WRAPPERS},
    # Press sign-in and account.
    "press_tr.api.auth.get_login_url": GUEST,
    "press_tr.api.auth.keycloak_callback": GUEST,
    "press_tr.api.keycloak_backchannel_logout": GUEST,
    "press_tr.api.account.request_deletion": PANEL,
    "press_tr.api.account.request_recovery": GUEST,
    # G-79: a new person asks for a trial without a session. Rate limited, same answer for every address.
    "press_tr.api.trial.request_signup": GUEST,
    # G-79: a signed-in team owner or team admin starts a trial or previews an invitation.
    "press_tr.api.trial.start": PANEL,
    "press_tr.api.team.invite": PANEL,
    # CC-08: a team admin makes a single-use invitation link, and the invited person uses it.
    "press_tr.api.team.create_invitation": PANEL,
    "press_tr.api.team.accept_invitation": PANEL,
    # CC-32: a team admin lists the invitations and cancels a pending one.
    "press_tr.api.team.list_invitations": PANEL,
    "press_tr.api.team.cancel_invitation": PANEL,
    # CC-04: a signed-in team owner or team admin opens a company site.
    "press_tr.api.site_setup.request_company_site": PANEL,
    # CC-70: the same owner or admin reads the steps of the own setup request.
    "press_tr.api.site_setup.company_site_progress": PANEL,
    # CC-P195: Prometheus reads the setup counts with the press-metrics service token.
    "press_tr.api.site_setup.site_setup_metrics": SERVICE,
    # CC-P352: Prometheus reads the waiting payment count with the same token.
    "press_tr.api.billing.pending_payment_metrics": SERVICE,
    "press_tr.renewal.stop_renewal": PANEL,
    "press_tr.renewal.get_subscription_info": TENANT,
    # iyzico's payment notification. The signed body authorizes it (AJA-1753).
    "press_tr.api.billing.iyzico_webhook": GUEST,
    # CC-P357: Paddle's payment notification. The signed body authorizes it.
    "press_tr.api.billing.paddle_webhook": GUEST,
    # CC-P344: YooKassa's payment notice. The signed body authorizes it.
    "press_tr.api.billing.yookassa_webhook": GUEST,
    # CC-P205: a System Manager reconciles the waiting iyzico payments. Desk only.
    "press_tr.api.billing.reconcile_payments": ADMIN,
    "press_tr.outbound_email.feedback.receive": GUEST,
    "press_tr.outbound_email.feedback.unblock": ADMIN,
    # CC-P173: a team owner or admin starts a plan payment and reads its status.
    "press_tr.api.billing.start_plan_checkout": PANEL,
    "press_tr.api.billing.get_checkout_status": PANEL,
    # CC-P212: the operations site writes the signed e-invoice result over the private network.
    "press_tr.api.billing.record_e_invoice_result": TENANT,
    # CC-P359: a tenant site starts a credit payment with its SaaS site token after the acceptance.
    "press_tr.api.site_billing.start_credit_payment": TENANT,
    # CC-P212: a team owner or admin downloads the approved e-invoice PDF.
    "press_tr.api.billing.download_e_invoice_pdf": PANEL,
    # CC-P206: a team owner or admin lists and removes the team's stored cards.
    "press_tr.api.billing.list_stored_cards": PANEL,
    "press_tr.api.billing.delete_stored_card": PANEL,
    # CC-P209: a team owner or admin reads the installment terms of a plan.
    "press_tr.api.billing.get_installment_options": PANEL,
    # CC-P290: a team owner or admin reads the open payment methods of a market.
    "press_tr.api.billing.list_payment_methods": PANEL,
    # CW-P40: a team owner lists the open support requests of the own teams.
    "press_tr.api.support_requests.list_open_requests": PANEL,
    # CW-P47: a signed-in customer reads the service announcements.
    "press_tr.api.announcements.list_service_announcements": PANEL,
    # A reviewer removes the old keys after an approved recovery (AJA-420). Desk only.
    "press_tr.api.account.remove_recovered_keys": ADMIN,
    "press_tr.api.identity.ensure_team": SERVICE,
    "press_tr.api.identity.remove_team_member": SERVICE,
    "press_tr.api.identity.close_organization": SERVICE,
    "press_tr.api.identity.anonymize_user": SERVICE,
    "press_tr.api.identity.list_identities": SERVICE,
    "press_tr.api.maintenance.cleanup_expired_sessions": ADMIN,
    "press_tr.api.maintenance.suspend_expired_trials": ADMIN,
    # CC-45: a System Manager removes one company's approved records whose retention ended.
    "press_tr.api.retention.purge_expired_records": ADMIN,
    # CC-P225: a System Manager erases a closed tenant whose deletion date passed.
    "press_tr.api.tenant_erasure.erase_closed_tenant": ADMIN,
    # CC-P252: a System Manager runs the disk quota check by hand.
    "press_tr.api.disk_quota.check_disk_quota": ADMIN,
    "press_tr.ecb_rates.refresh_rates": ADMIN,
    "press_tr.revenue_schedule.export_revenue_schedule": ADMIN,
    # CC-P330: a System Manager calculates a team's support response time and service credit.
    "press_tr.api.support_sla.response_time": ADMIN,
    "press_tr.api.support_sla.service_credit": ADMIN,
    # CC-47: a System Manager records and reads sanitized company deletion count history.
    "press_tr.api.deletion_history.record_deletion_outcome": ADMIN,
    "press_tr.api.deletion_history.sync_deletion_history": ADMIN,
    "press_tr.api.deletion_history.get_deletion_history": ADMIN,
    # CC-P202: a registered Press Ops Billing operator records bank transfers and allocates credit.
    "press_tr.api.ops.record_bank_transfer": ADMIN,
    "press_tr.api.ops.allocate_credit": ADMIN,
    # CC-P203: the same operator changes due dates, team suspension and uncollectible invoices.
    "press_tr.api.ops.extend_payment_due": ADMIN,
    "press_tr.api.ops.suspend_team": ADMIN,
    "press_tr.api.ops.unsuspend_team": ADMIN,
    "press_tr.api.ops.mark_as_uncollectible": ADMIN,
    # CC-P204: a registered Press Ops Billing operator refunds a paid invoice through iyzico.
    "press_tr.api.ops.refund_invoice": ADMIN,
    # CC-P328: the same operator closes a short-paid invoice with a withholding certificate.
    "press_tr.api.ops.settle_withholding": ADMIN,
    # CC-P349: a registered Press Ops Billing operator refunds unused credit and exports credit accounting rows.
    "press_tr.api.ops.refund_credit": ADMIN,
    "press_tr.api.ops.export_credit_accounting": ADMIN,
    # CW-P37, CW-P38, CW-P39: the same operator reads customers and waiting bank transfers.
    "press_tr.api.ops.search_customers": ADMIN,
    "press_tr.api.ops.customer_overview": ADMIN,
    "press_tr.api.ops.customer_billing": ADMIN,
    "press_tr.api.ops.list_pending_transfers": ADMIN,
    "press_tr.panel_settings.apply_panel_settings": ADMIN,
    # G-27 press_tr MCP server. Only the System Manager service account, from an allowed network.
    "press_tr.mcp.serve_request": ADMIN,
    # Site plan prices (AJA-136). Only a System Manager creates a price revision, in Desk.
    "press_tr.pricing.create_price_revision": ADMIN,
    # The dashboard reads the plans through press.api.site.get_site_plans (AJA-5920).
    "press_tr.pricing.get_panel_plans": DASHBOARD,
    # The signed-in account owner uses Press's existing reactivation address (CC-P762).
    "press_tr.press_identity.organization_closure.reactivate_account": DASHBOARD,
    # Support consent on Press (G-18, O-77). The support module checks the role and the owner.
    "press_tr.api.ops.create_support_access_on_behalf": SUPPORT,
    "press_tr.api.support.request_access": SUPPORT,
    "press_tr.api.support.approve_access": SUPPORT,
    "press_tr.api.support.revoke_access": SUPPORT,
    "press_tr.api.support.site_status": SUPPORT,
    "press_tr.api.support.open_tenant_session": SUPPORT,
    # The tenant server redeems the ticket and rechecks each support request (O-65).
    "press_tr.api.support.redeem_tenant_session": TENANT,
    "press_tr.api.support.check_tenant_session": TENANT,
    # AI access layer (platform_core.api.ai, AJA-1002). The MCP endpoint and its metadata take
    # a bearer credential, so Frappe sees a guest. The panel user decides on their own proposals.
    "platform_core.api.ai.mcp": PUBLIC,
    "platform_core.api.ai.mcp_resource_metadata": PUBLIC,
    # CC-P338: public data protection rule and sub-processor list. The sign-up screen and the
    # legal text pages read them before and after sign-in. They name no person and never write.
    "platform_core.api.data_protection.country_rule": PUBLIC,
    "platform_core.api.data_protection.subprocessors": PUBLIC,
    # G-149: the web-vitals beacon. The sign-in page and the panel both send it; it names no person.
    "platform_core.api.observability.collect_rum": PUBLIC,
    # CC-P272: the language and region suggestion. A guest page and a panel account may both ask.
    "platform_core.api.locale.suggest_locale": PUBLIC,
    # CC-P445: visitors and panel accounts search only the published guest Wiki pages.
    "platform_core.api.articles.search_public_articles": PUBLIC,
    # CC-25: per-company server response-time summary. Refuses everyone but the two manager roles.
    "platform_core.api.observability.get_label_fallbacks": PANEL,
    "platform_core.api.observability.get_response_times": PANEL,
    # CC-P193: Prometheus scrapes the company metrics with the platform-metrics service token.
    "platform_core.api.observability.get_metrics": SERVICE,
    "platform_core.api.ai.issue_agent_token": PANEL,
    # CC-P364: the end user talks to the conductor, the single AI assistant.
    "platform_core.api.ai.ask_conductor": PANEL,
    "platform_core.api.ai.manage_memory": PANEL,
    "platform_core.api.ai.list_proposals": PANEL,
    "platform_core.api.ai.list_second_approvals": PANEL,
    "platform_core.api.ai.get_proposal": PANEL,
    "platform_core.api.ai.approve_proposal": PANEL,
    "platform_core.api.ai.reject_proposal": PANEL,
    "platform_core.api.ai.resolve_proposal": PANEL,
    "platform_core.api.ai.propose_revert": PANEL,
    "platform_core.api.ai.purge_logs": ADMIN,
    "platform_core.api.ai.set_specialist_enabled": ADMIN,
    # G-138 field help. A signed-in panel account reads the help of one field.
    "platform_core.api.help.get_field_help": PANEL,
    "platform_core.api.help.get_component_help": PANEL,
    # G-132 surrogate ID lookup. A panel account calls it. A guest gets the same "not found"
    # answer as a reader without permission, so the method is open to guests too (O-82).
    "platform_core.api.record_identity.resolve_record": PUBLIC,
    # PARTY-05 (CC-P593): a desk user with the party right reads and updates the party addresses.
    "platform_core.api.party_address.get_preferred_addresses": ADMIN,
    "platform_core.api.party_address.update_shipping_address": ADMIN,
    # PARTY-04 (CC-P592): a desk user with the Contact write right adds a contact channel.
    "platform_core.api.party_channels.add_contact_channel": ADMIN,
    # G-138 page help (AJA-6323). A signed-in panel account reads the help of one route.
    "platform_core.api.help.get_route_help": PANEL,
    # CC-P314 release notes. A signed-in panel account reads the latest release notes in its language.
    "platform_core.api.help.get_release_notes": PANEL,
    # G-138 help coverage report. `frappe.only_for("System Manager")` guards it, so only an
    # administrator calls it. It stays off the Website User list.
    "platform_core.api.help.get_help_coverage": ADMIN,
    # CC-P312 translation reports. A signed-in panel account reports a wrong translation.
    # The review and the score check the write and read right on the report DocType, so
    # only a reviewer at the desk calls them. They stay off the Website User list.
    "platform_core.api.help.report_translation": PANEL,
    "platform_core.api.help.review_translation_report": ADMIN,
    "platform_core.api.help.get_translation_quality": ADMIN,
    # G-103 application module manifest. A signed-in panel account reads its installed apps.
    "platform_core.api.app_modules.get_manifest": PANEL,
    # CC-P360 panel application store catalog, plan listing and preview-first installation.
    "platform_core.api.app_modules.list_marketplace_apps": PANEL,
    "platform_core.api.app_modules.get_marketplace_app_plans": PANEL,
    "platform_core.api.app_modules.install_marketplace_app": PANEL,
    # CC-51 module action call. A signed-in desk account runs one public action of a module.
    # The module class checks the user and the record. It is not on the Website User list.
    "platform_core.api.app_modules.call_action": ADMIN,
    "platform_core.api.app_modules.call": PANEL,
    # CC-P779 action menu part. A signed-in panel account runs it on one record. The server
    # checks the membership, the part's role and the record again and ignores the panel's access data.
    "platform_core.api.app_modules.run_extension_action": PANEL,
    "platform_core.api.app_modules.set_module_state": ADMIN,
    # CC-55 install check. `frappe.only_for("System Manager")` guards it. It writes nothing.
    "platform_core.api.app_modules.check_module_install": ADMIN,
    # CC-67 approved list check. `frappe.only_for("System Manager")` guards it. It writes nothing.
    "platform_core.api.app_modules.check_module_approval": ADMIN,
    # CC-63 removal preview. Only the System Manager reads it. It writes nothing.
    "platform_core.api.app_modules.preview_module_removal": ADMIN,
    # CC-P475 data deletion approval. Only the System Manager approves it. It deletes nothing itself.
    "platform_core.api.app_modules.approve_module_data_deletion": ADMIN,
    # CC-P271 market closure preview. Only the System Manager reads it. It writes nothing.
    "platform_core.api.app_modules.preview_market_closures": ADMIN,
    # CC-56 module setup. Only the System Manager runs it. It is not on the Website User list.
    "platform_core.api.app_modules.run_module_setup": ADMIN,
    # CC-64 module upgrade. Only the System Manager runs it. It is not on the Website User list.
    "platform_core.api.app_modules.run_module_upgrade": ADMIN,
    # CC-P260 wall-time recalculation. `frappe.only_for("System Manager")` guards it.
    "platform_core.api.wall_clock.recalculate_wall_clock_events": ADMIN,
    # CC-57 module settings. Only the System Manager stores a setting of a module.
    "platform_core.api.app_modules.set_module_setting": ADMIN,
    # CC-62 module fields. Only the System Manager merges a module's fields into a record type.
    "platform_core.api.app_modules.register_module_fields": ADMIN,
    # G-97 customization. A signed-in panel manager changes field labels, hidden flags and
    # workspace layouts. The endpoints refuse everyone but the two manager roles (AJA-2633).
    "platform_core.api.customization.list_field_properties": PANEL,
    "platform_core.api.customization.set_field_property": PANEL,
    "platform_core.api.customization.remove_field_property": PANEL,
    "platform_core.api.customization.list_workspaces": PANEL,
    "platform_core.api.customization.set_workspace_layout": PANEL,
    "platform_core.api.customization.reset_workspace_layout": PANEL,
    # CC-P304 tenant terms. Only System Manager and Tenant Admin pass `require_manager`.
    "platform_core.api.customization.list_term_overrides": PANEL,
    "platform_core.api.customization.set_term_override": PANEL,
    "platform_core.api.customization.remove_term_override": PANEL,
    # G-139 tour progress. A signed-in panel account reads and writes only its own progress.
    "platform_core.api.tour.get_tour_progress": PANEL,
    "platform_core.api.tour.save_tour_progress": PANEL,
    # G-97 KVKK personal data request (AJA-2493). A signed-in panel account asks only for its own data.
    "platform_core.api.privacy.request_personal_data": PANEL,
    # CC-P325 digital consent age and guardian confirmation. The guardian link works with or without a session.
    "platform_core.api.privacy.submit_age_consent": PANEL,
    "platform_core.api.privacy.get_parental_consent_status": PANEL,
    "platform_core.api.privacy.confirm_parental_consent": PUBLIC,
    # CC-P245 (G-99) own profile. A signed-in panel account reads and changes only its own profile.
    "platform_core.api.profile.get_my_profile": PANEL,
    "platform_core.api.profile.update_my_profile": PANEL,
    "platform_core.api.profile.get_my_notification_settings": PANEL,
    "platform_core.api.profile.update_my_notification_settings": PANEL,
    # CC-P362 browser web push subscriptions. A signed-in panel account reads, stores and deletes only its own subscriptions.
    "platform_core.api.web_push.get_web_push_status": PANEL,
    "platform_core.api.web_push.save_web_push_subscription": PANEL,
    "platform_core.api.web_push.delete_web_push_subscription": PANEL,
    # CC-P323 legal hold. Only the legal hold manager places or releases a hold. Erasure needs the
    # delete permission on the record. They are not on the Website User list.
    "platform_core.api.privacy.place_legal_hold": ADMIN,
    "platform_core.api.privacy.release_legal_hold": ADMIN,
    "platform_core.api.privacy.erase_record": ADMIN,
    # G-140 discovery. A signed-in panel account reads and dismisses only its own suggestions.
    "platform_core.api.discovery.list_suggestions": PANEL,
    "platform_core.api.discovery.dismiss_suggestion": PANEL,
    # G-140 activation report. `frappe.only_for("System Manager")` guards it.
    "platform_core.api.discovery.get_activation_report": ADMIN,
    # G-70 saved list views. A signed-in panel account reads and changes only its own views.
    "platform_core.api.list_view.get_saved_views": PANEL,
    "platform_core.api.list_view.save_saved_view": PANEL,
    # CC-40 company invoice download. An authorized company administrator downloads only that company's invoice.
    "platform_core.api.invoices.download_invoice": PANEL,
    "platform_core.api.billing.list_plans": PANEL,
    "platform_core.api.billing.start_payment": PANEL,
    "platform_core.api.billing.list_invoices": PANEL,
    "platform_core.api.billing.download_invoice_pdf": PANEL,
    "platform_core.api.billing.list_payment_methods": PANEL,
    "platform_core.api.billing.get_credit": PANEL,
    # CC-P359: a System Manager removes the client secrets of expired payment starts. Desk only.
    "platform_core.api.billing.purge_expired_payment_secrets": ADMIN,
    # CC-P234, CC-P315 customer support ticket creation, replies, private verified chunk attachments and versioned ticket edits.
    "platform_core.api.support.create_ticket": PANEL,
    "platform_core.api.support.get_ticket": PANEL,
    "platform_core.api.support.list_tickets": PANEL,
    "platform_core.api.support.add_reply": PANEL,
    "platform_core.api.support.upload_attachment_chunk": PANEL,
    "platform_core.api.support.update_ticket": PANEL,
    # CC-P386: a System Manager or Helpdesk Agent Manager starts the SLA escalation check in Desk.
    "platform_core.api.support.escalate_overdue_tickets": ADMIN,
    # CC-P387: a Helpdesk agent opens the ticket view in Desk.
    "platform_core.api.support_agent.get_agent_ticket": ADMIN,
    # CC-P354 scanned panel upload. The file is saved only after a clean virus scan (G-48).
    "platform_core.api.panel_upload.upload_scanned_file": PANEL,
    "platform_core.api.reports.run_report": PANEL,
    "platform_core.api.reports.download_pdf": PANEL,
    # CC-P265 billing address format read endpoint. A signed-in company member reads country form rules.
    "platform_core.api.billing.get_address_format": PANEL,
    # CC-P320 electronic signature verification. A user who can read the stored file verifies it.
    "platform_core.api.signature_verification.verify_file_signature": PANEL,
    # CC-195 resumable chunked file upload. Authenticated desk accounts upload chunks to a record
    # they can write; Website Users stay off direct file upload endpoints (G-48).
    "platform_core.api.file_upload.start_file_upload": ADMIN,
    "platform_core.api.file_upload.upload_file_chunk": ADMIN,
    "platform_core.api.file_upload.get_file_upload_status": ADMIN,
    "platform_core.api.file_upload.complete_file_upload": ADMIN,
    # CC-P222 manual cleanup of expired uploads. Only the System Manager runs it.
    "platform_core.api.file_upload.purge_expired_file_uploads": ADMIN,
    # CC-193 table import preview. A desk user with create permission on the type calls it.
    # It writes nothing and stays off the Website User list.
    "platform_core.api.table_import.preview_table": ADMIN,
    # CC-P201 bulk table import and retry of failed rows. A user with create permission on the
    # target type calls them; they stay off the Website User list like preview_table.
    "platform_core.api.bulk.start_import": ADMIN,
    "platform_core.api.bulk.retry_failed_rows": ADMIN,
    # CC-P261 work calendar import. A desk user with write permission on "PLT Work Calendar" calls it.
    # It stays off the Website User list.
    "platform_core.api.work_calendar.import_work_calendar": ADMIN,
    # CC-P282 Country / Region catalogue and boundary view. Signed-in desk users only read them.
    # They stay off the Website User list.
    "platform_core.api.region_catalogue.get_region_catalogue": ADMIN,
    "platform_core.api.region_catalogue.get_boundary_view": ADMIN,
    # CC-P348 ended membership anonymization. A System Manager starts it by hand.
    # It stays off the Website User list.
    "platform_core.api.membership_retention.anonymize_ended_memberships": ADMIN,
}

# Methods that other open branches add. The test checks them once they are in the tree.
# The two atonota_login reads of AJA-459 are in the tree now, so the list is empty.
PENDING: dict[str, str] = {}

# Where atonota_login methods live. A new file in these places is scanned too.
SCANNED = (
    *sorted((PLATFORM / "api").rglob("*.py")),
    *sorted((PLATFORM / "identity").rglob("*.py")),
    *sorted(PRESS.rglob("*.py")),
)

# Modules in `platform_core/api` that hold no sign-in method. Their methods skip the caller
# checks above, but their guest methods still need a rate limit. A new file is not on this
# list, so its methods must be named in EXPECTED.
NOT_LOGIN_MODULES = frozenset(
    f"platform_core.api.{name}"
    for name in ("access", "collection", "meta", "mobile", "mobile_pwa", "model", "shell")
)

# Guest methods without a `rate_limit` decorator, each with its reason.
RATE_LIMIT_EXCEPTIONS = {
    # The contract does not limit a verified logout notice from Keycloak. A rejected notice is
    # limited inside the method, under the `press_tr.rejected_logout` namespace.
    "press_tr.api.keycloak_backchannel_logout": "verified notice is not limited",
}


def module_name(path: Path) -> str:
    app = path.relative_to(APPS).parts[0]
    parts = list(path.relative_to(APPS / app).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def is_test_file(path: Path) -> bool:
    return path.name.startswith("test_") or "tests" in path.parts


def whitelist_call(decorator: ast.expr) -> ast.Call | None:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Attribute) and target.attr == "whitelist":
        return decorator if isinstance(decorator, ast.Call) else ast.Call(func=target, args=[], keywords=[])
    return None


def is_guest(call: ast.Call) -> bool:
    return any(
        keyword.arg == "allow_guest" and isinstance(keyword.value, ast.Constant) and keyword.value.value
        for keyword in call.keywords
    )


def has_rate_limit(function: ast.FunctionDef) -> bool:
    """True when one decorator is `rate_limit`, called or bare, by name or as an attribute."""
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
        if name == "rate_limit":
            return True
    return False


def scan(source: str, module: str) -> dict[str, tuple[bool, bool]]:
    """Full method name, its `allow_guest` value and its rate limit, per whitelisted function."""
    found = {}
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for decorator in node.decorator_list:
            call = whitelist_call(decorator)
            if call is not None:
                found[f"{module}.{node.name}"] = (is_guest(call), has_rate_limit(node))
    return found


def scanned_methods() -> dict[str, tuple[bool, bool]]:
    found = {}
    for path in SCANNED:
        if not is_test_file(path):
            found.update(scan(path.read_text(encoding="utf-8"), module_name(path)))
    return found


def whitelisted_methods() -> dict[str, bool]:
    """Full method name and its `allow_guest` value, for every whitelisted sign-in function."""
    return {
        method: guest
        for method, (guest, _limited) in scanned_methods().items()
        if method.rpartition(".")[0] not in NOT_LOGIN_MODULES
    }


def unlimited_guest_methods(methods: dict[str, tuple[bool, bool]]) -> list[str]:
    return sorted(
        method
        for method, (guest, limited) in methods.items()
        if guest and not limited and method not in RATE_LIMIT_EXCEPTIONS
    )


def assigned(path: Path, name: str):
    """The literal value of a top-level `name = ...`. Names of earlier constants are resolved."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = {}
    value = None
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if not isinstance(target, ast.Name):
                continue
            node = ast.parse(ast.unparse(statement.value), mode="eval").body
            node = ast.fix_missing_locations(_Resolve(constants).visit(node))
            try:
                literal = ast.literal_eval(node)
            except ValueError:
                continue
            constants[target.id] = literal
            if target.id == name:
                value = literal
    if value is None:
        raise AssertionError(f"{path.relative_to(BACKEND)} has no literal {name}")
    return value


class _Resolve(ast.NodeTransformer):
    def __init__(self, constants):
        self.constants = constants

    def visit_Name(self, node):
        if node.id in self.constants:
            return ast.Constant(self.constants[node.id])
        return node


def website_user_methods() -> set[str]:
    allowed = set()
    for hooks in sorted(APPS.glob("*/*/hooks.py")):
        try:
            allowed.update(assigned(hooks, "website_user_allowed_methods"))
        except AssertionError:
            continue
    return allowed


def as_set(value) -> set[str]:
    return {value} if isinstance(value, str) else set(value)


def caddy_customer_paths() -> set[str]:
    text = (BACKEND / "deploy/compose/site.caddy.template").read_text(encoding="utf-8")
    block = re.search(r"@press_customer \{\n(.*?)\n\t\}", text, re.S)
    if block is None:
        raise AssertionError("site.caddy.template has no @press_customer matcher")
    paths = set()
    for line in block.group(1).splitlines():
        words = line.split()
        if words and words[0] == "path":
            paths.update(words[1:])
    return paths


def press_public_names() -> dict[str, str]:
    """Method -> its neutral public name from the `press_tr` override hook (AJA-5417).

    A key that names a Press method replaces that method, so it is no public name.
    """
    overrides = assigned(PRESS / "hooks.py", "override_whitelisted_methods")
    return {target: name for name, target in overrides.items() if not name.startswith("press.")}


def edge_path(method: str) -> str:
    """The address the edge opens for a Press method: its public name when it has one."""
    return f"/api/method/{press_public_names().get(method, method)}"


def dashboard_list_problems(
    method: str, overrides: set[str], edge: set[str], policy_lists: dict[str, set[str]]
) -> list[str]:
    """Why a dashboard method is on a wrong list. An empty answer means every list is right."""
    problems = []
    if method not in overrides:
        problems.append("not a value of override_whitelisted_methods")
    if f"/api/method/{method}" in edge:
        problems.append("on the Caddy customer paths")
    problems.extend(f"on {name}" for name, methods in sorted(policy_lists.items()) if method in methods)
    return problems


REQUEST_POLICY = PRESS / "press_identity/request_policy.py"
SERVICE_FILE = PRESS / "press_identity/service.py"
SUPPORT_FILE = PRESS / "support/service.py"


class LoginMethodAllowListTests(unittest.TestCase):
    def setUp(self):
        self.methods = whitelisted_methods()

    def test_every_whitelisted_login_method_has_a_named_caller(self):
        unknown = sorted(set(self.methods) - set(EXPECTED))
        self.assertEqual(
            unknown, [], "Name the caller of each new method in EXPECTED and add it to its list."
        )

    def test_every_expected_method_exists_or_waits_for_its_branch(self):
        missing = sorted(set(EXPECTED) - set(self.methods) - set(PENDING))
        self.assertEqual(missing, [], "EXPECTED names a method that is not in the source.")

    def test_guest_flag_matches_the_caller(self):
        for method, guest in self.methods.items():
            caller = EXPECTED.get(method)
            if caller is None:
                continue
            with self.subTest(method=method):
                self.assertEqual(guest, caller in (GUEST, CLOSED, PUBLIC, TENANT), f"{method} is {caller}")

    def test_tenant_panel_methods_are_on_the_website_user_list(self):
        allowed = website_user_methods()
        for method in self.methods:
            if not method.startswith("platform_core."):
                continue
            with self.subTest(method=method):
                if EXPECTED.get(method) in (PANEL, PUBLIC):
                    self.assertIn(method, allowed)
                else:
                    self.assertNotIn(method, allowed)

    def test_press_guest_methods_are_open_to_guests(self):
        guests = set(assigned(REQUEST_POLICY, "GUEST_METHODS"))
        edge = caddy_customer_paths()
        for method in self.methods:
            if not method.startswith("press_tr."):
                continue
            with self.subTest(method=method):
                if EXPECTED.get(method) == GUEST:
                    self.assertIn(method, guests)
                    self.assertIn(edge_path(method), edge)
                elif EXPECTED.get(method) == TENANT:
                    self.assertIn(method, guests)
                    self.assertNotIn(f"/api/method/{method}", edge)
                else:
                    self.assertNotIn(method, guests)

    def test_press_customer_methods_pass_the_edge_and_the_route_list(self):
        account = as_set(assigned(REQUEST_POLICY, "CUSTOMER_METHODS"))
        edge = caddy_customer_paths()
        for method in self.methods:
            if EXPECTED.get(method) == PANEL and method.startswith("press_tr."):
                with self.subTest(method=method):
                    self.assertIn(method, account)
                    self.assertIn(edge_path(method), edge)

    def test_press_service_and_admin_methods_stay_behind_their_lists(self):
        service = set(assigned(SERVICE_FILE, "SERVICE_PARAMETERS"))
        admin = as_set(assigned(REQUEST_POLICY, "ADMIN_METHOD"))
        support = set(assigned(SUPPORT_FILE, "API_METHODS"))
        edge = caddy_customer_paths()
        for method in self.methods:
            if not method.startswith("press_tr."):
                continue
            caller = EXPECTED.get(method)
            with self.subTest(method=method):
                if caller == SERVICE:
                    self.assertIn(method, service)
                if caller == ADMIN:
                    self.assertIn(method, admin)
                if caller == SUPPORT:
                    self.assertIn(method, support)
                else:
                    self.assertNotIn(method, support)
                if caller in (SERVICE, ADMIN, SUPPORT):
                    self.assertNotIn(f"/api/method/{method}", edge)

    def test_press_dashboard_methods_wrap_a_press_call_and_stay_off_every_list(self):
        overrides = set(assigned(PRESS / "hooks.py", "override_whitelisted_methods").values())
        edge = caddy_customer_paths()
        policy_lists = {
            "GUEST_METHODS": set(assigned(REQUEST_POLICY, "GUEST_METHODS")),
            "ADMIN_METHOD": as_set(assigned(REQUEST_POLICY, "ADMIN_METHOD")),
            "ACCOUNT_METHOD": as_set(assigned(REQUEST_POLICY, "ACCOUNT_METHOD")),
        }
        dashboard = [method for method in self.methods if EXPECTED.get(method) == DASHBOARD]
        self.assertTrue(dashboard, "no dashboard method was found")
        for method in dashboard:
            with self.subTest(method=method):
                self.assertEqual(dashboard_list_problems(method, overrides, edge, policy_lists), [])

    def test_tenant_identity_sync_calls_have_a_route_and_a_relay_target(self):
        server = (BACKEND / "identity/identity_sync/identity_sync/server.py").read_text(encoding="utf-8")
        relay = assigned(BACKEND / "e2e/preview/session_tls.py", "RELAY_TARGETS")["sessions"]
        relayed = {path for _method, path in relay}
        called = set()
        for path in PLATFORM.rglob("*.py"):
            if is_test_file(path):
                continue
            text = path.read_text(encoding="utf-8")
            if "identity_sync" in text or "identity-sync" in text:
                called.update(re.findall(r'"(/v1/[a-z][a-z/-]*)"', text))
        self.assertTrue(called, "no tenant call to identity-sync was found")
        for path in sorted(called):
            with self.subTest(path=path):
                self.assertIn(f'"{path}"', server)
                self.assertIn(path, relayed)


class GuestRateLimitTests(unittest.TestCase):
    def test_every_guest_method_has_a_rate_limit(self):
        self.assertEqual(
            unlimited_guest_methods(scanned_methods()),
            [],
            "Add @rate_limit to each guest method, or name it in RATE_LIMIT_EXCEPTIONS with a reason.",
        )

    def test_every_exception_is_a_guest_method_without_a_limit(self):
        methods = scanned_methods()
        for method in RATE_LIMIT_EXCEPTIONS:
            with self.subTest(method=method):
                self.assertEqual(methods.get(method), (True, False), "Remove the stale exception.")


class ScannerSelfTests(unittest.TestCase):
    """The scanner must find methods, or every check above would pass on an empty set."""

    def test_scanner_reads_names_and_guest_flags(self):
        methods = whitelisted_methods()
        self.assertIs(methods["platform_core.api.auth.start_login"], True)
        self.assertIs(methods["platform_core.api.auth.logout"], False)
        self.assertIs(methods["press_tr.api.keycloak_backchannel_logout"], True)
        self.assertIs(methods["press_tr.api.identity.list_identities"], False)

    def test_a_guest_method_without_a_rate_limit_is_found(self):
        source = (
            "@frappe.whitelist(allow_guest=True)\n@rate_limit(limit=5, seconds=60)\ndef limited(): pass\n"
            "@frappe.whitelist(allow_guest=True)\n@frappe.rate_limiter.rate_limit\ndef attribute(): pass\n"
            "@frappe.whitelist(allow_guest=True)\n@rate_limit_namespace('x')\ndef namespace_only(): pass\n"
            "@frappe.whitelist(allow_guest=True)\ndef open_door(): pass\n"
            "@frappe.whitelist()\ndef signed_in(): pass\n"
        )
        self.assertEqual(
            unlimited_guest_methods(scan(source, "sample")), ["sample.namespace_only", "sample.open_door"]
        )

    def test_the_whole_api_folder_is_scanned(self):
        api = PLATFORM / "api"
        self.assertEqual({path for path in SCANNED if path.parent == api}, set(api.glob("*.py")))
        self.assertIn("platform_core.api.ai.mcp", scanned_methods())

    def test_a_dashboard_method_on_a_wrong_list_is_found(self):
        method = "sample.read_plans"
        self.assertEqual(dashboard_list_problems(method, {method}, set(), {"ADMIN_METHOD": set()}), [])
        self.assertEqual(
            dashboard_list_problems(
                method, set(), {f"/api/method/{method}"}, {"ADMIN_METHOD": {method}, "GUEST_METHODS": set()}
            ),
            [
                "not a value of override_whitelisted_methods",
                "on the Caddy customer paths",
                "on ADMIN_METHOD",
            ],
        )

    def test_lists_are_read(self):
        self.assertIn("platform_core.api.auth.logout", website_user_methods())
        self.assertIn("/api/method/account.sign_in", caddy_customer_paths())
        self.assertEqual(edge_path("press_tr.api.auth.get_login_url"), "/api/method/account.sign_in")
        self.assertEqual(
            edge_path("press_tr.api.keycloak_backchannel_logout"),
            "/api/method/account.signed_out",
        )
        self.assertIn("press_tr.api.identity.list_identities", assigned(SERVICE_FILE, "SERVICE_PARAMETERS"))
        self.assertIn(
            "press_tr.pricing.get_panel_plans",
            assigned(PRESS / "hooks.py", "override_whitelisted_methods").values(),
        )


if __name__ == "__main__":
    unittest.main()
