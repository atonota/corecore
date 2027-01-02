import frappe
from frappe import _
from frappe.api import API_URL_MAP, v1, v2
from frappe.core.doctype.server_script.server_script_utils import get_server_script_map
from frappe.handler import get_attr, run_doc_method
from frappe.integrations import oauth2_logins
from frappe.modules.utils import load_doctype_module
from werkzeug.exceptions import HTTPException
from werkzeug.utils import redirect

from press_tr.press_identity.deletion import ACCOUNT_DELETION_PAGE
from press_tr.press_identity.machine_routes import MACHINE_METHODS, MONITORING_ALERT, machine_targets
from press_tr.press_identity.service import SERVICE_PARAMETERS
from press_tr.support.service import API_METHODS as SUPPORT_METHODS
from press_tr.support.service import enforce_support_routes

LEGACY_PAGES = frozenset({"/login", "/signup", "/dashboard/login"})
GUEST_METHODS = (
	"press_tr.outbound_email.feedback.receive",
	"ping",
	"press_tr.api.auth.get_login_url",
	"press_tr.api.auth.keycloak_callback",
	"press_tr.api.keycloak_backchannel_logout",
	# G-163: a person who lost their key cannot sign in. The method is rate limited and gives the
	# same answer for every address.
	"press_tr.api.account.request_recovery",
	# G-79: a new person asks for a trial without a session. The method is rate limited and gives the
	# same answer for every address.
	"press_tr.api.trial.request_signup",
	# Tenant sites call these over the private network (O-55, O-65). A site-bound secret authorizes them.
	"press_tr.api.support.redeem_tenant_session",
	"press_tr.api.support.check_tenant_session",
	"press_tr.renewal.get_subscription_info",
	# AJA-1753: iyzico sends payment notifications without a session. The HMAC signature over the
	# raw body is checked before any record is read or written. The method is rate limited.
	"press_tr.api.billing.iyzico_webhook",
	# CC-P357: Paddle sends payment notifications without a session. The HMAC signature over the
	# raw body is checked before any record is read or written. The method is rate limited.
	"press_tr.api.billing.paddle_webhook",
	# CC-P344: YooKassa's notice comes without a session. The HMAC signature over the raw body is
	# checked before any record is read or written. The method is rate limited.
	"press_tr.api.billing.yookassa_webhook",
	# CC-P212: the operations site writes an e-invoice result over the private network. The HMAC
	# signature over the timestamp and the raw body is checked before any record is read.
	"press_tr.api.billing.record_e_invoice_result",
	# CC-P359: a tenant site starts a credit payment. Press's SaaS site check proves the site, then
	# the contract acceptance is checked and kept before the payment intent. The method is rate limited.
	"press_tr.api.site_billing.start_credit_payment",
)
LOCAL_IDENTITY_METHODS = (
	"frappe.core.doctype.user.user.sign_up",
	"frappe.core.doctype.user.user.reset_password",
	"frappe.core.doctype.user.user.update_password",
	"frappe.www.login.login_via_token",
	"frappe.www.login.login_via_key",
	"frappe.www.login.send_login_link",
	"press.api.account.signup",
	"press.api.account.setup_account",
	"press.api.account.send_otp",
	"press.api.account.verify_otp",
	"press.api.account.verify_otp_and_login",
	"press.api.account.send_login_link",
	"press.api.account.login_using_key",
	"press.api.account.send_reset_password_email",
	"press.api.account.get_user_for_reset_password_key",
	"press.api.account.reset_password",
	"press.api.account.enable_2fa",
	"press.api.account.verify_2fa",
	"press.api.product_trial.send_verification_code_for_login",
	"press.api.product_trial.setup_account",
	"press.api.developer.saas.send_verification_code",
	"press.api.developer.saas.verify_verification_code",
	"press.api.developer.saas.login_to_fc",
	"press.api.saas.account_request",
	"press.api.saas.setup_account",
	"press.api.saas.headless_setup_account",
	"press.api.saas.get_site_url_and_sid",
	"press.api.google.login",
	"press.api.google.callback",
	"press.api.oauth.callback",
	"press.api.oauth.saas_setup",
	"press.api.marketplace.login_via_token",
)
API_PREFIXES = ("/api/method/", "/api/v1/method/", "/api/v2/method/")
# Desk methods for a System Manager. They answer only on Tailscale.
ADMIN_METHOD = (
	"press_tr.outbound_email.feedback.unblock",
	"press_tr.api.maintenance.cleanup_expired_sessions",
	# CC-P205: a System Manager reconciles the waiting iyzico payments.
	"press_tr.api.billing.reconcile_payments",
	# CC-P221: an operator suspends the active sites whose trial ended.
	"press_tr.api.maintenance.suspend_expired_trials",
	# CC-45: a System Manager removes one company's approved records whose retention ended.
	"press_tr.api.retention.purge_expired_records",
	# CC-P225: a System Manager erases a closed tenant whose deletion date passed.
	"press_tr.api.tenant_erasure.erase_closed_tenant",
	# CC-P252: a System Manager runs the disk quota check by hand.
	"press_tr.api.disk_quota.check_disk_quota",
	# CC-P330: a System Manager calculates a team's support response time and service credit.
	"press_tr.api.support_sla.response_time",
	"press_tr.api.support_sla.service_credit",
	# CC-47: a System Manager records and reads sanitized company deletion count history.
	"press_tr.api.deletion_history.record_deletion_outcome",
	"press_tr.api.deletion_history.sync_deletion_history",
	"press_tr.api.deletion_history.get_deletion_history",
	# CC-P202: a registered Press Ops Billing operator records bank transfers and allocates credit.
	"press_tr.api.ops.record_bank_transfer",
	"press_tr.api.ops.allocate_credit",
	# CC-P203: the same operator extends a payment due date, suspends or reopens a team and marks an
	# unpaid invoice as uncollectible. Each call needs a reason.
	"press_tr.api.ops.extend_payment_due",
	"press_tr.api.ops.suspend_team",
	"press_tr.api.ops.unsuspend_team",
	"press_tr.api.ops.mark_as_uncollectible",
	# CC-P204: a registered Press Ops Billing operator refunds a paid invoice through iyzico.
	"press_tr.api.ops.refund_invoice",
	# CC-P328: the same operator closes a short-paid invoice with a withholding certificate.
	"press_tr.api.ops.settle_withholding",
	# CC-P349: a registered Press Ops Billing operator refunds unused credit and exports credit accounting rows.
	"press_tr.api.ops.refund_credit",
	"press_tr.api.ops.export_credit_accounting",
	# CW-P37, CW-P38, CW-P39: the same operator searches customers and reads one customer, its open
	# invoices and the waiting bank transfers. These methods change nothing.
	"press_tr.api.ops.search_customers",
	"press_tr.api.ops.customer_overview",
	"press_tr.api.ops.customer_billing",
	"press_tr.api.ops.list_pending_transfers",
	"press_tr.panel_settings.apply_panel_settings",
	# AJA-420: a reviewer removes the old keys after an approved recovery.
	"press_tr.api.account.remove_recovered_keys",
	# G-27: the press_tr MCP server. press_tr.mcp.access also checks the account and the network.
	"press_tr.mcp.serve_request",
	# AJA-136: a System Manager creates a Site Plan price revision.
	"press_tr.pricing.create_price_revision",
	# CC-P337: a System Manager fetches today's ECB rates by hand.
	"press_tr.ecb_rates.refresh_rates",
	# CC-P350: a System Manager builds and exports the monthly revenue table by hand.
	"press_tr.revenue_schedule.export_revenue_schedule",
)
ACCOUNT_METHOD = "press_tr.api.account.request_deletion"
# Methods for a signed-in customer. Each one checks its own caller.
CUSTOMER_METHODS = (
	ACCOUNT_METHOD,
	"press_tr.api.trial.start",
	"press_tr.api.team.invite",
	# CC-08: a team admin makes a single-use invitation link, and the invited person uses it.
	"press_tr.api.team.create_invitation",
	"press_tr.api.team.accept_invitation",
	# CC-32: a team admin lists the invitations of the own team and cancels a pending one.
	"press_tr.api.team.list_invitations",
	"press_tr.api.team.cancel_invitation",
	# CC-04: a team owner or team admin opens a company site with a request number.
	"press_tr.api.site_setup.request_company_site",
	# CC-70: the same team owner or admin reads the steps of the own request.
	"press_tr.api.site_setup.company_site_progress",
	# CC-P764: the owner of a closed company downloads its site backup in the withdrawal period.
	"press_tr.press_identity.closure_download.get_backup_links",
	"press_tr.renewal.stop_renewal",
	# CC-P173: a team owner or admin starts a plan payment and reads its status.
	"press_tr.api.billing.start_plan_checkout",
	"press_tr.api.billing.get_checkout_status",
	# CC-P212: a team owner or admin downloads the approved e-invoice PDF of an own invoice.
	"press_tr.api.billing.download_e_invoice_pdf",
	# CC-P206: a team owner or admin lists and removes the team's stored cards.
	"press_tr.api.billing.list_stored_cards",
	"press_tr.api.billing.delete_stored_card",
	# CC-P209: a team owner or admin reads the installment terms of a plan.
	"press_tr.api.billing.get_installment_options",
	# CC-P290: a team owner or admin reads the open payment methods of a market.
	"press_tr.api.billing.list_payment_methods",
	# CW-P40: a team owner lists the pending and active support requests of the own teams.
	"press_tr.api.support_requests.list_open_requests",
	# CW-P47: a signed-in customer reads the service announcements for the panel band.
	"press_tr.api.announcements.list_service_announcements",
)
# White label B4 (AJA-5417): neutral public names of customer methods. The same pairs are in
# `override_whitelisted_methods` in hooks.py; dev/tests/test_white_label_public_paths.py compares
# them. Each method is in GUEST_METHODS or in CUSTOMER_METHODS, so a name opens no other method.
PUBLIC_NAMES = {
	"account.sign_in": "press_tr.api.auth.get_login_url",
	"account.sign_in_complete": "press_tr.api.auth.keycloak_callback",
	"account.delete": ACCOUNT_METHOD,
	"account.recover": "press_tr.api.account.request_recovery",
	# B4b (AJA-5545): server-to-server notices. Both methods are in GUEST_METHODS.
	"account.signed_out": "press_tr.api.keycloak_backchannel_logout",
	"email.feedback": "press_tr.outbound_email.feedback.receive",
	"billing.payment_notice": "press_tr.api.billing.iyzico_webhook",
	"billing.paddle_notice": "press_tr.api.billing.paddle_webhook",
	"billing.yookassa_notice": "press_tr.api.billing.yookassa_webhook",
	# G-79 (AJA-5545): the trial pages. The request is a guest method, the other two are in
	# CUSTOMER_METHODS.
	"trial.request": "press_tr.api.trial.request_signup",
	"trial.start": "press_tr.api.trial.start",
	"team.invite": "press_tr.api.team.invite",
	# CC-08: both are in CUSTOMER_METHODS.
	"team.create_invitation": "press_tr.api.team.create_invitation",
	"team.accept_invitation": "press_tr.api.team.accept_invitation",
	# CC-32: both are in CUSTOMER_METHODS.
	"team.list_invitations": "press_tr.api.team.list_invitations",
	"team.cancel_invitation": "press_tr.api.team.cancel_invitation",
	# CC-04: the panel opens a company site through a neutral name.
	"site_setup.request": "press_tr.api.site_setup.request_company_site",
	"site_setup.progress": "press_tr.api.site_setup.company_site_progress",
	# CC-P764: in CUSTOMER_METHODS.
	"account.closure_backup": "press_tr.press_identity.closure_download.get_backup_links",
	"subscription.stop_renewal": "press_tr.renewal.stop_renewal",
	# CC-P173: both are in CUSTOMER_METHODS.
	"billing.start_plan_checkout": "press_tr.api.billing.start_plan_checkout",
	"billing.checkout_status": "press_tr.api.billing.get_checkout_status",
	# CC-P212: in CUSTOMER_METHODS.
	"billing.invoice_pdf": "press_tr.api.billing.download_e_invoice_pdf",
	# CC-P206: both are in CUSTOMER_METHODS.
	"billing.list_stored_cards": "press_tr.api.billing.list_stored_cards",
	"billing.delete_stored_card": "press_tr.api.billing.delete_stored_card",
	# CC-P209: in CUSTOMER_METHODS.
	"billing.installment_options": "press_tr.api.billing.get_installment_options",
	# CC-P290: in CUSTOMER_METHODS.
	"billing.payment_methods": "press_tr.api.billing.list_payment_methods",
	# CW-P40 and CW-P47: both are in CUSTOMER_METHODS.
	"support.list_access": "press_tr.api.support_requests.list_open_requests",
	"service.announcements": "press_tr.api.announcements.list_service_announcements",
}


