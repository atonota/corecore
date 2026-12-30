# SPDX-License-Identifier: AGPL-3.0
"""CC-P225: erase a closed tenant's backups, keys and Keycloak clients after retention.

An organization closure (CC-30) stops access. The archive step (CC-P224) backs up and archives the
tenant's sites and writes ``delete_on`` and ``legal_hold`` on the ``PTR Organization Closure``
record. This module runs the last step. An operator starts it by hand for one closure through
``press_tr.api.tenant_erasure.erase_closed_tenant``. No scheduled job runs it. The endpoint and
``TenantErasure.run`` refuse every request while the real erasure setting in Press Settings is off.

The erasure runs only when all of these are true:

- the deletion date has passed: ``delete_on`` is set and today is after it,
- the closure has no legal hold,
- the team is still closed, and every site of the team is archived.

Otherwise it deletes nothing and returns the reason. When it runs, it deletes:

- the offsite backup files of every site and marks those backups unavailable,
- the server-side backups: database snapshots and the archived site folders on each server,
- the Password rows and the encryption keys in each site's configuration,
- the tenant's Keycloak clients (``site-<slug>`` and ``site-<slug>-service``) and audience scope.

Billing records are not touched. At the end a ``PTR Tenant Erasure`` record keeps an HMAC-signed
confirmation. A repeated run returns that record and deletes nothing again.
"""

import hashlib
import hmac
import json
import re
from datetime import date, datetime
from urllib.parse import quote

import frappe
from frappe import _

from press_tr.backup_keys import KEY_FIELDS

CLOSURE_DOCTYPE = "PTR Organization Closure"
CONFIRMATION_DOCTYPE = "PTR Tenant Erasure"
OPERATOR_ROLE = "System Manager"
ARCHIVED = "Archived"
PAGE_SIZE = 500
# Off by default. While it is off no tenant is erased, by hand or otherwise (CC-P760).
REAL_ERASURE_SETTING = "custom_ptr_real_erasure_enabled"
# The setting stays off until each part registers itself in this hook: the customer can withdraw
# the closure, the company admin can download the site backup, and the erasure email is sent.
READY_HOOK = "ptr_real_erasure_ready"
REQUIRED_PARTS = ("withdrawal", "download", "final_email")
# Site configuration keys that name the tenant's Keycloak clients (see the tenant site compose file).
CLIENT_KEYS = ("keycloak_client_id", "keycloak_service_client_id")
TENANT_CLIENT = re.compile(r"site-[a-z0-9]+(?:-[a-z0-9]+)*")
SIGNATURE_CONTEXT = b"press_tr.tenant_erasure.v1"
REMOTE_FILE_FIELDS = (
	"remote_database_file",
	"remote_private_file",
	"remote_public_file",
	"remote_config_file",
)

# Refusal reasons. The erasure changes nothing when it returns one of them.
LEGAL_HOLD = "legal_hold"
NOT_DUE = "not_due"
REOPENED = "reopened"
SITE_NOT_ARCHIVED = "site_not_archived"


def as_date(stored) -> date | None:
	if isinstance(stored, datetime):
		return stored.date()
	if isinstance(stored, date):
		return stored
	if isinstance(stored, str) and stored:
		return date.fromisoformat(stored[:10])
	return None


def real_erasure_enabled() -> bool:
	return bool(frappe.db.get_single_value("Press Settings", REAL_ERASURE_SETTING))


def refuse_while_turned_off() -> None:
	if not real_erasure_enabled():
		frappe.throw(
			_("Real tenant erasure is turned off in Press Settings. Nothing was erased.", context="press_tr"),
			frappe.PermissionError,
		)


def ready_parts() -> list[str]:
	return frappe.get_hooks(READY_HOOK)


