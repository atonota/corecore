"""Persist single-scope customer consent and expose bounded support operations (G-18, O-65, SA-27, SA-42)."""

from dataclasses import dataclass
import json
from html import escape
from typing import Any

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from press_tr.support import tenant_session
from press_tr.support.policy import (
	ENABLED_SUPPORT_SCOPES,
	SCOPE_VIEW,
	SUPPORT_SCOPE_FIELD,
	ConsentDenied,
	SupportScopePolicy,
	authorize,
	validate_change,
)

APPROVAL_FIELDS = ("custom_ptr_approved_by", "custom_ptr_approved_at", "custom_ptr_consent_version")
OPERATOR_FIELDS = ("custom_ptr_operator_issuer", "custom_ptr_operator_subject")
IDENTITY_LINK_DOCTYPE = "PTR Identity Link"
SESSION_MAPPING_DOCTYPE = "PTR Keycloak Session"
SESSION_MAPPING_PAGE_SIZE = 100
MAX_IDENTITY_CLAIM_LENGTH = 255
API_METHODS = (
	"press_tr.api.ops.create_support_access_on_behalf",
	"press_tr.api.support.request_access",
	"press_tr.api.support.approve_access",
	"press_tr.api.support.revoke_access",
	"press_tr.api.support.site_status",
	"press_tr.api.support.open_tenant_session",
)
SUPPORT_ROLE = "Press Support Agent"


def deny() -> None:
	frappe.throw(
		_("Valid customer consent is required for support access.", context="press_tr"),
		frappe.PermissionError,
	)


def _name(name: str) -> None:
	if not isinstance(name, str) or not name.strip() or len(name) > 140:
		deny()


def _clean_claim(raw_claim: Any) -> str:
	if not isinstance(raw_claim, str):
		deny()
	trimmed = raw_claim.strip()
	if (
		not trimmed
		or len(trimmed) > MAX_IDENTITY_CLAIM_LENGTH
		or any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed)
	):
		deny()
	return trimmed


def _read_mapping_field(container: Any, field: str) -> Any:
	if isinstance(container, dict):
		return container.get(field)
	return getattr(container, field, None)


@dataclass(frozen=True, slots=True)
class VerifiedOperatorIdentity:
	"""Verified Keycloak identity link of one support operator on Press."""

	link_name: str
	user: str
	issuer: str
	subject: str