def deny_request():
	frappe.throw(_("This Press request is not allowed.", context="press_tr"), frappe.PermissionError)


def block_native_login(login_manager=None):
	deny_request()


def resolve_method(name):
	if not isinstance(name, str):
		return None
	try:
		name = frappe.override_whitelisted_method(name)
		if name in get_server_script_map().get("_api", {}):
			return None
		target = get_attr(name)
		return target if callable(target) else None
	except (
		AttributeError,
		ImportError,
		KeyError,
		frappe.DoesNotExistError,
		frappe.PermissionError,
		frappe.ValidationError,
	):
		return None


def request_target():
	command = frappe.form_dict.get("cmd")
	if command:
		return resolve_method(command), {}
	if not frappe.request.path.startswith("/api/"):
		return None, None
	try:
		endpoint, arguments = API_URL_MAP.bind_to_environ(frappe.request.environ).match()
		method = arguments.get("method")
		if endpoint is v1.handle_rpc_call:
			return resolve_method(method.partition("/")[0]), {}
		if endpoint is v2.handle_rpc_call:
			if doctype := arguments.get("doctype"):
				method = f"{load_doctype_module(doctype).__name__}.{method}"
			return resolve_method(method), {}
		if frappe.request.path == "/api/v2/method/run_doc_method":
			return v2.run_doc_method, arguments
		return endpoint, arguments
	except (HTTPException, ImportError, frappe.DoesNotExistError, frappe.PermissionError):
		return None, {}


