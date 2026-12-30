# SPDX-License-Identifier: MIT
"""Consent-bound user impersonation on a tenant site (SA-28, SA-44, CC-P231).

An operator never gets an `Administrator` session and never impersonates a `System Manager`.
Impersonation opens only when all of the following hold on the server:

1. The caller holds the dedicated `PLT Support Session` role and Frappe's `user_impersonate`
   (`impersonate` on `User`) permission from the `platform_core` fixture.
2. The caller is authenticated in an active, Press-verified `PLT Support Session` whose approved
   scope includes `user_impersonate`.
3. The target user is an enabled member of this company site without `System Manager` or
   `Administrator`, and has separately granted an active, unexpired impersonation consent bound to
   that `PLT Support Session`.

Every document write made during the impersonation session appends an immutable `Activity Log`
audit record naming the `PLT Support Session`, the verified operator (`iss`, `sub`, Keycloak
session identifier), the support account (`impersonated_by`) and the acting user. Revoking either
the target user's consent or the Press support consent terminates the impersonation session on the
server so subsequent requests fail with HTTP 401 or 403.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
import json
import logging
import math
import secrets
import time
from typing import Any, Protocol

from platform_core import audit_history
from platform_core.identity import support_access
from platform_core.session_storage import stored_sid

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


def _add_index_entry(cache: Any, set_key: str, entry: str, *, ttl_seconds: int) -> None:
	"""Add one entry in one Redis transaction, so requests at the same moment keep each other's entry.

	The lifetime is part of the transaction: the set cannot expire between the two commands.
	A connection failure is raised, because an entry that is not indexed cannot be revoked.
	"""
	key = cache.make_key(set_key)
	with cache.pipeline(transaction=True) as steps:
		steps.sadd(key, entry)
		steps.expire(key, ttl_seconds)
		steps.execute()


def _index_entries(cache: Any, set_key: str, list_key: str) -> tuple[str, ...]:
	"""Return the entries of the set and of the older list."""
	stored_list = cache.get_value(list_key)
	entries = [entry for entry in stored_list if isinstance(entry, str)] if isinstance(stored_list, list) else []
	entries += sorted(
		member.decode() if isinstance(member, bytes) else str(member) for member in cache.smembers(set_key) or ()
	)
	return tuple(dict.fromkeys(entry for entry in entries if entry))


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


class InMemoryImpersonationConsentStore:
	"""Isolated in-memory `ImpersonationConsentStore` for unit tests."""

	def __init__(self) -> None:
		self._by_id: dict[str, ImpersonationConsent] = {}
		self._by_pair: dict[tuple[str, str, str], str] = {}
		self._by_user: dict[tuple[str, str], list[str]] = {}
		self._recorded_revokes: set[str] = set()

	def save(self, consent: ImpersonationConsent, *, now: float) -> None:
		self._by_id[consent.consent_id] = consent
		self._by_pair[(consent.site, consent.support_session, consent.target_user)] = consent.consent_id
		user_bucket = self._by_user.setdefault((consent.site, consent.target_user), [])
		if consent.consent_id not in user_bucket:
			user_bucket.append(consent.consent_id)

	def update(self, consent: ImpersonationConsent, *, now: float) -> None:
		self._by_id[consent.consent_id] = consent

	def get_for_pair(self, site: str, support_session_id: str, target_user: str) -> ImpersonationConsent | None:
		consent_id = self._by_pair.get((site, support_session_id, target_user))
		return self._by_id.get(consent_id) if consent_id else None

	def get_by_id(self, consent_id: str) -> ImpersonationConsent | None:
		return self._by_id.get(consent_id)

	def list_for_user(self, site: str, target_user: str) -> tuple[ImpersonationConsent, ...]:
		ids = self._by_user.get((site, target_user), ())
		return tuple(self._by_id[cid] for cid in ids if cid in self._by_id)

	def is_revoke_recorded(self, consent_id: str) -> bool:
		return consent_id in self._recorded_revokes

	def mark_revoke_recorded(self, consent_id: str) -> None:
		self._recorded_revokes.add(consent_id)


class FrappeImpersonationConsentStore:
	"""Site-scoped Redis persistence adapter for target-user impersonation consents."""

	def __init__(self, cache_backend: Any = None) -> None:
		self._cache_backend = cache_backend

	def _cache(self) -> Any:
		if self._cache_backend is not None:
			return self._cache_backend
		import frappe

		return frappe.cache

	@staticmethod
	def _ttl_seconds(consent: ImpersonationConsent, now: float) -> int:
		return max(60, math.ceil(max(consent.expires_at - now, 0.0)) + REVOKED_TOMBSTONE_SECONDS)

	def save(self, consent: ImpersonationConsent, *, now: float) -> None:
		"""Store a new consent. The user index comes before the pair, because impersonation reads the pair:
		a consent that can open a session is always one that a revoke can find."""
		ttl_seconds = self._ttl_seconds(consent, now)
		self.update(consent, now=now)
		cache = self._cache()
		_add_index_entry(
			cache,
			f"{CONSENT_USER_SET_PREFIX}{consent.site}:{consent.target_user}",
			consent.consent_id,
			ttl_seconds=ttl_seconds,
		)
		pair_key = f"{CONSENT_PAIR_PREFIX}{consent.site}:{consent.support_session}:{consent.target_user}"
		cache.set_value(pair_key, consent.consent_id, expires_in_sec=ttl_seconds)

	def update(self, consent: ImpersonationConsent, *, now: float) -> None:
		"""Write only the consent itself. A revoke must not replace what a grant at the same moment indexed."""
		self._cache().set_value(
			f"{CONSENT_KEY_PREFIX}{consent.consent_id}",
			consent.to_dict(),
			expires_in_sec=self._ttl_seconds(consent, now),
		)

	def get_by_id(self, consent_id: str) -> ImpersonationConsent | None:
		cleaned_id = _clean_text(consent_id, max_length=MAX_IDENTIFIER_LENGTH)
		if not cleaned_id:
			return None
		# Not the copy of this request: another request can revoke the consent in the meantime.
		stored = self._cache().get_value(f"{CONSENT_KEY_PREFIX}{cleaned_id}", use_local_cache=False)
		return ImpersonationConsent.from_dict(stored)

	def get_for_pair(self, site: str, support_session_id: str, target_user: str) -> ImpersonationConsent | None:
		pair_key = f"{CONSENT_PAIR_PREFIX}{site}:{support_session_id}:{target_user}"
		consent_id = self._cache().get_value(pair_key, use_local_cache=False)
		if not isinstance(consent_id, str) or not consent_id:
			return None
		found = self.get_by_id(consent_id)
		if (
			found is None
			or found.site != site
			or found.support_session != support_session_id
			or found.target_user != target_user
		):
			return None
		return found

	def list_for_user(self, site: str, target_user: str) -> tuple[ImpersonationConsent, ...]:
		owner = f"{site}:{target_user}"
		consents: list[ImpersonationConsent] = []
		for stored_id in _index_entries(
			self._cache(), f"{CONSENT_USER_SET_PREFIX}{owner}", f"{CONSENT_USER_PREFIX}{owner}"
		):
			loaded = self.get_by_id(stored_id)
			if loaded is None and self._is_stored(stored_id):
				loaded = self.get_by_id(stored_id)
			if loaded is not None and loaded.site == site and loaded.target_user == target_user:
				consents.append(loaded)
		return tuple(consents)

	def _is_stored(self, consent_id: str) -> bool:
		"""Tell an expired consent from one that could not be read.

		``get_value`` returns None for both. This plain read raises the connection failure,
		so a revoke of all consents does not skip one without a message.
		"""
		cache = self._cache()
		return cache.get(cache.make_key(f"{CONSENT_KEY_PREFIX}{consent_id}")) is not None

	def is_revoke_recorded(self, consent_id: str) -> bool:
		return bool(self._cache().get_value(f"{REVOKE_RECORDED_PREFIX}{consent_id}", use_local_cache=False))

	def mark_revoke_recorded(self, consent_id: str) -> None:
		self._cache().set_value(
			f"{REVOKE_RECORDED_PREFIX}{consent_id}",
			1,
			expires_in_sec=MAX_CONSENT_SECONDS + REVOKED_TOMBSTONE_SECONDS,
		)


class FrappeImpersonationSessionGateway:
	"""Frappe adapter implementing `ImpersonationSessionGateway`."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		if self._runtime is not None:
			return self._runtime
		import frappe

		return frappe

	def current_site(self) -> str:
		active = self._active_runtime()
		local_ctx = getattr(active, "local", None)
		raw_site = getattr(local_ctx, "site", "")
		return raw_site.strip() if isinstance(raw_site, str) else ""

	def current_user(self) -> str:
		active = self._active_runtime()
		session = getattr(active, "session", None)
		raw_user = getattr(session, "user", None) if session is not None else None
		return raw_user.strip() if isinstance(raw_user, str) else ""

	def current_sid(self) -> str:
		active = self._active_runtime()
		session = getattr(active, "session", None)
		raw_sid = getattr(session, "sid", None) if session is not None else None
		return raw_sid.strip() if isinstance(raw_sid, str) else ""

	def current_impersonator(self) -> str | None:
		active = self._active_runtime()
		session = getattr(active, "session", None)
		session_fields = getattr(session, "data", None) if session is not None else None
		if isinstance(session_fields, Mapping):
			impersonator = session_fields.get("impersonated_by")
			if isinstance(impersonator, str) and impersonator.strip():
				return impersonator.strip()
		return None

	def kept_support_sid(self) -> str:
		"""Return the support session id of this request or job, also after `frappe.set_user` cleared it."""
		kept_sid = getattr(getattr(self._active_runtime(), "local", None), "plt_support_sid", None)
		return kept_sid if isinstance(kept_sid, str) else ""

	def keep_support_sid(self, sid: str) -> None:
		self._active_runtime().local.plt_support_sid = sid

	def has_authorization_header(self) -> bool:
		active = self._active_runtime()
		reader = getattr(active, "get_request_header", None)
		return bool(reader("Authorization")) if callable(reader) else False

	def is_forbidden_impersonated_request(self) -> bool:
		active = self._active_runtime()
		local_ctx = getattr(active, "local", None)
		request = getattr(local_ctx, "request", None)
		if request is None:
			return False
		raw_path = getattr(request, "path", "") or ""
		for prefix in ("/api/method/", "/api/v1/method/", "/api/v2/method/"):
			if raw_path.startswith(prefix):
				# Frappe runs the first part of the path and ignores the rest, so a tail opens nothing.
				called = raw_path[len(prefix) :].split("?", 1)[0].lstrip("/").split("/", 1)[0]
				if called in FORBIDDEN_IMPERSONATED_METHODS:
					return True
		form_fields = getattr(active, "form_dict", None)
		cmd_name = form_fields.get("cmd") if isinstance(form_fields, Mapping) else None
		return isinstance(cmd_name, str) and cmd_name.strip() in FORBIDDEN_IMPERSONATED_METHODS

	def configured_support_user(self) -> str:
		active = self._active_runtime()
		conf = getattr(active, "conf", None) or {}
		configured = conf.get("support_session_user") if isinstance(conf, Mapping) else None
		return configured.strip() if isinstance(configured, str) else ""

	def user_enabled(self, user: str) -> bool:
		if not user or user in {"Guest", "Administrator"}:
			return False
		active = self._active_runtime()
		return bool(active.db.get_value("User", user, "enabled"))

	def roles_of(self, user: str) -> tuple[str, ...]:
		active = self._active_runtime()
		get_roles_fn = getattr(active, "get_roles", None)
		if not callable(get_roles_fn):
			return ()
		return tuple(role for role in get_roles_fn(user) if isinstance(role, str))

	def has_impersonate_permission(self, user: str) -> bool:
		active = self._active_runtime()
		has_perm_fn = getattr(active, "has_permission", None)
		if not callable(has_perm_fn):
			return False
		return bool(
			has_perm_fn(
				"User",
				"impersonate",
				user=user,
				ignore_share_permissions=True,
			)
		)

	def member_allowed_on_site(self, user: str) -> bool:
		from platform_core.identity import site_membership

		return site_membership.may_open_session(user)

	def get_support_session(self, record_name: str) -> SupportSessionSnapshot | None:
		active = self._active_runtime()
		row = active.db.get_value(
			SUPPORT_SESSION_DOCTYPE,
			record_name,
			[
				"name",
				"consent",
				"consent_version",
				"operator_issuer",
				"operator_subject",
				"keycloak_session_id",
				"scope",
				"expires_at",
				"ended_at",
			],
			as_dict=True,
		)
		if not isinstance(row, Mapping):
			return None
		raw_expires = row.get("expires_at")
		if isinstance(raw_expires, datetime):
			expires_epoch = raw_expires.timestamp()
		elif isinstance(raw_expires, str) and raw_expires.strip():
			try:
				expires_epoch = datetime.fromisoformat(raw_expires.strip()).timestamp()
			except ValueError:
				return None
		else:
			return None
		press_consent = _clean_text(row.get("consent"), max_length=MAX_IDENTIFIER_LENGTH)
		operator_issuer = _clean_text(row.get("operator_issuer"), max_length=255)
		operator_subject = _clean_text(row.get("operator_subject"), max_length=255)
		keycloak_sid = _clean_text(row.get("keycloak_session_id"), max_length=255)
		raw_version = row.get("consent_version")
		if (
			not press_consent
			or not operator_issuer
			or not operator_subject
			or not keycloak_sid
			or not isinstance(raw_version, int)
			or isinstance(raw_version, bool)
			or raw_version < 1
		):
			return None
		return SupportSessionSnapshot(
			record_name=str(row.get("name") or record_name),
			site=self.current_site(),
			press_consent=press_consent,
			consent_version=raw_version,
			operator_issuer=operator_issuer,
			operator_subject=operator_subject,
			keycloak_session_id=keycloak_sid,
			scopes=normalize_scope_tokens(row.get("scope")),
			expires_at=expires_epoch,
			ended=row.get("ended_at") not in (None, ""),
		)

	def get_active_support_binding(self, sid: str) -> ActiveSupportBinding | None:
		from platform_core.identity import support_session

		if not sid or sid == "Guest":
			return None
		active = self._active_runtime()
		cached = active.cache.get_value(support_session.CACHE_PREFIX + sid)
		if not isinstance(cached, Mapping):
			return None
		record_name = _clean_text(cached.get("record_name"), max_length=MAX_IDENTIFIER_LENGTH)
		press_consent = _clean_text(cached.get("consent"), max_length=MAX_IDENTIFIER_LENGTH)
		session_key = _clean_text(cached.get("session_key"), max_length=MAX_IDENTIFIER_LENGTH)
		ends_at = _finite_timestamp(cached.get("ends_at"))
		if not record_name or not press_consent or not session_key or ends_at is None:
			return None
		snapshot = self.get_support_session(record_name)
		operator_issuer = _clean_text(cached.get("operator_issuer"), max_length=255) or (
			snapshot.operator_issuer if snapshot else None
		)
		operator_subject = _clean_text(cached.get("operator_subject"), max_length=255) or (
			snapshot.operator_subject if snapshot else None
		)
		keycloak_sid = _clean_text(cached.get("keycloak_session_id"), max_length=255) or (
			snapshot.keycloak_session_id if snapshot else None
		)
		consent_version = cached.get("consent_version")
		if type(consent_version) is not int and snapshot is not None:
			consent_version = snapshot.consent_version
		if (
			not operator_issuer
			or not operator_subject
			or not keycloak_sid
			or type(consent_version) is not int
			or (snapshot is not None and snapshot.ended)
		):
			return None
		cached_scopes = normalize_scope_tokens(cached.get("scopes"))
		if not cached_scopes and snapshot is not None:
			cached_scopes = snapshot.scopes
		return ActiveSupportBinding(
			sid=sid,
			site=self.current_site(),
			support_user=self.configured_support_user(),
			record_name=record_name,
			press_consent=press_consent,
			consent_version=consent_version,
			session_key=session_key,
			operator_issuer=operator_issuer,
			operator_subject=operator_subject,
			keycloak_session_id=keycloak_sid,
			scopes=cached_scopes,
			ends_at=ends_at,
		)

	def save_impersonation_binding(self, binding: ActiveImpersonationBinding) -> None:
		active = self._active_runtime()
		ttl_seconds = max(60, math.ceil(max(binding.ends_at - binding.started_at, 1.0)) + REVOKED_TOMBSTONE_SECONDS)
		active.cache.set_value(
			f"{BINDING_SID_PREFIX}{binding.sid}",
			binding.to_dict(),
			expires_in_sec=ttl_seconds,
		)
		_add_index_entry(
			active.cache,
			f"{CONSENT_SIDS_SET_PREFIX}{binding.user_consent_id}",
			binding.sid,
			ttl_seconds=ttl_seconds,
		)

	def get_impersonation_binding(self, sid: str) -> ActiveImpersonationBinding | None:
		if not sid or sid == "Guest":
			return None
		active = self._active_runtime()
		cache = active.cache
		key = f"{BINDING_SID_PREFIX}{sid}"
		# A normal session has no binding, and the local copy of that answer saves a read per write.
		if cache.get_value(key) is None:
			return None
		# Frappe's own sign-out deletes the session, but not this binding. A request checks its session when
		# it starts. A job can run for long, and its database snapshot does not show the deleted row.
		if getattr(active.local, "plt_support_job", False) and not cache.hexists("session", stored_sid(sid)):
			return None
		# Not the local copy: another process can end the session while a long job is still running.
		return ActiveImpersonationBinding.from_dict(cache.get_value(key, use_local_cache=False))

	def is_revoked_sid(self, sid: str) -> bool:
		if not sid or sid == "Guest":
			return False
		active = self._active_runtime()
		return bool(active.cache.get_value(f"{REVOKED_SID_PREFIX}{sid}", use_local_cache=False))

	def list_impersonation_sids_for_consent(self, consent_id: str) -> tuple[str, ...]:
		return _index_entries(
			self._active_runtime().cache,
			f"{CONSENT_SIDS_SET_PREFIX}{consent_id}",
			f"{CONSENT_SIDS_PREFIX}{consent_id}",
		)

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
	) -> str:
		active = self._active_runtime()
		from frappe.sessions import delete_session

		audit_marker = f"{operator_subject}@{support_session}"
		prior_fields = getattr(getattr(active, "session", None), "data", None)
		if isinstance(prior_fields, dict):
			prior_fields["audit_user"] = audit_marker
		active.local.login_manager.impersonate(target_user)
		new_sid = self.current_sid()
		if not new_sid or new_sid == "Guest":
			self.deny("The impersonation session could not be opened.")

		session_fields = getattr(getattr(active, "session", None), "data", None)
		if isinstance(session_fields, dict):
			session_fields["impersonated_by"] = support_user
			session_fields["support_session"] = support_session
			session_fields["operator_issuer"] = operator_issuer
			session_fields["operator_subject"] = operator_subject
			session_fields["keycloak_session_id"] = keycloak_session_id
			session_fields["audit_user"] = audit_marker
		session_record = getattr(active.local, "session_obj", None)
		if session_record is not None and getattr(session_record, "sid", None) == new_sid:
			session_record.update(force=True)

		if previous_sid and previous_sid not in {"Guest", new_sid}:
			self._move_open_support_key(support_session, previous_sid, new_sid)
			active.cache.delete_value(f"plt_support_session:sid:{previous_sid}")
			active.cache.delete_value(f"plt_support_deadline:sid:{previous_sid}")
			active.cache.delete_value(f"plt_support_record:sid:{previous_sid}")
			delete_session(previous_sid, user=support_user, reason="Switched to consented impersonation")

		self._notify_target_user(
			target_user=target_user,
			support_user=support_user,
			support_session=support_session,
			reason=reason,
		)
		return new_sid

	def _notify_target_user(
		self,
		*,
		target_user: str,
		support_user: str,
		support_session: str,
		reason: str,
	) -> None:
		active = self._active_runtime()
		new_doc_fn = getattr(active, "new_doc", None)
		if not callable(new_doc_fn):
			return
		notice = new_doc_fn(
			"Notification Log",
			for_user=target_user,
			from_user=support_user,
			subject=active._(
				"Support session {0} started an impersonation session on your account.",
				context=TRANSLATION_CONTEXT,
			).format(support_session),
			email_content=reason,
		)
		set_fn = getattr(notice, "set", None)
		if callable(set_fn):
			set_fn("type", "Alert")
		db_insert_fn = getattr(notice, "db_insert", None)
		if callable(db_insert_fn):
			token = _recording_impersonation_audit.set(True)
			try:
				db_insert_fn()
			finally:
				_recording_impersonation_audit.reset(token)

	def _move_open_support_key(self, record_name: str, previous_sid: str, new_sid: str) -> None:
		"""CW-P42: the open support session continues under the impersonation session id.

		Only the session that holds the key and the binding of this record can pass it on.
		"""
		from platform_core.identity import support_session

		cache = self._active_runtime().cache
		open_key = support_session.OPEN_PREFIX + record_name
		support_binding = cache.get_value(support_session.CACHE_PREFIX + previous_sid)
		if (
			not isinstance(support_binding, Mapping)
			or support_binding.get("record_name") != record_name
			or cache.get_value(open_key) != previous_sid
		):
			return
		ends_at = _finite_timestamp(support_binding.get("ends_at"))
		remaining = 0 if ends_at is None else math.ceil(ends_at - time.time())
		if remaining > 0:
			cache.set_value(open_key, new_sid, expires_in_sec=remaining)

	def forget_closed_session(self, sid: str) -> None:
		"""Delete what a closed support or impersonation session leaves in the cache (CW-P42)."""
		from platform_core.identity import support_session

		if self.kept_support_sid() == sid:
			# A run whose user was changed must not look like a normal session now.
			in_job = getattr(self._active_runtime().local, "plt_support_job", False)
			self.keep_support_sid("support-session-ended" if in_job else "")
		cache = self._active_runtime().cache
		support_key = support_session.CACHE_PREFIX + sid
		support_binding = cache.get_value(support_key)
		if isinstance(support_binding, Mapping):
			self._release_open_support_key(support_binding.get("record_name"), sid)
			cache.delete_value(support_key)
		impersonation_binding = self.get_impersonation_binding(sid)
		if impersonation_binding is not None:
			self._release_open_support_key(impersonation_binding.support_session, sid)
			cache.delete_value(f"{BINDING_SID_PREFIX}{sid}")

	def _release_open_support_key(self, record_name: object, sid: str) -> None:
		from platform_core.identity import support_session

		if not isinstance(record_name, str):
			return
		cache = self._active_runtime().cache
		open_key = support_session.OPEN_PREFIX + record_name
		if cache.get_value(open_key) == sid:
			cache.delete_value(open_key)

	def terminate_impersonated_session(
		self,
		sid: str,
		*,
		reason: str,
		stamp_support_session_end: str | None = None,
		ended_at: float | None = None,
	) -> None:
		active = self._active_runtime()
		from frappe.auth import clear_cookies
		from frappe.sessions import delete_session

		if stamp_support_session_end and ended_at is not None:
			from platform_core.identity import support_session

			end_moment = support_session._moment_from_epoch(ended_at)
			support_session.FrappeSupportSessionStore(active).record_end(
				stamp_support_session_end,
				end_moment,
			)
		active.cache.set_value(
			f"{REVOKED_SID_PREFIX}{sid}",
			reason,
			expires_in_sec=REVOKED_TOMBSTONE_SECONDS,
		)
		# The binding goes last. If the session row cannot be deleted, a second revoke still finds the session.
		delete_session(sid, reason=reason)
		self.forget_closed_session(sid)
		active.cache.delete_value(f"{BINDING_SID_PREFIX}{sid}")
		if self.current_sid() == sid:
			clear_cookies()
			dict_factory = getattr(active, "_dict", dict)
			active.local.session = dict_factory(
				{"user": "Guest", "sid": "Guest", "data": dict_factory()}
			)
			set_user_fn = getattr(active, "set_user", None)
			if callable(set_user_fn):
				set_user_fn("Guest")

	def persist_records(self) -> None:
		"""Keep the audit records: the cache is not rolled back when the request fails later."""
		self._active_runtime().db.commit()  # nosemgrep: frappe-manual-commit

	def deny(self, message: str) -> None:
		active = self._active_runtime()
		translated = active._(message, context=TRANSLATION_CONTEXT)
		active.throw(translated, active.PermissionError)