class PressOperatorIdentityReader:
	"""Reads verified operator `iss`, `sub` and Keycloak session IDs from an injected runtime."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		return frappe if self._runtime is None else self._runtime

	def resolve_operator(self, user: str) -> VerifiedOperatorIdentity:
		if not isinstance(user, str) or not user or user in {"Guest", "Administrator"}:
			deny()
		active = self._active_runtime()
		link = active.db.get_value(
			IDENTITY_LINK_DOCTYPE,
			{"user": user},
			["name", "user", "issuer", "subject"],
			as_dict=True,
		)
		if link is None or (not isinstance(link, dict) and not hasattr(link, "issuer")):
			deny()
		linked_user = _read_mapping_field(link, "user")
		if linked_user != user:
			deny()
		link_name = _clean_claim(_read_mapping_field(link, "name"))
		issuer = _clean_claim(_read_mapping_field(link, "issuer"))
		subject = _clean_claim(_read_mapping_field(link, "subject"))
		return VerifiedOperatorIdentity(
			link_name=link_name,
			user=user,
			issuer=issuer,
			subject=subject,
		)

	def resolve_keycloak_session(self, link_name: str) -> str:
		from frappe.utils import password

		active = self._active_runtime()
		press_sid = getattr(getattr(active, "session", None), "sid", None)
		if not isinstance(press_sid, str) or not press_sid or press_sid == "Guest":
			deny()
		filters: dict[str, Any] = {"identity_link": link_name}
		while mapping_names := active.get_all(
			SESSION_MAPPING_DOCTYPE,
			filters=filters,
			pluck="name",
			order_by="name asc",
			limit=SESSION_MAPPING_PAGE_SIZE,
		):
			for mapping_name in mapping_names:
				if password.get_decrypted_password(SESSION_MAPPING_DOCTYPE, mapping_name, "press_sid") == press_sid:
					keycloak_sid = active.db.get_value(
						SESSION_MAPPING_DOCTYPE, mapping_name, "keycloak_sid"
					)
					return _clean_claim(keycloak_sid)
			if len(mapping_names) < SESSION_MAPPING_PAGE_SIZE:
				break
			filters = {**filters, "name": [">", mapping_names[-1]]}
		deny()
		return ""


def _record(doc) -> dict:
	record = doc.as_dict()
	for field in ("access_allowed_till", "custom_ptr_approved_at"):
		if record.get(field):
			record[field] = get_datetime(record[field])
	return record


def _customer_owner(team: str) -> str:
	return frappe.db.get_value("Team", team, "user")


def _support_user() -> str:
	from press.utils import get_current_team

	if frappe.session.user in {"Guest", "Administrator"} or SUPPORT_ROLE not in frappe.get_roles():
		deny()
	return get_current_team()


def _remaining_seconds(doc) -> int:
	remaining = int((get_datetime(doc.access_allowed_till) - now_datetime()).total_seconds())
	if remaining <= 0:
		deny()
	return remaining


def _take(key: str):
	"""Read and delete a single-use secret. Only the caller whose delete succeeds may use it."""
	try:
		cached_entry = frappe.cache.get_value(key)
		removed = frappe.cache.delete(frappe.cache.make_key(key))
	except Exception:
		# An unavailable cache is a refusal, not a server error.
		return None
	return cached_entry if removed == 1 else None


class PressSupportService:
	"""Coordinates single-scope customer support consents, per-request scope checks and tickets."""

	def __init__(
		self,
		*,
		identity_reader: PressOperatorIdentityReader | None = None,
		scope_policy: SupportScopePolicy | None = None,
	) -> None:
		self._identity_reader = (
			PressOperatorIdentityReader() if identity_reader is None else identity_reader
		)
		self._scope_policy = SupportScopePolicy() if scope_policy is None else scope_policy

	def _resolved_scope(self, doc) -> str | None:
		try:
			return self._scope_policy.resolve_record_scope(_record(doc))
		except (ConsentDenied, TypeError, ValueError):
			deny()
		return None

	def validate_support_access(self, doc, method=None) -> None:
		"""Guard native saves, including saves made with permission bypass flags."""
		previous = doc.get_doc_before_save()
		for field in APPROVAL_FIELDS:
			old = previous.get(field) if previous else None
			if doc.get(field) not in (old, None, "", 0) or (old and doc.get(field) != old):
				deny()
		for field in OPERATOR_FIELDS:
			if previous is None:
				if doc.get(field) not in (None, ""):
					deny()
			elif doc.get(field) != previous.get(field):
				deny()
		try:
			validate_change(
				_record(doc),
				_record(previous) if previous else None,
				actor=frappe.session.user,
				customer_owner=_customer_owner(doc.target_team),
				now=now_datetime(),
				scope_policy=self._scope_policy,
			)
			resolved_scope = self._scope_policy.resolve_record_scope(_record(doc))
		except (ConsentDenied, TypeError, ValueError):
			deny()
			return
		if resolved_scope is not None:
			doc.custom_ptr_support_scope = resolved_scope
		if previous is None:
			operator_identity = self._identity_reader.resolve_operator(frappe.session.user)
			doc.custom_ptr_operator_issuer = operator_identity.issuer
			doc.custom_ptr_operator_subject = operator_identity.subject
		if previous and previous.status == "Pending" and doc.status == "Accepted":
			doc.custom_ptr_approved_by = frappe.session.user
			doc.custom_ptr_approved_at = now_datetime()
			doc.custom_ptr_consent_version = 1

	def audit_support_access(self, doc, method=None) -> None:
		"""Write the reason and exact scope in the same transaction as the state change."""
		old = doc.get_doc_before_save()
		if old and old.status == doc.status:
			return
		self._audit(doc, "consent_" + doc.status.lower())

	def _audit(self, doc, event: str) -> None:
		# Comment is a native append operation. No session identifier or credential is logged.
		resolved_scope = self._resolved_scope(doc)
		doc.add_comment(
			"Info",
			text=escape(
				json.dumps(
					{
						"event": event,
						"consent": doc.name,
						"actor": frappe.session.user,
						"reason": doc.reason,
						"requested_by": doc.requested_by,
						"requested_team": doc.requested_team,
						"target_team": doc.target_team,
						"operator_issuer": doc.get("custom_ptr_operator_issuer"),
						"operator_subject": doc.get("custom_ptr_operator_subject"),
						"scope": resolved_scope,
						"resources": [{"site": row.document_name} for row in doc.resources],
						"administrator": bool(doc.login_as_administrator),
						"expires_at": str(doc.access_allowed_till) if doc.access_allowed_till else None,
					},
					ensure_ascii=True,
				)
			),
		)

	def request_access(
		self,
		site: str,
		reason: str,
		administrator: bool = False,
		scope: str | None = None,
	) -> dict:
		"""Create a pending single-scope request. Closed scopes are rejected on the server."""
		team = _support_user()
		_name(site)
		if not isinstance(reason, str):
			deny()
		if type(administrator) is not bool:
			deny()
		if administrator:
			# View and follow scopes never combine with or escalate to administrator access.
			if scope is not None:
				deny()
			selected_scope = None
		else:
			candidate_scope = SCOPE_VIEW if scope is None else scope
			try:
				selected_scope = self._scope_policy.require_enabled_scope(candidate_scope)
			except ConsentDenied:
				deny()
				return {}
		payload: dict[str, Any] = {
			"doctype": "Support Access",
			"status": "Pending",
			"reason": reason,
			"requested_by": frappe.session.user,
			"requested_team": team,
			"resources": [{"document_type": "Site", "document_name": site}],
			"login_as_administrator": int(administrator),
			"allowed_for": "3",
			"bench_ssh": 0,
			"site_domains": 0,
			"site_release_group": 0,
		}
		if selected_scope is not None:
			payload[SUPPORT_SCOPE_FIELD] = selected_scope
		doc = frappe.get_doc(payload)
		doc.insert()
		reply: dict[str, Any] = {"name": doc.name, "status": doc.status}
		# A request without a scope keeps the earlier reply shape. Its stored scope is view.
		if scope is not None and selected_scope is not None:
			reply["scope"] = selected_scope
		return reply

	def _customer_record(self, name: str):
		_name(name)
		doc = frappe.get_doc("Support Access", name, for_update=True)
		if frappe.session.user == "Guest" or frappe.session.user != _customer_owner(doc.target_team):
			deny()
		return doc

	def approve_access(self, name: str, allowed_for: str = "3") -> dict:
		"""Approve one pending single-scope request as the customer owner, never as its requester."""
		doc = self._customer_record(name)
		if doc.status != "Pending":
			deny()
		resolved_scope = self._resolved_scope(doc)
		doc.allowed_for = str(allowed_for)
		doc.status = "Accepted"
		doc.save()
		reply: dict[str, Any] = {
			"name": doc.name,
			"status": doc.status,
			"expires_at": str(doc.access_allowed_till),
		}
		if resolved_scope is not None:
			reply["scope"] = resolved_scope
		return reply

	def revoke_access(self, name: str) -> dict:
		"""Revoke an approved grant under the same row lock used by support reads."""
		doc = self._customer_record(name)
		if doc.status != "Accepted":
			deny()
		resolved_scope = self._resolved_scope(doc)
		doc.status = "Revoked"
		doc.save()
		reply: dict[str, Any] = {"name": doc.name, "status": doc.status}
		if resolved_scope is not None:
			reply["scope"] = resolved_scope
		return reply

	def _checked_grant(
		self,
		name: str,
		*,
		actor: str,
		team: str,
		session_check: bool = False,
		expected_scope: str | None = None,
	):
		"""Recheck one single-scope consent and the site's current owner for this use.

		Reads that return data or issue a credential lock both rows. The per-request tenant check
		reads committed rows without locks, so a busy support session does not hold Press's Site row.
		"""
		_name(name)
		lock_args = {} if session_check else {"for_update": True}
		doc = frappe.get_doc("Support Access", name, **lock_args)
		record = _record(doc)
		if session_check and record.get("status") == "Revoked":
			frappe.local.response_headers["X-Support-Consent"] = "revoked"
			deny()
		owner = _customer_owner(doc.target_team)
		if (
			record.get("custom_ptr_consent_version") != 1
			or not owner
			or record.get("custom_ptr_approved_by") != owner
			or not record.get("custom_ptr_approved_at")
		):
			deny()
		stored_issuer = _clean_claim(record.get("custom_ptr_operator_issuer"))
		stored_subject = _clean_claim(record.get("custom_ptr_operator_subject"))
		operator_identity = self._identity_reader.resolve_operator(actor)
		if (stored_issuer, stored_subject) != (operator_identity.issuer, operator_identity.subject):
			deny()
		try:
			rows = record.get("resources", [])
			if len(rows) != 1:
				deny()
			site = rows[0]["document_name"]
			grant_scope = self._scope_policy.resolve_record_scope(record)
			if grant_scope not in ENABLED_SUPPORT_SCOPES:
				deny()
			if expected_scope is not None and grant_scope != expected_scope:
				deny()
			authorize(
				record,
				actor=actor,
				team=team,
				site=site,
				administrator=False,
				now=now_datetime(),
				scope=grant_scope,
				scope_policy=self._scope_policy,
			)
		except (ConsentDenied, TypeError, ValueError, KeyError):
			deny()
			return None, None, ""
		# Check current ownership too. A transferred site never inherits its old customer's consent.
		resource = frappe.get_doc("Site", site, **lock_args)
		if resource.team != doc.target_team:
			deny()
		return doc, resource, str(grant_scope)

	def site_status(self, name: str) -> dict:
		"""Read the approved site's name and status, with a fresh consent and scope check."""
		team = _support_user()
		doc, resource, _grant_scope = self._checked_grant(name, actor=frappe.session.user, team=team)
		self._audit(doc, "site_status_read")
		return {"site": resource.name, "status": resource.status}

	def _bound_grant(self, prefix: str, secret, site, *, single_use: bool):
		try:
			key = tenant_session.storage_key(prefix, secret)
			_name(site)
			record = _take(key) if single_use else frappe.cache.get_value(key)
			bound = tenant_session.match(record, site=site)
		except ConsentDenied:
			deny()
			return {}, None, None, ""
		# A requester who left the support role loses every open session at the next check.
		if SUPPORT_ROLE not in frappe.get_roles(bound["actor"]):
			deny()
		doc, resource, grant_scope = self._checked_grant(
			bound["consent"],
			actor=bound["actor"],
			team=bound["team"],
			session_check=not single_use,
			expected_scope=bound["scope"],
		)
		return bound, doc, resource, grant_scope

	def open_tenant_session(self, name: str) -> dict:
		"""Issue a single-use ticket bound to the consented site and its single active scope."""
		team = _support_user()
		operator_identity = self._identity_reader.resolve_operator(frappe.session.user)
		keycloak_sid = self._identity_reader.resolve_keycloak_session(operator_identity.link_name)
		doc, resource, grant_scope = self._checked_grant(name, actor=frappe.session.user, team=team)
		self._audit(doc, "tenant_session_opened")
		ticket = tenant_session.new_secret()
		frappe.cache.set_value(
			tenant_session.storage_key(tenant_session.TICKET_PREFIX, ticket),
			tenant_session.binding(
				consent=doc.name,
				site=resource.name,
				actor=frappe.session.user,
				team=team,
				keycloak_sid=keycloak_sid,
				scope=grant_scope,
			),
			expires_in_sec=tenant_session.TICKET_SECONDS,
		)
		return {
			"site": resource.name,
			"scope": grant_scope,
			"ticket": ticket,
			"expires_in": tenant_session.TICKET_SECONDS,
		}

	def redeem_tenant_session(self, ticket: str, site: str) -> dict:
		"""Exchange a ticket, once, for a session key bound to the consented site and scope."""
		bound, doc, resource, grant_scope = self._bound_grant(
			tenant_session.TICKET_PREFIX, ticket, site, single_use=True
		)
		session_key = tenant_session.new_secret()
		remaining = _remaining_seconds(doc)
		# The key's lifetime only cleans up storage. Every check rereads the consent itself.
		frappe.cache.set_value(
			tenant_session.storage_key(tenant_session.SESSION_PREFIX, session_key),
			bound,
			expires_in_sec=remaining,
		)
		return {
			"consent": doc.name,
			"consent_version": int(doc.custom_ptr_consent_version),
			"scope": grant_scope,
			"operator_issuer": _clean_claim(doc.custom_ptr_operator_issuer),
			"operator_subject": _clean_claim(doc.custom_ptr_operator_subject),
			"keycloak_session_id": _clean_claim(bound["keycloak_sid"]),
			"site": resource.name,
			"expires_in": remaining,
			"session_key": session_key,
		}

	def check_tenant_session(self, session_key: str, site: str) -> dict:
		"""Confirm, for one tenant request, that the session's consent and scope remain active."""
		_bound, doc, _resource, grant_scope = self._bound_grant(
			tenant_session.SESSION_PREFIX, session_key, site, single_use=False
		)
		return {"consent": doc.name, "scope": grant_scope, "expires_in": _remaining_seconds(doc)}