def validate_real_erasure_setting(doc, method=None) -> None:
	"""Press Settings validate hook: real erasure cannot be turned on before its parts work."""
	if not doc.get(REAL_ERASURE_SETTING):
		return
	missing = [part for part in REQUIRED_PARTS if part not in ready_parts()]
	if missing:
		frappe.throw(
			_("Real tenant erasure cannot be turned on yet. Missing: {0}.", context="press_tr").format(
				", ".join(missing)
			)
		)


def canonical(payload: dict) -> bytes:
	return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()


class ConfirmationSigner:
	"""Sign an erasure confirmation with a key derived from the Press site's encryption key."""

	def __init__(self, secret: str):
		if not secret:
			raise ValueError("A signing secret is required.")
		self.key = hmac.digest(secret.encode(), SIGNATURE_CONTEXT, "sha256")

	def sign(self, payload: dict) -> str:
		return hmac.digest(self.key, canonical(payload), "sha256").hex()

	def verify(self, payload: dict, signature: str) -> bool:
		return isinstance(signature, str) and hmac.compare_digest(self.sign(payload), signature)


class FrappeErasureStore:
	"""Reads the closure, the team's sites and writes the confirmation record."""

	def lock_closure(self, closure: str):
		return frappe.db.get_value(
			CLOSURE_DOCTYPE,
			closure,
			["name", "team", "organization_id", "delete_on", "legal_hold"],
			as_dict=True,
			for_update=True,
		)

	def team_enabled(self, team: str) -> bool:
		return bool(frappe.db.get_value("Team", team, "enabled"))

	def sites(self, team: str) -> list[dict]:
		"""Every site of the team, archived or not. Press renames an archived site, the team stays."""
		return list(pages("Site", {"team": team}, ["name", "status", "server"]))

	def confirmation(self, closure: str):
		return frappe.db.get_value(
			CONFIRMATION_DOCTYPE, {"closure": closure}, ["name", "signature"], as_dict=True
		)

	def write_confirmation(self, payload: dict, signature: str) -> str:
		doc = frappe.get_doc(
			{
				"doctype": CONFIRMATION_DOCTYPE,
				"closure": payload["closure"],
				"team": payload["team"],
				"organization_id": payload["organization_id"],
				"erased_at": payload["erased_at"],
				"erased_by": payload["erased_by"],
				"details": json.dumps(payload["details"], sort_keys=True),
				"signature": signature,
			}
		)
		# The endpoint allows only System Manager, the role that may create this record.
		doc.insert()
		return doc.name


def pages(doctype: str, filters: dict, fields: list[str]):
	"""Read a list page by page, ordered by name, so a large team never loads one huge list."""
	last = None
	while True:
		page_filters = dict(filters)
		if last is not None:
			page_filters["name"] = [">", last]
		rows = frappe.get_all(
			doctype, filters=page_filters, fields=fields, order_by="name asc", limit=PAGE_SIZE
		)
		yield from rows
		if len(rows) < PAGE_SIZE:
			return
		last = rows[-1]["name"]


class PressOffsiteBackups:
	"""Delete the offsite backup files of the sites with Press's own Remote File helper."""

	def __init__(self, delete_remote_objects):
		self.delete_remote_objects = delete_remote_objects

	def delete(self, sites: list[str]) -> dict:
		backups, files = [], set()
		for row in pages("Site Backup", {"site": ["in", sites], "offsite": 1}, ["name", *REMOTE_FILE_FIELDS]):
			backups.append(row["name"])
			files.update(row[field] for field in REMOTE_FILE_FIELDS if row.get(field))
		# Only backup files go to the helper. It knows the backup buckets and no other bucket.
		removed = self.delete_remote_objects(sorted(files)) or []
		for name in backups:
			frappe.db.set_value("Site Backup", name, "files_availability", "Unavailable")
		return {"offsite_backups": len(backups), "remote_files": len(removed)}


