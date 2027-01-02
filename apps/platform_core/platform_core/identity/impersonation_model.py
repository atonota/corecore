# SPDX-License-Identifier: MIT
"""Constants, value objects and ports of consent-bound impersonation (SA-28, SA-44, CC-P231).

`platform_core.identity.impersonation` re-exports every name, so callers keep that import path.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
import math
from typing import Protocol

from platform_core.identity import support_access

SUPPORT_SESSION_ROLE = "PLT Support Session"
SUPPORT_SESSION_DOCTYPE = "PLT Support Session"
IMPERSONATE_SCOPE = "user_impersonate"
IMPERSONATION_CACHE_PREFIX = "plt_support_impersonation:"
CONSENT_KEY_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}consent:"
CONSENT_PAIR_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}pair:"
CONSENT_USER_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}user:"
CONSENT_SIDS_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}sids:"
# Redis sets. The two list keys above held a list that each request read and wrote back, so two
# requests at once could lose an entry. They are only read now, for entries written before the change.
CONSENT_USER_SET_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}user_set:"
CONSENT_SIDS_SET_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}sids_set:"
REVOKE_RECORDED_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}revoke_recorded:"
BINDING_SID_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}sid:"
REVOKED_SID_PREFIX = f"{IMPERSONATION_CACHE_PREFIX}revoked:"

ACTIVE_STATUS = "Active"
REVOKED_STATUS = "Revoked"
TRANSLATION_CONTEXT = "platform_core.identity"
DEFAULT_CONSENT_SECONDS = 1800
MAX_CONSENT_SECONDS = 24 * 3600
REVOKED_TOMBSTONE_SECONDS = 86400
MAX_IDENTIFIER_LENGTH = 140
MAX_REASON_LENGTH = 2000

PRIVILEGED_TARGET_ROLES = frozenset({"Administrator", "System Manager"})
INTERNAL_AUDIT_DOCTYPES = frozenset(
	{
		"Activity Log",
		"Access Log",
		"Error Log",
		"Notification Log",
		"Permission Log",
		"PLT Support Session",
		"Sessions",
		"Version",
	}
)
RESTRICTED_WRITE_DOCTYPES = support_access.RESTRICTED_DOCTYPES | frozenset(
	{
		"API Key",
		# The only copy of what the session deleted. Frappe itself adds it without a document event.
		"Deleted Document",
		"PLT Service Key",
		"PLT Role Change",
		"PLT Organization Membership",
	}
)
FORBIDDEN_IMPERSONATED_METHODS = frozenset(
	{
		"frappe.core.doctype.user.user.impersonate",
		"frappe.realtime.get_user_info",
		"platform_core.api.access.create_api_key",
		"platform_core.api.access.revoke_api_key",
		"platform_core.api.ai.issue_agent_token",
		# These three show user names and IP addresses. The operator has an own report without them.
		"platform_core.api.access.list_ai_action_logs",
		"platform_core.api.access.list_audit_records",
		"platform_core.api.access.export_audit_records",
		# The operator acts as the administrator here and must not decide on the operator's own access.
		"platform_core.api.support_consent.allow_operator_audit_report",
		"platform_core.api.support_consent.revoke_operator_audit_report",
	}
)

_recording_impersonation_audit: ContextVar[bool] = ContextVar(
	"recording_impersonation_audit", default=False
)


def _clean_text(raw_text: object, *, max_length: int, allow_newlines: bool = False) -> str | None:
	if not isinstance(raw_text, str):
		return None
	trimmed = raw_text.strip()
	if not trimmed or len(trimmed) > max_length:
		return None
	for character in trimmed:
		code = ord(character)
		if code == 127:
			return None
		if code < 32 and not (allow_newlines and character in {"\n", "\t"}):
			return None
	return trimmed


def _finite_timestamp(raw_epoch: object) -> float | None:
	if isinstance(raw_epoch, bool) or not isinstance(raw_epoch, int | float) or not math.isfinite(raw_epoch):
		return None
	return float(raw_epoch)


def normalize_scope_tokens(raw_scope: object) -> tuple[str, ...]:
	"""Extract canonical support scope tokens from a sequence or newline-separated scope text."""
	entries: Sequence[object]
	if isinstance(raw_scope, str):
		entries = [line.strip() for line in raw_scope.splitlines() if line.strip()]
	elif isinstance(raw_scope, list | tuple | set | frozenset):
		entries = list(raw_scope)
	else:
		return ()
	collected: list[str] = []
	for entry in entries:
		if not isinstance(entry, str):
			continue
		token = entry.strip()
		if token in {"impersonate", IMPERSONATE_SCOPE}:
			token = IMPERSONATE_SCOPE
		if token and token not in collected:
			collected.append(token)
	return tuple(collected)


@dataclass(frozen=True, slots=True)
class ImpersonationConsent:
	"""Explicit, revocable target-user consent bound to one tenant `PLT Support Session`."""

	consent_id: str
	site: str
	support_session: str
	target_user: str
	consented_at: float
	expires_at: float
	status: str
	revoked_at: float | None = None
	revoked_by: str | None = None

	def is_active_at(self, current_epoch: float) -> bool:
		return (
			self.status == ACTIVE_STATUS
			and self.revoked_at is None
			and self.consented_at <= current_epoch < self.expires_at
		)

	def to_dict(self) -> dict[str, object]:
		return {
			"consent_id": self.consent_id,
			"site": self.site,
			"support_session": self.support_session,
			"target_user": self.target_user,
			"consented_at": self.consented_at,
			"expires_at": self.expires_at,
			"status": self.status,
			"revoked_at": self.revoked_at,
			"revoked_by": self.revoked_by,
		}

	@classmethod
	def from_dict(cls, payload: object) -> ImpersonationConsent | None:
		if not isinstance(payload, Mapping):
			return None
		consent_id = _clean_text(payload.get("consent_id"), max_length=MAX_IDENTIFIER_LENGTH)
		site_name = _clean_text(payload.get("site"), max_length=MAX_IDENTIFIER_LENGTH)
		support_record = _clean_text(payload.get("support_session"), max_length=MAX_IDENTIFIER_LENGTH)
		target_user = _clean_text(payload.get("target_user"), max_length=MAX_IDENTIFIER_LENGTH)
		consented_at = _finite_timestamp(payload.get("consented_at"))
		expires_at = _finite_timestamp(payload.get("expires_at"))
		status = payload.get("status")
		if (
			not consent_id
			or not site_name
			or not support_record
			or not target_user
			or consented_at is None
			or expires_at is None
			or status not in {ACTIVE_STATUS, REVOKED_STATUS}
		):
			return None
		raw_revoked_at = payload.get("revoked_at")
		revoked_at = _finite_timestamp(raw_revoked_at) if raw_revoked_at is not None else None
		if raw_revoked_at is not None and revoked_at is None:
			return None
		raw_revoked_by = payload.get("revoked_by")
		revoked_by = (
			_clean_text(raw_revoked_by, max_length=MAX_IDENTIFIER_LENGTH)
			if raw_revoked_by is not None
			else None
		)
		return cls(
			consent_id=consent_id,
			site=site_name,
			support_session=support_record,
			target_user=target_user,
			consented_at=consented_at,
			expires_at=expires_at,
			status=str(status),
			revoked_at=revoked_at,
			revoked_by=revoked_by,
		)


@dataclass(frozen=True, slots=True)
class SupportSessionSnapshot:
	"""Stored `PLT Support Session` record attributes needed for consent validation."""

	record_name: str
	site: str
	press_consent: str
	consent_version: int
	operator_issuer: str
	operator_subject: str
	keycloak_session_id: str
	scopes: tuple[str, ...]
	expires_at: float
	ended: bool


@dataclass(frozen=True, slots=True)
class ActiveSupportBinding:
	"""Live server-side support session binding of an operator cookie session."""

	sid: str
	site: str
	support_user: str
	record_name: str
	press_consent: str
	consent_version: int
	session_key: str
	operator_issuer: str
	operator_subject: str
	keycloak_session_id: str
	scopes: tuple[str, ...]
	ends_at: float


@dataclass(frozen=True, slots=True)
class ActiveImpersonationBinding:
	"""Server-side binding of one open consent-based impersonation session."""

	sid: str
	site: str
	support_session: str
	press_consent: str
	consent_version: int
	session_key: str
	user_consent_id: str
	impersonated_by: str
	target_user: str
	operator_issuer: str
	operator_subject: str
	keycloak_session_id: str
	reason: str
	started_at: float
	ends_at: float

	def to_dict(self) -> dict[str, object]:
		return {
			"sid": self.sid,
			"site": self.site,
			"support_session": self.support_session,
			"press_consent": self.press_consent,
			"consent_version": self.consent_version,
			"session_key": self.session_key,
			"user_consent_id": self.user_consent_id,
			"impersonated_by": self.impersonated_by,
			"target_user": self.target_user,
			"operator_issuer": self.operator_issuer,
			"operator_subject": self.operator_subject,
			"keycloak_session_id": self.keycloak_session_id,
			"reason": self.reason,
			"started_at": self.started_at,
			"ends_at": self.ends_at,
		}

	@classmethod
	def from_dict(cls, payload: object) -> ActiveImpersonationBinding | None:
		if not isinstance(payload, Mapping):
			return None
		sid = _clean_text(payload.get("sid"), max_length=MAX_IDENTIFIER_LENGTH)
		site_name = _clean_text(payload.get("site"), max_length=MAX_IDENTIFIER_LENGTH)
		support_record = _clean_text(payload.get("support_session"), max_length=MAX_IDENTIFIER_LENGTH)
		press_consent = _clean_text(payload.get("press_consent"), max_length=MAX_IDENTIFIER_LENGTH)
		consent_version = payload.get("consent_version")
		session_key = _clean_text(payload.get("session_key"), max_length=MAX_IDENTIFIER_LENGTH)
		user_consent_id = _clean_text(payload.get("user_consent_id"), max_length=MAX_IDENTIFIER_LENGTH)
		impersonated_by = _clean_text(payload.get("impersonated_by"), max_length=MAX_IDENTIFIER_LENGTH)
		target_user = _clean_text(payload.get("target_user"), max_length=MAX_IDENTIFIER_LENGTH)
		operator_issuer = _clean_text(payload.get("operator_issuer"), max_length=255)
		operator_subject = _clean_text(payload.get("operator_subject"), max_length=255)
		keycloak_sid = _clean_text(payload.get("keycloak_session_id"), max_length=255)
		reason_text = _clean_text(
			payload.get("reason"), max_length=MAX_REASON_LENGTH, allow_newlines=True
		)
		started_at = _finite_timestamp(payload.get("started_at"))
		ends_at = _finite_timestamp(payload.get("ends_at"))
		if (
			not sid
			or not site_name
			or not support_record
			or not press_consent
			or type(consent_version) is not int
			or consent_version < 1
			or not session_key
			or not user_consent_id
			or not impersonated_by
			or not target_user
			or not operator_issuer
			or not operator_subject
			or not keycloak_sid
			or not reason_text
			or started_at is None
			or ends_at is None
		):
			return None
		return cls(
			sid=sid,
			site=site_name,
			support_session=support_record,
			press_consent=press_consent,
			consent_version=consent_version,
			session_key=session_key,
			user_consent_id=user_consent_id,
			impersonated_by=impersonated_by,
			target_user=target_user,
			operator_issuer=operator_issuer,
			operator_subject=operator_subject,
			keycloak_session_id=keycloak_sid,
			reason=reason_text,
			started_at=started_at,
			ends_at=ends_at,
		)



class ImpersonationConsentStore(Protocol):
	"""Persistence port for target-user impersonation consents."""

	def save(self, consent: ImpersonationConsent, *, now: float) -> None: ...

	def update(self, consent: ImpersonationConsent, *, now: float) -> None: ...

	def get_for_pair(self, site: str, support_session_id: str, target_user: str) -> ImpersonationConsent | None: ...

	def get_by_id(self, consent_id: str) -> ImpersonationConsent | None: ...

	def list_for_user(self, site: str, target_user: str) -> Sequence[ImpersonationConsent]: ...

	def is_revoke_recorded(self, consent_id: str) -> bool: ...

	def mark_revoke_recorded(self, consent_id: str) -> None: ...


class ImpersonationSessionGateway(Protocol):
	"""Framework boundary port for sessions, users, roles and permission checks."""

	def current_site(self) -> str: ...

	def current_user(self) -> str: ...

	def current_sid(self) -> str: ...

	def current_impersonator(self) -> str | None: ...

	def has_authorization_header(self) -> bool: ...

	def is_forbidden_impersonated_request(self) -> bool: ...

	def configured_support_user(self) -> str: ...

	def user_enabled(self, user: str) -> bool: ...

	def roles_of(self, user: str) -> Sequence[str]: ...

	def has_impersonate_permission(self, user: str) -> bool: ...

	def member_allowed_on_site(self, user: str) -> bool: ...

	def get_support_session(self, record_name: str) -> SupportSessionSnapshot | None: ...

	def get_active_support_binding(self, sid: str) -> ActiveSupportBinding | None: ...

	def save_impersonation_binding(self, binding: ActiveImpersonationBinding) -> None: ...

	def get_impersonation_binding(self, sid: str) -> ActiveImpersonationBinding | None: ...

	def list_impersonation_sids_for_consent(self, consent_id: str) -> Sequence[str]: ...

	def switch_to_impersonated_session(
		self,
		*,
		previous_sid: str,
		target_user: str,
		support_user: str,
		support_session: str,
		operator_issuer: str,
		operator_subject: str,
		keycloak_session_id: str,
		reason: str,
	) -> str: ...

	def terminate_impersonated_session(
		self,
		sid: str,
		*,
		reason: str,
		stamp_support_session_end: str | None = None,
		ended_at: float | None = None,
	) -> None: ...

	def persist_records(self) -> None: ...

	def deny(self, message: str) -> None: ...