def _default_support_service() -> PressSupportService:
	return PressSupportService()


def validate_support_access(doc, method=None) -> None:
	"""Guard native saves, including saves made with permission bypass flags."""
	_default_support_service().validate_support_access(doc, method=method)


def audit_support_access(doc, method=None) -> None:
	"""Write the reason and exact scope in the same transaction as the state change."""
	_default_support_service().audit_support_access(doc, method=method)


def request_access(
	site: str,
	reason: str,
	administrator: bool = False,
	scope: str | None = None,
) -> dict:
	"""Create a pending request. This does not create a tenant login session."""
	return _default_support_service().request_access(site, reason, administrator, scope=scope)


def approve_access(name: str, allowed_for: str = "3") -> dict:
	"""Approve one pending request as the customer owner, never as its requester."""
	return _default_support_service().approve_access(name, allowed_for)


def revoke_access(name: str) -> dict:
	"""Revoke an approved grant under the same row lock used by support reads."""
	return _default_support_service().revoke_access(name)


def site_status(name: str) -> dict:
	"""Read the approved site's name and status, with a fresh consent check and audit."""
	return _default_support_service().site_status(name)


def open_tenant_session(name: str) -> dict:
	"""Issue a single-use ticket for the consented site. The opening and its reason are audited first."""
	return _default_support_service().open_tenant_session(name)