def allowed_guest_targets():
	return {frappe.ping, *(frappe.get_attr(name) for name in GUEST_METHODS if name != "ping")}


def blocked_identity_targets():
	local = {frappe.get_attr(name) for name in LOCAL_IDENTITY_METHODS}
	social = {
		member
		for member in vars(oauth2_logins).values()
		if callable(member) and getattr(member, "__module__", None) == oauth2_logins.__name__
	}
	return local | social


def block_team_invitation(target, arguments):
	from press.api.account import accept_team_invite, setup_account
	from press.api.client import run_doc_method as run_press_doc_method
	from press.press.doctype.team.team import Team

	if target in {accept_team_invite, setup_account, Team.invite_team_member}:
		deny_request()

	form = frappe.form_dict
	if target in {run_press_doc_method, run_doc_method}:
		doctype, method = form.get("dt"), form.get("method")
	elif target in {v1.execute_doc_method, v2.execute_doc_method}:
		doctype, method = arguments.get("doctype"), arguments.get("method") or form.get("run_method")
	elif target is v2.run_doc_method:
		document = form.get("document")
		if isinstance(document, str):
			try:
				document = frappe.parse_json(document)
			except ValueError:
				return
		doctype, method = document.get("doctype") if isinstance(document, dict) else None, form.get("method")
	else:
		return
	if (
		doctype == "Team"
		and isinstance(method, str)
		and getattr(Team, method, None) is Team.invite_team_member
	):
		deny_request()