class PressServerBackups:
	"""Delete the server-side backups: snapshots and the archived site folders on each server.

	Press archives a site with ``bench drop-site --archived-sites-path archived``. The site folder
	with its local backups moves to ``sites/archived`` on the server. The forced Press cleanup
	removes that folder. CC-P224 archives a site only after its offsite copy is verified.
	"""

	def delete(self, sites: list[dict]) -> dict:
		names = [site["name"] for site in sites]
		for name in names:
			frappe.get_doc("Site", name).delete_physical_backups()
		servers = sorted({site["server"] for site in sites if site.get("server")})
		for server in servers:
			frappe.get_doc("Server", server).cleanup_unused_files(force=True)
		local = [row["name"] for row in pages("Site Backup", {"site": ["in", names], "offsite": 0}, ["name"])]
		for name in local:
			frappe.db.set_value("Site Backup", name, "files_availability", "Unavailable")
		return {"servers": servers, "server_backups": len(local)}


class PressSiteSecrets:
	"""Read the tenant's client names and delete passwords and keys from the site configuration."""

	def rows(self, sites: list[str]) -> list[dict]:
		return list(
			pages(
				"Site Config",
				{"parent": ["in", sites], "parenttype": "Site"},
				["name", "key", "value", "type"],
			)
		)

	def client_ids(self, sites: list[str]) -> list[str]:
		"""The browser client names. The service client is the same name with ``-service``."""
		names = set()
		for row in self.rows(sites):
			configured = row.get("value")
			if (
				row["key"] in CLIENT_KEYS
				and isinstance(configured, str)
				and TENANT_CLIENT.fullmatch(configured)
			):
				names.add(configured.removesuffix("-service"))
		return sorted(names)

	def delete(self, sites: list[str]) -> int:
		names = [
			row["name"] for row in self.rows(sites) if row["type"] == "Password" or row["key"] in KEY_FIELDS
		]
		if names:
			frappe.db.delete("Site Config", {"name": ["in", names], "parenttype": "Site"})
		return len(names)


class KeycloakTenantClients:
	"""Delete the tenant's clients through the Keycloak admin API with a service account token.

	The Press site configuration names that service account: ``keycloak_admin_client_id`` and
	``keycloak_admin_client_secret``. The account needs the ``manage-clients`` realm role.
	"""

	TIMEOUT = 15

	def __init__(self, http, conf, token_url: str):
		self.http = http
		self.conf = conf
		self.token_url = token_url
		self.token = None

	def admin_url(self) -> str:
		base = (self.conf.get("keycloak_internal_url") or self.conf.get("keycloak_public_url") or "").rstrip(
			"/"
		)
		realm = self.conf.get("keycloak_realm")
		if not base or not realm:
			unavailable()
		return f"{base}/admin/realms/{realm}"

	def prepare(self) -> None:
		"""Get a token before anything is deleted, so a missing account stops the whole run."""
		client_id = self.conf.get("keycloak_admin_client_id")
		secret = self.conf.get("keycloak_admin_client_secret")
		if not client_id or not secret:
			unavailable()
		response = self.http.post(
			self.token_url,
			data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret},
			timeout=self.TIMEOUT,
			allow_redirects=False,
		)
		if response.status_code != 200:
			unavailable()
		self.token = response.json()["access_token"]
		self.base = self.admin_url()

	def call(self, method: str, path: str, params=None, expected=(200,)):
		response = self.http.request(
			method,
			self.base + path,
			params=params,
			headers={"Authorization": f"Bearer {self.token}"},
			timeout=self.TIMEOUT,
			allow_redirects=False,
		)
		if response.status_code not in expected:
			frappe.throw(
				_("Keycloak refused the request {0} {1}. HTTP {2}.", context="press_tr").format(
					method, path, response.status_code
				)
			)
		return response

	def delete(self, client_ids: list[str]) -> list[str]:
		removed = []
		for client_id in client_ids:
			for name in (client_id, f"{client_id}-service"):
				found = self.call("GET", "/clients", params={"clientId": name, "search": "false"}).json()
				for client in found:
					if client.get("clientId") == name:
						self.call("DELETE", f"/clients/{quote(client['id'], safe='')}", expected=(204, 404))
						removed.append(name)
			scope = f"aud-{client_id}"
			for client_scope in self.call("GET", "/client-scopes").json():
				if client_scope.get("name") == scope:
					self.call(
						"DELETE", f"/client-scopes/{quote(client_scope['id'], safe='')}", expected=(204, 404)
					)
		return sorted(set(removed))


