"""Reads site settings. Keys are listed in docs/sozlesmeler.md, section 8. Secrets stay in site config (G-9)."""

import frappe
from frappe import _
from frappe.utils import cint

from platform_core.identity import helpers
from platform_core.identity.exceptions import KeycloakSettingsMissing

REQUIRED = (
	"keycloak_public_url",
	"keycloak_client_id",
	"keycloak_client_secret",
	"identity_brand_name",
	"platform_panel_url",
)
# Another standard OIDC provider signs in with the same client settings (decision 0046).
OTHER_PROVIDER_REQUIRED = tuple(key for key in REQUIRED if key != "keycloak_public_url")
OIDC_ISSUER_KEY = "identity_oidc_issuer"
DEFAULT_REALM = "platform"
DEFAULT_SERVICE_AZP = ("identity-sync",)
TECHNICAL_NAME = "atonota_login"


def realm() -> str:
	return frappe.conf.get("keycloak_realm") or DEFAULT_REALM


def other_issuer() -> str:
	"""Issuer of another standard OIDC provider, or an empty text. Empty means idpass, the default."""
	configured = frappe.conf.get(OIDC_ISSUER_KEY)
	return str(configured).strip() if configured else ""


def _extra_hosts() -> frozenset[str]:
	"""Hosts besides the issuer's own that the server may call for the token and the signing keys."""
	configured = frappe.conf.get("identity_oidc_extra_hosts")
	hosts = configured if isinstance(configured, list) else []
	return frozenset(host.strip().lower() for host in hosts if isinstance(host, str) and host.strip())


def issuer() -> str:
	"""Only the `iss` value. The login hook does not need every setting."""
	if other := other_issuer():
		return other
	public_url = frappe.conf.get("keycloak_public_url")
	if not public_url:
		frappe.throw(
			_("Keycloak settings are missing: {0}", context="platform_core.identity").format(
				"keycloak_public_url"
			),
			KeycloakSettingsMissing,
		)
	return helpers.issuer_url(public_url, realm())


def brand_name() -> str:
	"""Visible product name. The deploy step writes it from brand.env (AJA-1061).

	Without the setting the technical name is shown, never an invented brand.
	"""
	return (frappe.conf.get("identity_brand_name") or "").strip() or TECHNICAL_NAME


def keycloak_only() -> bool:
	return bool(cint(frappe.conf.get("identity_keycloak_only")))


def get() -> frappe._dict:
	"""All identity settings, validated."""
	conf = frappe.conf
	other = other_issuer()
	missing = [key for key in (OTHER_PROVIDER_REQUIRED if other else REQUIRED) if not conf.get(key)]
	if missing:
		frappe.throw(
			_("Keycloak settings are missing: {0}", context="platform_core.identity").format(
				", ".join(missing)
			),
			KeycloakSettingsMissing,
		)
	# The idpass addresses stay empty with another provider: no code can call idpass by mistake.
	public_url = "" if other else conf.keycloak_public_url.rstrip("/")
	internal_url = "" if other else (conf.get("keycloak_internal_url") or public_url).rstrip("/")
	azp = conf.get("identity_service_azp") or list(DEFAULT_SERVICE_AZP)
	if isinstance(azp, str):
		azp = [azp]
	return frappe._dict(
		public_url=public_url,
		internal_url=internal_url,
		realm=realm(),
		client_id=conf.keycloak_client_id,
		client_secret=conf.keycloak_client_secret,
		brand_name=conf.identity_brand_name,
		panel_url=conf.platform_panel_url,
		issuer=other or helpers.issuer_url(public_url, realm()),
		other_provider=bool(other),
		extra_hosts=_extra_hosts(),
		service_azp=frozenset(azp),
		keycloak_only=keycloak_only(),
	)