def reject_mismatched_command(path):
	# Frappe 16 runs a "cmd" field before it reads the path (frappe/app.py). The edge proxy opens
	# only a few paths to customers (O-55), so a "cmd" must name the method of its own path.
	command = frappe.form_dict.get("cmd")
	if command and path not in {prefix + str(command) for prefix in API_PREFIXES}:
		deny_request()


def before_request():
	# The Frappe website router ignores a trailing slash, so "/login/" still shows the login page.
	# Strip it so the page rules below also catch that spelling. Press compares the raw path, so a
	# slash spelling of a documented route stays closed (test_press_access.py covers both).
	path = frappe.request.path.rstrip("/")
	reject_mismatched_command(path)
	if path == ACCOUNT_DELETION_PAGE:
		frappe.local.no_cache = True
		frappe.local.response_headers["Cache-Control"] = "private, no-store"
	if path in LEGACY_PAGES:
		panel_url = frappe.conf.platform_panel_url
		if not panel_url:
			deny_request()
		raise HTTPException(response=redirect(panel_url))

	target, arguments = request_target()
	if arguments is None:
		return
	frappe.local.press_request_target = (target, arguments)
	if target in blocked_identity_targets():
		deny_request()
	machine_method = machine_targets().get(target)
	if machine_method == MONITORING_ALERT and not frappe.request.args.get("webhook_token"):
		deny_request()
	block_team_invitation(target, arguments)

	# Keep Press's allowlist bounded to the documented routes.
	from press.auth import ALLOWED_PATHS

	routes = {prefix + name for prefix in API_PREFIXES for name in GUEST_METHODS}
	routes.update(
		f"/api/method/{name}"
		for name in (
			*SERVICE_PARAMETERS,
			*MACHINE_METHODS,
			*SUPPORT_METHODS,
			*ADMIN_METHOD,
			*CUSTOMER_METHODS,
			"press.api.developer.marketplace.get_subscription_info",
		)
	)
	# White label B4 (AJA-5417): the browser calls the guest and account methods by public names.
	# Each name gets the prefixes of its method: every prefix for a guest method, as above, and
	# only /api/method/ for a signed-in customer method.
	for name, method in PUBLIC_NAMES.items():
		prefixes = API_PREFIXES if method in GUEST_METHODS else ("/api/method/",)
		routes.update(prefix + name for prefix in prefixes)
	if path in routes and path not in ALLOWED_PATHS:
		ALLOWED_PATHS.append(path)

	if not frappe.get_request_header("Authorization"):
		enforce_guest_allowlist()


def enforce_guest_allowlist():
	target = getattr(frappe.local, "press_request_target", None)
	if frappe.session.user != "Guest":
		enforce_support_routes(target[0] if target is not None else None)
		return
	if target is None:
		return
	if target[0] not in allowed_guest_targets() and target[0] not in machine_targets():
		frappe.throw(_("Guest access is denied.", context="press_tr"), frappe.PermissionError)