class FrappeImpersonationAuditRecorder:
	"""Appends immutable `Activity Log` entries and structured operator logs for impersonation."""

	def __init__(self, runtime: Any = None) -> None:
		self._runtime = runtime

	def _active_runtime(self) -> Any:
		if self._runtime is not None:
			return self._runtime
		import frappe

		return frappe

	def __call__(self, payload: Mapping[str, object]) -> None:
		if _recording_impersonation_audit.get():
			return
		active = self._active_runtime()
		token = _recording_impersonation_audit.set(True)
		try:
			event_kind = str(payload.get("event") or "impersonation_event")
			support_record = str(payload.get("support_session") or "")
			operator_subject = str(payload.get("operator_subject") or "")
			ref_doctype = str(payload.get("reference_doctype") or SUPPORT_SESSION_DOCTYPE)
			ref_name = str(payload.get("reference_name") or support_record)
			if event_kind == "impersonated_write":
				operation = "Impersonate Write"
				action_label = str(payload.get("action") or "write")
				subject = (
					f"Impersonated {action_label} on {ref_doctype}/{ref_name} "
					f"(session={support_record}, operator={operator_subject})"
				)
			elif event_kind == "impersonation_started":
				operation = "Impersonate"
				subject = (
					f"Consented impersonation opened "
					f"(session={support_record}, operator={operator_subject})"
				)
			elif event_kind == "impersonation_consent_granted":
				operation = "Impersonation Consent"
				subject = f"Impersonation consent granted for support session {support_record}"
			elif event_kind == "impersonation_closed_at_start":
				operation = "Impersonate"
				subject = f"Impersonation closed at start, consent not active (session={support_record})"
			else:
				operation = "Impersonation Consent"
				subject = f"Impersonation consent revoked for support session {support_record}"

			if len(subject) > MAX_IDENTIFIER_LENGTH:
				subject = subject[:MAX_IDENTIFIER_LENGTH]

			serialized_content = json.dumps(dict(payload), ensure_ascii=True, sort_keys=True)
			recorded_entry = audit_history.AuditHistory.for_runtime(active).append(
				audit_history.AuditEvent(
					subject=subject,
					reference_doctype=ref_doctype,
					reference_name=ref_name,
					status="Success",
					content=serialized_content,
				)
			)
			db_handle = getattr(active, "db", None)
			set_value_fn = getattr(db_handle, "set_value", None)
			if callable(set_value_fn):
				set_value_fn(
					audit_history.AUDIT_LOG_DOCTYPE,
					recorded_entry.entry_id,
					"operation",
					operation,
					update_modified=False,
				)

			audit_logger = active.logger("support_impersonation_audit", with_more_info=False, allow_site=True)
			set_level_fn = getattr(audit_logger, "setLevel", None)
			if callable(set_level_fn):
				set_level_fn(logging.INFO)
			audit_logger.info(dict(payload))
		finally:
			_recording_impersonation_audit.reset(token)