def unavailable():
	frappe.throw(
		_(
			"Set the Keycloak admin service account for this Press site before erasing a tenant.",
			context="press_tr",
		)
	)


class TenantErasure:
	"""Erase one closed tenant whose retention has ended and that has no legal hold."""

	def __init__(self, store, offsite, server, secrets, identity, signer, clock, user):
		self.store = store
		self.offsite = offsite
		self.server = server
		self.secrets = secrets
		self.identity = identity
		self.signer = signer
		self.clock = clock
		self.user = user

	def run(self, closure: str) -> dict:
		refuse_while_turned_off()
		record = self.store.lock_closure(closure)
		if not record:
			frappe.throw(_("The organization closure {0} was not found.", context="press_tr").format(closure))
		existing = self.store.confirmation(closure)
		if existing:
			return {"closure": closure, "erased": True, "repeated": True, "confirmation": existing.name}
		now = self.clock()
		sites = self.store.sites(record.team)
		reason = self.refusal(record, sites, now)
		if reason:
			return {"closure": closure, "erased": False, "reason": reason}

		names = [site["name"] for site in sites]
		client_ids = self.secrets.client_ids(names)
		self.identity.prepare()
		offsite = self.offsite.delete(names)
		server = self.server.delete(sites)
		secrets = self.secrets.delete(names)
		clients = self.identity.delete(client_ids)
		payload = {
			"closure": closure,
			"team": record.team,
			"organization_id": record.organization_id,
			"erased_at": now,
			"erased_by": self.user,
			"details": {
				"sites": names,
				**offsite,
				**server,
				"site_secrets": secrets,
				"keycloak_clients": clients,
			},
		}
		signature = self.signer.sign(payload)
		name = self.store.write_confirmation(payload, signature)
		return {"closure": closure, "erased": True, "repeated": False, "confirmation": name}

	def refusal(self, record, sites: list[dict], now: datetime) -> str | None:
		if record.legal_hold:
			return LEGAL_HOLD
		delete_on = as_date(record.delete_on)
		if delete_on is None or now.date() <= delete_on:
			return NOT_DUE
		if self.store.team_enabled(record.team):
			return REOPENED
		if any(site.get("status") != ARCHIVED for site in sites):
			return SITE_NOT_ARCHIVED
		return None


def tenant_erasure() -> TenantErasure:
	"""Build the erasure with Press's real services."""
	import requests
	from frappe.utils import now_datetime
	from frappe.utils.password import get_encryption_key
	from press.press.doctype.remote_file.remote_file import delete_remote_backup_objects

	from press_tr.press_identity.oidc import server_endpoint

	return TenantErasure(
		store=FrappeErasureStore(),
		offsite=PressOffsiteBackups(delete_remote_backup_objects),
		server=PressServerBackups(),
		secrets=PressSiteSecrets(),
		identity=KeycloakTenantClients(requests, frappe.conf, server_endpoint("token")),
		signer=ConfirmationSigner(get_encryption_key()),
		clock=now_datetime,
		user=frappe.session.user,
	)


def verify_confirmation(name: str) -> bool:
	"""Check the signature of a stored confirmation record."""
	from frappe.utils.password import get_encryption_key

	doc = frappe.get_doc(CONFIRMATION_DOCTYPE, name)
	payload = {
		"closure": doc.closure,
		"team": doc.team,
		"organization_id": doc.organization_id,
		"erased_at": doc.erased_at,
		"erased_by": doc.erased_by,
		"details": json.loads(doc.details),
	}
	return ConfirmationSigner(get_encryption_key()).verify(payload, doc.signature)