def redeem_tenant_session(ticket: str, site: str) -> dict:
	"""Exchange a ticket, once, for a session key that the named tenant site presents on every request."""
	return _default_support_service().redeem_tenant_session(ticket, site)


def check_tenant_session(session_key: str, site: str) -> dict:
	"""Confirm, for one tenant request, that the session's consent is still approved and unexpired."""
	return _default_support_service().check_tenant_session(session_key, site)


def enforce_support_routes(target) -> None:
	"""Keep support identities away from native Press's unbound consent shortcuts."""
	from frappe.handler import logout

	if "Press Support Agent" not in frappe.get_roles():
		return
	request = getattr(frappe.local, "request", None)
	# This existing authenticated, no-store page supplies Frappe's browser CSRF token.
	# A resolved RPC target must never become allowed merely because of its page path.
	if (
		target is None
		and request is not None
		and request.method in {"GET", "HEAD"}
		and request.path.rstrip("/") == "/account-deletion"
	):
		return
	allowed = {logout, *(frappe.get_attr(name) for name in API_METHODS)}
	if target not in allowed:
		deny()


class SiteSupportPolicy:
	"""Preserve customer team and internal worker login while closing support SID issuance."""

	def _require_native_login_actor(self):
		actor = frappe.session.user
		if actor == "Administrator":
			# execute_job creates local.job in the worker. HTTP input cannot create it.
			# Reject HTTP even if an in-process caller has left a job marker behind.
			if getattr(frappe.local, "request", None) is None and getattr(frappe.local, "job", None):
				return
			deny()
		if actor == "Guest" or "Press Support Agent" in frappe.get_roles():
			deny()
		if actor != _customer_owner(self.team) and not frappe.db.exists(
			"Team Member",
			{"parent": self.team, "parenttype": "Team", "parentfield": "team_members", "user": actor},
		):
			deny()

	def get_login_sid(self, user: str = "Administrator"):
		self._require_native_login_actor()
		return super().get_login_sid(user=user)

	def get_sid_from_agent(self, user: str):
		self._require_native_login_actor()
		return super().get_sid_from_agent(user)