class SupportImpersonationService:
	"""Domain service governing consent-bound tenant user impersonation and its write audit trail."""

	def __init__(
		self,
		*,
		consent_store: ImpersonationConsentStore,
		session_gateway: ImpersonationSessionGateway,
		press_verifier: Callable[[str, str], Mapping[str, object]],
		audit_recorder: Callable[[Mapping[str, object]], None],
		clock: Callable[[], float] | None = None,
	) -> None:
		self._consents = consent_store
		self._gateway = session_gateway
		self._press_verifier = press_verifier
		self._audit = audit_recorder
		self._clock = (lambda: time.time()) if clock is None else clock

	def _now(self) -> float:
		current_epoch = _finite_timestamp(self._clock())
		if current_epoch is None:
			self._gateway.deny("The support session is not authorized.")
			return 0.0
		return current_epoch

	def _require_eligible_target_user(self, candidate_user: object) -> str:
		cleaned_user = _clean_text(candidate_user, max_length=MAX_IDENTIFIER_LENGTH)
		support_account = self._gateway.configured_support_user()
		if (
			not cleaned_user
			or cleaned_user in {"Guest", "Administrator"}
			or cleaned_user == support_account
		):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		if not self._gateway.user_enabled(cleaned_user):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		target_roles = set(self._gateway.roles_of(cleaned_user))
		if PRIVILEGED_TARGET_ROLES & target_roles or SUPPORT_SESSION_ROLE in target_roles:
			self._gateway.deny("A System Manager account cannot be impersonated.")
			return ""
		if not self._gateway.member_allowed_on_site(cleaned_user):
			self._gateway.deny("This user account cannot be impersonated.")
			return ""
		return cleaned_user

	def grant_consent(
		self,
		*,
		support_session: object,
		expires_in: object = DEFAULT_CONSENT_SECONDS,
	) -> dict[str, object]:
		"""Record explicit impersonation consent from the signed-in target user for one support session."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("Impersonation consent requires a direct user session.")
		actor = self._require_eligible_target_user(self._gateway.current_user())
		site_name = self._gateway.current_site()
		if not site_name:
			self._gateway.deny("The support session is not authorized.")

		cleaned_session_id = _clean_text(support_session, max_length=MAX_IDENTIFIER_LENGTH)
		if not cleaned_session_id:
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}
		if isinstance(expires_in, bool) or not isinstance(expires_in, int) or not 1 <= expires_in <= MAX_CONSENT_SECONDS:
			self._gateway.deny("Impersonation consent duration is not valid.")
			return {}

		now_epoch = self._now()
		snapshot = self._gateway.get_support_session(cleaned_session_id)
		if (
			snapshot is None
			or snapshot.site != site_name
			or snapshot.ended
			or now_epoch >= snapshot.expires_at
			or IMPERSONATE_SCOPE not in snapshot.scopes
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		capped_expiry = min(now_epoch + float(expires_in), snapshot.expires_at)
		if capped_expiry <= now_epoch:
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		consent = ImpersonationConsent(
			consent_id=f"IMP-{secrets.token_hex(12)}",
			site=site_name,
			support_session=snapshot.record_name,
			target_user=actor,
			consented_at=now_epoch,
			expires_at=capped_expiry,
			status=ACTIVE_STATUS,
		)
		self._consents.save(consent, now=now_epoch)
		self._audit(
			{
				"event": "impersonation_consent_granted",
				"consent_id": consent.consent_id,
				"support_session": snapshot.record_name,
				"consent": snapshot.press_consent,
				"operator_issuer": snapshot.operator_issuer,
				"operator_subject": snapshot.operator_subject,
				"target_user": actor,
				"expires_at": capped_expiry,
				"reference_doctype": SUPPORT_SESSION_DOCTYPE,
				"reference_name": snapshot.record_name,
			}
		)
		return {
			"consent_id": consent.consent_id,
			"support_session": consent.support_session,
			"target_user": consent.target_user,
			"status": consent.status,
			"expires_in": max(1, int(capped_expiry - now_epoch)),
		}

	def revoke_consent(self, *, support_session: object = None) -> dict[str, object]:
		"""Withdraw target-user impersonation consent and terminate bound server sessions at once."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("Impersonation consent requires a direct user session.")
		actor = self._gateway.current_user()
		site_name = self._gateway.current_site()
		if not actor or actor in {"Guest", "Administrator"} or not site_name:
			self._gateway.deny("Impersonation consent requires a direct user session.")
			return {}

		now_epoch = self._now()
		candidates: list[ImpersonationConsent] = []
		if support_session not in (None, ""):
			cleaned_session_id = _clean_text(support_session, max_length=MAX_IDENTIFIER_LENGTH)
			if not cleaned_session_id:
				self._gateway.deny("No active impersonation consent was found.")
				return {}
			# The user can give one support session a second consent while a session still runs
			# under the first one. Revoking must end all of them.
			candidates.extend(
				consent
				for consent in self._consents.list_for_user(site_name, actor)
				if consent.support_session == cleaned_session_id
			)
			# Before the user index was a Redis set, two grants at the same moment could lose an entry.
			# Impersonation reads the pair, so the consent of the pair must be revoked too.
			paired = self._consents.get_for_pair(site_name, cleaned_session_id, actor)
			if paired is not None and all(paired.consent_id != consent.consent_id for consent in candidates):
				candidates.append(paired)
		else:
			candidates.extend(self._consents.list_for_user(site_name, actor))

		revoked_ids: list[str] = []
		terminated_sessions = 0
		unconfirmed = False
		for existing in candidates:
			updated = existing
			if existing.status != REVOKED_STATUS or existing.revoked_at is None:
				updated = replace(
					existing,
					status=REVOKED_STATUS,
					revoked_at=now_epoch,
					revoked_by=actor,
				)
				self._consents.update(updated, now=now_epoch)
			# Also for a consent that is already revoked: the earlier request can have failed halfway.
			terminated_sessions += self._end_sessions_of(updated.consent_id)
			# The cache client hides a failed write, so the stored consent is read back.
			stored = self._consents.get_by_id(updated.consent_id)
			if stored is None or stored.status != REVOKED_STATUS:
				unconfirmed = True
				continue
			revoked_ids.append(updated.consent_id)
			if self._consents.is_revoke_recorded(updated.consent_id):
				continue
			self._audit(
				{
					"event": "impersonation_consent_revoked",
					"consent_id": updated.consent_id,
					"support_session": updated.support_session,
					"target_user": actor,
					"revoked_at": updated.revoked_at,
					"reference_doctype": SUPPORT_SESSION_DOCTYPE,
					"reference_name": updated.support_session,
				}
			)
			self._gateway.persist_records()
			self._consents.mark_revoke_recorded(updated.consent_id)

		if unconfirmed:
			self._gateway.deny("The impersonation consent could not be revoked. Try again.")
			return {}
		if not revoked_ids:
			self._gateway.deny("No active impersonation consent was found.")
			return {}
		return {
			"status": REVOKED_STATUS,
			"target_user": actor,
			"revoked_consents": revoked_ids,
			"ended_sessions": terminated_sessions,
		}

	def _end_sessions_of(self, consent_id: str) -> int:
		"""End every session of one consent that still has a binding and return their number."""
		ended = 0
		for active_sid in self._gateway.list_impersonation_sids_for_consent(consent_id):
			if self._gateway.get_impersonation_binding(active_sid) is None:
				continue
			self._gateway.terminate_impersonated_session(active_sid, reason="Impersonation consent revoked")
			ended += 1
		return ended

	def impersonate(self, *, user: object, reason: object) -> dict[str, object]:
		"""Open a consent-bound impersonation session from an active scoped support session."""
		if self._gateway.current_impersonator() or self._gateway.has_authorization_header():
			self._gateway.deny("The support session is not authorized.")
		caller = self._gateway.current_user()
		caller_sid = self._gateway.current_sid()
		site_name = self._gateway.current_site()
		support_account = self._gateway.configured_support_user()
		if (
			not caller
			or caller in {"Guest", "Administrator"}
			or not support_account
			or caller != support_account
			or not caller_sid
			or caller_sid == "Guest"
			or not site_name
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		if not self._gateway.user_enabled(caller):
			self._gateway.deny("The support session is not authorized.")
			return {}
		caller_roles = set(self._gateway.roles_of(caller))
		if PRIVILEGED_TARGET_ROLES & caller_roles or SUPPORT_SESSION_ROLE not in caller_roles:
			self._gateway.deny("The support session is not authorized.")
			return {}
		if not self._gateway.has_impersonate_permission(caller):
			self._gateway.deny("The support session is not authorized.")
			return {}

		now_epoch = self._now()
		support_binding = self._gateway.get_active_support_binding(caller_sid)
		if (
			support_binding is None
			or support_binding.site != site_name
			or support_binding.support_user != caller
			or now_epoch >= support_binding.ends_at
			or IMPERSONATE_SCOPE not in support_binding.scopes
		):
			self._gateway.deny("An active support session with impersonation scope is required.")
			return {}

		press_reply = self._press_verifier(support_binding.session_key, site_name)
		if press_reply.get("consent") != support_binding.press_consent:
			self._gateway.deny("The support session is not authorized.")
			return {}
		press_remaining = press_reply.get("expires_in")
		if type(press_remaining) is not int or press_remaining <= 0:
			self._gateway.deny("The support session is not authorized.")
			return {}

		cleaned_reason = _clean_text(reason, max_length=MAX_REASON_LENGTH, allow_newlines=True)
		if not cleaned_reason:
			self._gateway.deny("Enter a valid reason for impersonation.")
			return {}

		checked_target = self._require_eligible_target_user(user)
		user_consent = self._consents.get_for_pair(
			site_name,
			support_binding.record_name,
			checked_target,
		)
		if user_consent is None or not user_consent.is_active_at(now_epoch):
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}

		effective_end = min(
			support_binding.ends_at,
			user_consent.expires_at,
			now_epoch + float(press_remaining),
		)
		if effective_end <= now_epoch:
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}

		new_sid = self._gateway.switch_to_impersonated_session(
			previous_sid=caller_sid,
			target_user=checked_target,
			support_user=caller,
			support_session=support_binding.record_name,
			operator_issuer=support_binding.operator_issuer,
			operator_subject=support_binding.operator_subject,
			keycloak_session_id=support_binding.keycloak_session_id,
			reason=cleaned_reason,
		)
		impersonation_binding = ActiveImpersonationBinding(
			sid=new_sid,
			site=site_name,
			support_session=support_binding.record_name,
			press_consent=support_binding.press_consent,
			consent_version=support_binding.consent_version,
			session_key=support_binding.session_key,
			user_consent_id=user_consent.consent_id,
			impersonated_by=caller,
			target_user=checked_target,
			operator_issuer=support_binding.operator_issuer,
			operator_subject=support_binding.operator_subject,
			keycloak_session_id=support_binding.keycloak_session_id,
			reason=cleaned_reason,
			started_at=now_epoch,
			ends_at=effective_end,
		)
		self._gateway.save_impersonation_binding(impersonation_binding)
		# A revoke during the switch looks for sessions before this binding exists. The binding is written
		# first and the consent is read again after it, so one of the two requests always sees the other.
		current_consent = self._consents.get_by_id(user_consent.consent_id)
		if current_consent is None or not current_consent.is_active_at(self._now()):
			# Recorded first, because ending the session commits the transaction.
			try:
				self._audit(
					{
						"event": "impersonation_closed_at_start",
						"support_session": support_binding.record_name,
						"consent": support_binding.press_consent,
						"consent_version": support_binding.consent_version,
						"user_consent": user_consent.consent_id,
						"operator_issuer": support_binding.operator_issuer,
						"operator_subject": support_binding.operator_subject,
						"keycloak_session_id": support_binding.keycloak_session_id,
						"impersonated_by": caller,
						"acting_as": checked_target,
						"reason": cleaned_reason,
						"reference_doctype": "User",
						"reference_name": checked_target,
					}
				)
			finally:
				self._gateway.terminate_impersonated_session(new_sid, reason="Impersonation consent revoked")
			self._gateway.deny("Target user consent is required for impersonation.")
			return {}
		self._audit(
			{
				"event": "impersonation_started",
				"support_session": support_binding.record_name,
				"consent": support_binding.press_consent,
				"consent_version": support_binding.consent_version,
				"user_consent": user_consent.consent_id,
				"operator_issuer": support_binding.operator_issuer,
				"operator_subject": support_binding.operator_subject,
				"keycloak_session_id": support_binding.keycloak_session_id,
				"impersonated_by": caller,
				"acting_as": checked_target,
				"reason": cleaned_reason,
				"reference_doctype": "User",
				"reference_name": checked_target,
			}
		)
		return {
			"user": checked_target,
			"impersonated_by": caller,
			"support_session": support_binding.record_name,
			"expires_in": max(1, int(effective_end - now_epoch)),
		}

	def check_request(self) -> bool:
		"""Verify an active impersonation session on every request; return True when handled."""
		sid = self._gateway.current_sid()
		impersonator = self._gateway.current_impersonator()
		binding = self._gateway.get_impersonation_binding(sid)
		is_revoked_marker = (
			self._gateway.is_revoked_sid(sid)
			if hasattr(self._gateway, "is_revoked_sid")
			else False
		)
		if binding is None and impersonator is None and not is_revoked_marker:
			return False

		now_epoch = self._now()
		if is_revoked_marker or binding is None:
			if sid and sid != "Guest":
				self._gateway.terminate_impersonated_session(
					sid,
					reason="Impersonation consent revoked",
				)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if self._gateway.has_authorization_header() or self._gateway.is_forbidden_impersonated_request():
			self._gateway.deny("This operation is not permitted during impersonation.")
			return True

		site_name = self._gateway.current_site()
		active_user = self._gateway.current_user()
		support_account = self._gateway.configured_support_user()
		if (
			site_name != binding.site
			or active_user != binding.target_user
			or not support_account
			or binding.impersonated_by != support_account
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation session binding mismatch",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if now_epoch >= binding.ends_at:
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation consent expired",
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		# Re-check both target user eligibility (never System Manager) and support user roles.
		target_roles = set(self._gateway.roles_of(binding.target_user))
		caller_roles = set(self._gateway.roles_of(binding.impersonated_by))
		if (
			not self._gateway.user_enabled(binding.target_user)
			or PRIVILEGED_TARGET_ROLES & target_roles
			or not self._gateway.member_allowed_on_site(binding.target_user)
			or not self._gateway.user_enabled(binding.impersonated_by)
			or PRIVILEGED_TARGET_ROLES & caller_roles
			or SUPPORT_SESSION_ROLE not in caller_roles
			or not self._gateway.has_impersonate_permission(binding.impersonated_by)
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation role policy violated",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		user_consent = self._consents.get_by_id(binding.user_consent_id)
		if (
			user_consent is None
			or user_consent.site != site_name
			or user_consent.support_session != binding.support_session
			or user_consent.target_user != binding.target_user
			or not user_consent.is_active_at(now_epoch)
		):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Impersonation consent revoked",
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		snapshot = self._gateway.get_support_session(binding.support_session)
		if snapshot is not None and (snapshot.ended or now_epoch >= snapshot.expires_at):
			self._gateway.terminate_impersonated_session(
				sid,
				reason="Support consent expired",
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		try:
			press_reply = self._press_verifier(binding.session_key, site_name)
			if press_reply.get("consent") != binding.press_consent:
				raise PermissionError("Consent mismatch")
			remaining = press_reply.get("expires_in")
			if type(remaining) is not int or remaining <= 0:
				raise PermissionError("Consent expired")
		except Exception as verification_err:
			revoked_err_name = type(verification_err).__name__
			is_revoked_press = revoked_err_name == "_ConsentRevokedError"
			self._gateway.terminate_impersonated_session(
				sid,
				reason=(
					"Support consent revoked"
					if is_revoked_press
					else "Support consent expired"
					if now_epoch >= binding.ends_at
					else "Support session verification failed"
				),
				stamp_support_session_end=binding.support_session,
				ended_at=now_epoch,
			)
			self._gateway.deny("The impersonation session has ended.")
			return True

		if hasattr(self._gateway, "keep_support_sid"):
			self._gateway.keep_support_sid(sid)
		return True

	def _binding_for_write(self) -> ActiveImpersonationBinding | None:
		"""Return the open binding, or None in a normal session. Refuse when the session has ended."""
		sid = self._gateway.current_sid()
		binding = self._gateway.get_impersonation_binding(sid)
		if binding is None and self._gateway.current_impersonator() is None:
			sid = self._gateway.kept_support_sid() if hasattr(self._gateway, "kept_support_sid") else ""
			if not sid:
				return None
			binding = self._gateway.get_impersonation_binding(sid)
		if (
			binding is None
			or self._now() >= binding.ends_at
			or (hasattr(self._gateway, "is_revoked_sid") and self._gateway.is_revoked_sid(sid))
		):
			self._gateway.deny("The impersonation session has ended.")
		return binding

	def guard_write(self, document: Any, *, merge: bool = False, delete: bool = False) -> None:
		"""Refuse writes to identity, role, permission, credential and audit types during impersonation.

		A merge of two records is refused for every type. Frappe rewrites the links to the old record in SQL,
		also in `User Permission`, so no document event could protect those records.

		The session can add a log record, as every request does, also after it ended. It never changes or
		deletes one. A session that ended writes nothing else, and the refusal comes before the write.
		"""
		if _recording_impersonation_audit.get():
			return
		doctype_name = getattr(document, "doctype", None)
		is_log = isinstance(doctype_name, str) and doctype_name in INTERNAL_AUDIT_DOCTYPES
		read_insert_state = getattr(document, "is_new", None)
		is_restricted = isinstance(doctype_name, str) and doctype_name in RESTRICTED_WRITE_DOCTYPES
		if is_log and not is_restricted and not delete and (not callable(read_insert_state) or read_insert_state()):
			return
		if self._binding_for_write() is None:
			return
		if is_log or is_restricted:
			self._gateway.deny("This record type cannot be modified during impersonation.")
		if merge:
			self._gateway.deny("This operation is not permitted during impersonation.")

	def record_write(self, document: Any, *, action: str, previous_name: object = None) -> None:
		"""Record every application write during impersonation with the support session and operator.

		`previous_name` is the name before a rename. The other actions have no such detail.
		"""
		if _recording_impersonation_audit.get():
			return
		doctype_name = getattr(document, "doctype", None)
		if not isinstance(doctype_name, str) or not doctype_name or doctype_name in INTERNAL_AUDIT_DOCTYPES:
			return
		binding = self._binding_for_write()
		if binding is None:
			return
		record_name = str(getattr(document, "name", None) or "")
		rename_detail = {} if previous_name is None else {"previous_name": str(previous_name)}
		self._audit(
			{
				"event": "impersonated_write",
				"action": action,
				**rename_detail,
				"support_session": binding.support_session,
				"consent": binding.press_consent,
				"consent_version": binding.consent_version,
				"user_consent": binding.user_consent_id,
				"operator_issuer": binding.operator_issuer,
				"operator_subject": binding.operator_subject,
				"keycloak_session_id": binding.keycloak_session_id,
				"impersonated_by": binding.impersonated_by,
				"acting_as": binding.target_user,
				"reference_doctype": doctype_name,
				"reference_name": record_name,
			}
		)


def _press_check_session(session_key: str, site_name: str) -> Mapping[str, object]:
	from platform_core.identity import support_session

	return support_session._call_press(
		support_session.CHECK_METHOD,
		{"session_key": session_key, "site": site_name},
	)


def default_impersonation_service(
	*,
	press_verifier: Callable[[str, str], Mapping[str, object]] | None = None,
	clock: Callable[[], float] | None = None,
) -> SupportImpersonationService:
	"""Construct the production `SupportImpersonationService` for the active tenant site."""
	return SupportImpersonationService(
		consent_store=FrappeImpersonationConsentStore(),
		session_gateway=FrappeImpersonationSessionGateway(),
		press_verifier=_press_check_session if press_verifier is None else press_verifier,
		audit_recorder=FrappeImpersonationAuditRecorder(),
		clock=(lambda: time.time()) if clock is None else clock,
	)


def _resolve_change_action(document: Any) -> str:
	raw_action = getattr(document, "_action", None)
	if raw_action == "submit":
		return "submit"
	if raw_action == "cancel":
		return "cancel"
	if raw_action == "update_after_submit":
		return "update"
	before_save_fn = getattr(document, "get_doc_before_save", None)
	prior = before_save_fn() if callable(before_save_fn) else None
	return "insert" if prior is None else "update"


def guard_impersonated_write(
	document: Any,
	method: str | None = None,
	_old_name: object = None,
	_new_name: object = None,
	merge: object = False,
	*_more_args: object,
) -> None:
	"""`doc_events['*']` pre-write guard blocking restricted types and merges during impersonation.

	Only `before_rename` passes the old name, the new name and the merge flag.
	"""
	default_impersonation_service().guard_write(document, merge=bool(merge))


def audit_impersonated_write(document: Any, method: str | None = None) -> None:
	"""`doc_events['*']['on_change']` hook auditing every insert, update, submit and cancel."""
	default_impersonation_service().record_write(document, action=_resolve_change_action(document))


def audit_impersonated_rename(
	document: Any,
	method: str | None = None,
	old_name: object = None,
	*_more_args: object,
) -> None:
	"""`doc_events['*']['after_rename']` hook auditing document renames during impersonation."""
	default_impersonation_service().record_write(document, action="rename", previous_name=old_name)


def audit_impersonated_delete(document: Any, method: str | None = None) -> None:
	"""`doc_events['*']['on_trash']` hook auditing document deletions during impersonation."""
	default_impersonation_service().guard_write(document, delete=True)
	default_impersonation_service().record_write(document, action="delete")
