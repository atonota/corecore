import frappe

from press_tr.press_identity.oidc import client_id, reject, verify
from press_tr.press_identity.oidc import issuer as configured_issuer

IDENTITY_INVENTORY_METHOD = "press_tr.api.identity.list_identities"
# CC-P195: Prometheus reads the site setup counts with its own service token.
SITE_SETUP_METRICS_METHOD = "press_tr.api.site_setup.site_setup_metrics"
# CC-P352: Prometheus reads the waiting payment count with the same service token.
PENDING_PAYMENT_METRICS_METHOD = "press_tr.api.billing.pending_payment_metrics"
GET_METHODS = frozenset({IDENTITY_INVENTORY_METHOD, SITE_SETUP_METRICS_METHOD, PENDING_PAYMENT_METRICS_METHOD})
IDENTITY_SYNC_CLIENT = "identity-sync"
METRICS_CLIENT = "press-metrics"
# Each service method accepts the token of one Keycloak client and runs as that client's user.
# Example: a token of identity-sync cannot read the metrics, and the metrics token cannot write.
SERVICE_CLIENTS = {SITE_SETUP_METRICS_METHOD: METRICS_CLIENT, PENDING_PAYMENT_METRICS_METHOD: METRICS_CLIENT}
SERVICE_PARAMETERS = {
	IDENTITY_INVENTORY_METHOD: {"start", "page_length"},
	"press_tr.api.identity.anonymize_user": {"issuer", "subject"},
	"press_tr.api.identity.ensure_team": {
		"issuer",
		"subject",
		"email",
		"email_verified",
		"organization_id",
		"organization_name",
		"press_role",
	},
	"press_tr.api.identity.remove_team_member": {"issuer", "subject", "organization_id", "all_organizations"},
	# CC-30: a closed organization stops sign-in and its open sessions.
	"press_tr.api.identity.close_organization": {"issuer", "organization_id"},
	SITE_SETUP_METRICS_METHOD: set(),
	PENDING_PAYMENT_METRICS_METHOD: set(),
}


def authorize_identity_sync() -> None:
	method = frappe.request.path.rstrip("/").removeprefix("/api/method/")
	if method not in SERVICE_PARAMETERS:
		return
	expected_method = "GET" if method in GET_METHODS else "POST"
	if frappe.request.method != expected_method:
		return
	if method in GET_METHODS and frappe.request.get_data():
		reject()
	session = getattr(frappe.local, "session_obj", None)
	cookie_sid = frappe.request.cookies.get("sid")
	has_user_session = bool(cookie_sid and session and session.sid == cookie_sid and session.user != "Guest")
	if frappe.form_dict.keys() - SERVICE_PARAMETERS[method] or has_user_session:
		reject()

	scheme, _separator, token = frappe.get_request_header("Authorization", "").partition(" ")
	if scheme.lower() != "bearer" or not token or any(character.isspace() for character in token):
		reject()

	from oidc_verify import verify_access_token

	service_client = SERVICE_CLIENTS.get(method, IDENTITY_SYNC_CLIENT)
	verify(verify_access_token, token, audience=client_id(), allowed_azp={service_client})
	if service_client == METRICS_CLIENT:
		service_user = frappe.conf.press_metrics_user
	else:
		service_user = frappe.conf.press_identity_sync_user
	if not service_user or service_user in {"Guest", "Administrator"}:
		reject()
	enabled, user_type = frappe.db.get_value("User", service_user, ["enabled", "user_type"]) or (False, None)
	if not enabled or user_type != "Website User":
		reject()

	form_dict = frappe.form_dict.copy()
	frappe.set_user(service_user)
	frappe.local.form_dict.update(form_dict)
	frappe.local.flags.press_service_client = service_client
	if service_client == IDENTITY_SYNC_CLIENT:
		frappe.local.flags.press_identity_sync = True


def require_service(issuer: str) -> None:
	if not frappe.local.flags.press_identity_sync or issuer != configured_issuer():
		reject()


def require_metrics_client() -> None:
	"""Refuse every caller except a verified token of the metrics client (CC-P195)."""
	if frappe.local.flags.press_service_client != METRICS_CLIENT:
		reject()
