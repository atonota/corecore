"""Support access bound to institution approval and record scope (G-59, G-82, SA-40, CC-27).

Support access on a tenant site is granted only after an authorized approver of that institution
approves a bounded request carrying the reason, the explicit record scope and the expiration time.
The approval records the approving person and timestamp, stays bound to the single support operator
and institution, grants read-only access to the approved records only and never grants a general
administrator role.

This module has no top-level Frappe dependency. `SupportAccessService` takes its persistence store,
tenant context, record reader and clock through its constructor.
"""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

OPS_BFF = "ops-bff"
PENDING = "Pending"
ACTIVE = "Active"
REVOKED = "Revoked"

APPROVAL_CACHE_PREFIX = "plt_support_approval:"
MAX_REASON_LENGTH = 2000
MAX_IDENTIFIER_LENGTH = 140
MAX_SCOPE_RECORDS = 20
MAX_APPROVAL_SECONDS = 24 * 3600

FORBIDDEN_OPERATOR_ROLES = frozenset({"Administrator", "System Manager", "Tenant Admin"})
NON_READABLE_FIELDTYPES = frozenset(
	{
		"Password",
		"Section Break",
		"Column Break",
		"Tab Break",
		"HTML",
		"Button",
		"Table",
		"Table MultiSelect",
	}
)
RESTRICTED_DOCTYPES = frozenset(
	{
		"User",
		"Role",
		"Role Profile",
		"Has Role",
		"User Role Profile",
		"DocPerm",
		"Custom DocPerm",
		"Custom Role",
		"User Permission",
		"Property Setter",
		"DocShare",
		"Module Def",
		"DocType",
		"OAuth Bearer Token",
		"OAuth Client",
		"OAuth Authorization Code",
		"Social Login Key",
		"Connected App",
		"Token Cache",
		"PLT Identity Link",
		"PLT Identity Deletion",
		"PLT Support Session",
		"PLT Access Rule",
		"PLT Tenant Settings",
		"PLT Tenant Branding",
		"System Settings",
		"__Auth",
	}
)


class SupportAccessDeniedError(Exception):
	"""Refusal with a fixed reason code. Frappe maps `http_status_code` to the response status."""

	http_status_code = 403

	def __init__(self, reason: str) -> None:
		super().__init__(reason)
		self.reason = reason


def _time(timestamp: object) -> float | None:
	if isinstance(timestamp, bool) or not isinstance(timestamp, int | float) or not math.isfinite(timestamp):
		return None
	return float(timestamp)


def _has_control_character(text: str, *, allow_whitespace: bool = False) -> bool:
	for character in text:
		code = ord(character)
		if code == 127:
			return True
		if code < 32 and not (allow_whitespace and character in {"\n", "\t"}):
			return True
	return False


def _clean_identifier(raw: object, *, reason: str) -> str:
	if not isinstance(raw, str):
		raise SupportAccessDeniedError(reason)
	cleaned = raw.strip()
	if (
		not cleaned
		or len(cleaned) > MAX_IDENTIFIER_LENGTH
		or cleaned == "*"
		or _has_control_character(cleaned)
	):
		raise SupportAccessDeniedError(reason)
	return cleaned


@dataclass(frozen=True)
class RecordScope:
	"""One specific record (`doctype`, `record_name`) covered by a support approval."""

	doctype: str
	record_name: str

	def __post_init__(self) -> None:
		cleaned_doctype = _clean_identifier(self.doctype, reason="invalid_scope")
		if "*" in cleaned_doctype:
			raise SupportAccessDeniedError("invalid_scope")
		if cleaned_doctype in RESTRICTED_DOCTYPES:
			raise SupportAccessDeniedError("restricted_doctype")
		cleaned_record = _clean_identifier(self.record_name, reason="invalid_scope")
		object.__setattr__(self, "doctype", cleaned_doctype)
		object.__setattr__(self, "record_name", cleaned_record)

	def to_dict(self) -> dict[str, str]:
		return {"doctype": self.doctype, "record_name": self.record_name}

	@classmethod
	def coerce(cls, candidate: object) -> RecordScope:
		if isinstance(candidate, cls):
			return candidate
		if isinstance(candidate, tuple | list) and len(candidate) == 2:
			return cls(doctype=candidate[0], record_name=candidate[1])
		if isinstance(candidate, dict) and set(candidate) == {"doctype", "record_name"}:
			return cls(doctype=candidate["doctype"], record_name=candidate["record_name"])
		raise SupportAccessDeniedError("invalid_scope")


@dataclass(frozen=True)
class SupportSession:
	name: str
	status: str | None
	operator_issuer: str
	operator_subject: str
	consent_given_at: float | None
	consent_expires_at: float | None
	consent_revoked_at: float | None = None
	organization: str | None = None
	scope: tuple[RecordScope, ...] | None = None
	approved_by: str | None = None
	reason: str | None = None


def authorize(
	claims: dict,
	session: SupportSession | None,
	*,
	now: float,
	organization: str | None = None,
	target: RecordScope | tuple[str, str] | dict[str, str] | None = None,
) -> dict:
	"""Return the read-only support grant, or raise `SupportAccessDeniedError`."""
	if claims.get("azp") != OPS_BFF:
		raise SupportAccessDeniedError("not_support_service")
	if session is None:
		raise SupportAccessDeniedError("no_support_session")
	if session.status != ACTIVE:
		raise SupportAccessDeniedError("session_not_active")

	given = _time(session.consent_given_at)
	if given is None or given > now:
		raise SupportAccessDeniedError("no_consent")
	if _time(session.consent_revoked_at) is not None:
		raise SupportAccessDeniedError("consent_revoked")
	expires = _time(session.consent_expires_at)
	if expires is None or now >= expires:
		raise SupportAccessDeniedError("consent_expired")

	issuer, subject = claims.get("iss"), claims.get("sub")
	if (
		not isinstance(issuer, str)
		or not isinstance(subject, str)
		or not subject
		or (issuer, subject) != (session.operator_issuer, session.operator_subject)
	):
		raise SupportAccessDeniedError("operator_mismatch")

	if organization is not None or session.organization is not None:
		if (
			not isinstance(organization, str)
			or not organization.strip()
			or session.organization != organization.strip()
		):
			raise SupportAccessDeniedError("organization_mismatch")

	if target is not None:
		checked_target = RecordScope.coerce(target)
		if not session.scope or checked_target not in session.scope:
			raise SupportAccessDeniedError("out_of_scope")

	grant: dict[str, object] = {
		"support_session": session.name,
		"operator": {"issuer": issuer, "subject": subject},
		"read_only": True,
	}
	if session.organization is not None:
		grant["organization"] = session.organization
	if session.scope is not None:
		grant["scope"] = [entry.to_dict() for entry in session.scope]
	return grant


@dataclass(frozen=True)
class SupportApproval:
	"""Immutable institution-scoped support access request and approval record."""

	approval_id: str
	organization: str
	site: str
	operator: str
	reason: str
	scope: tuple[RecordScope, ...]
	requested_at: float
	expires_at: float
	status: str
	approved_by: str | None = None
	approved_at: float | None = None
	revoked_by: str | None = None
	revoked_at: float | None = None

	def covers(self, doctype: str, record_name: str) -> bool:
		return any(entry.doctype == doctype and entry.record_name == record_name for entry in self.scope)

	def is_active_at(self, now: float) -> bool:
		approved_moment = _time(self.approved_at)
		expiry_moment = _time(self.expires_at)
		return (
			self.status == ACTIVE
			and bool(self.approved_by)
			and self.approved_by != self.operator
			and approved_moment is not None
			and approved_moment <= now
			and self.revoked_at is None
			and expiry_moment is not None
			and now < expiry_moment
		)

	def to_dict(self) -> dict[str, object]:
		return {
			"approval_id": self.approval_id,
			"organization": self.organization,
			"site": self.site,
			"operator": self.operator,
			"reason": self.reason,
			"scope": [entry.to_dict() for entry in self.scope],
			"requested_at": self.requested_at,
			"expires_at": self.expires_at,
			"status": self.status,
			"approved_by": self.approved_by,
			"approved_at": self.approved_at,
			"revoked_by": self.revoked_by,
			"revoked_at": self.revoked_at,
		}

	@classmethod
	def from_dict(cls, payload: object) -> SupportApproval | None:
		if not isinstance(payload, dict):
			return None
		try:
			approval_id = _clean_identifier(payload.get("approval_id"), reason="invalid_approval")
			organization = _clean_identifier(payload.get("organization"), reason="invalid_approval")
			site = _clean_identifier(payload.get("site"), reason="invalid_approval")
			operator = _clean_identifier(payload.get("operator"), reason="invalid_approval")
			reason_text = _normalize_reason(payload.get("reason"))
			scope_entries = _normalize_scope(payload.get("scope"))
			requested_at = _time(payload.get("requested_at"))
			expires_at = _time(payload.get("expires_at"))
			status = payload.get("status")
			if requested_at is None or expires_at is None or status not in {PENDING, ACTIVE, REVOKED}:
				return None
			raw_approved_by = payload.get("approved_by")
			approved_by = (
				_clean_identifier(raw_approved_by, reason="invalid_approval")
				if raw_approved_by is not None
				else None
			)
			raw_approved_at = payload.get("approved_at")
			approved_at = _time(raw_approved_at) if raw_approved_at is not None else None
			if raw_approved_at is not None and approved_at is None:
				return None
			raw_revoked_by = payload.get("revoked_by")
			revoked_by = (
				_clean_identifier(raw_revoked_by, reason="invalid_approval")
				if raw_revoked_by is not None
				else None
			)
			raw_revoked_at = payload.get("revoked_at")
			revoked_at = _time(raw_revoked_at) if raw_revoked_at is not None else None
			if raw_revoked_at is not None and revoked_at is None:
				return None
			return cls(
				approval_id=approval_id,
				organization=organization,
				site=site,
				operator=operator,
				reason=reason_text,
				scope=scope_entries,
				requested_at=requested_at,
				expires_at=expires_at,
				status=status,
				approved_by=approved_by,
				approved_at=approved_at,
				revoked_by=revoked_by,
				revoked_at=revoked_at,
			)
		except SupportAccessDeniedError:
			return None


def _normalize_reason(raw: object) -> str:
	if not isinstance(raw, str):
		raise SupportAccessDeniedError("invalid_reason")
	cleaned = raw.strip()
	if (
		not cleaned
		or len(cleaned) > MAX_REASON_LENGTH
		or _has_control_character(cleaned, allow_whitespace=True)
	):
		raise SupportAccessDeniedError("invalid_reason")
	return cleaned


def _normalize_scope(raw: object) -> tuple[RecordScope, ...]:
	if not isinstance(raw, list | tuple) or not (1 <= len(raw) <= MAX_SCOPE_RECORDS):
		raise SupportAccessDeniedError("invalid_scope")
	unique: list[RecordScope] = []
	seen: set[RecordScope] = set()
	for entry in raw:
		target = RecordScope.coerce(entry)
		if target not in seen:
			seen.add(target)
			unique.append(target)
	return tuple(unique)


class Clock(Protocol):
	def now(self) -> float: ...


class SystemClock:
	"""Wall-clock time source in Unix seconds."""

	def now(self) -> float:
		return time.time()


class CallableClock:
	"""Clock adapter backed by an injected callable."""

	def __init__(self, reader: Callable[[], float]) -> None:
		self._reader = reader

	def now(self) -> float:
		return float(self._reader())


class ApprovalStore(Protocol):
	def save(self, approval: SupportApproval, *, now: float) -> None: ...

	def get(self, approval_id: str) -> SupportApproval | None: ...

	def read_back(self, approval_id: str) -> SupportApproval | None: ...

	def list_for_operator(self, organization: str, operator: str) -> Sequence[SupportApproval]: ...


class TenantContext(Protocol):
	def current_user(self) -> str: ...

	def current_organization(self) -> str: ...

	def current_site(self) -> str: ...

	def roles_of(self, user: str) -> Collection[str]: ...

	def user_enabled(self, user: str) -> bool: ...

	def is_eligible_operator(self, user: str) -> bool: ...

	def can_approve(self, user: str, organization: str) -> bool: ...


class RecordReader(Protocol):
	def read_record(self, doctype: str, record_name: str) -> dict[str, object]: ...


class InMemoryApprovalStore:
	"""In-memory `ApprovalStore` implementation for isolated tests and local sandboxes."""

	def __init__(self) -> None:
		self._by_id: dict[str, SupportApproval] = {}
		self._by_operator: dict[tuple[str, str], list[str]] = {}

	def save(self, approval: SupportApproval, *, now: float) -> None:
		self._by_id[approval.approval_id] = approval
		bucket = self._by_operator.setdefault((approval.organization, approval.operator), [])
		if approval.approval_id not in bucket:
			bucket.append(approval.approval_id)

	def get(self, approval_id: str) -> SupportApproval | None:
		return self._by_id.get(approval_id)

	def read_back(self, approval_id: str) -> SupportApproval | None:
		return self.get(approval_id)

	def list_for_operator(self, organization: str, operator: str) -> tuple[SupportApproval, ...]:
		ids = self._by_operator.get((organization, operator), ())
		return tuple(self._by_id[approval_id] for approval_id in ids if approval_id in self._by_id)


class FrappeApprovalStore:
	"""Site-scoped cache store for support approvals."""

	def __init__(self, cache: object) -> None:
		self._cache = cache

	@staticmethod
	def _record_key(approval_id: str) -> str:
		return f"{APPROVAL_CACHE_PREFIX}id:{approval_id}"

	@staticmethod
	def _index_key(organization: str, operator: str) -> str:
		return f"{APPROVAL_CACHE_PREFIX}operator:{organization}:{operator}"

	def save(self, approval: SupportApproval, *, now: float) -> None:
		ttl_seconds = max(1, math.ceil(approval.expires_at - now))
		set_entry = self._cache.set_value  # type: ignore[attr-defined]
		get_entry = self._cache.get_value  # type: ignore[attr-defined]
		set_entry(self._record_key(approval.approval_id), approval.to_dict(), expires_in_sec=ttl_seconds)

		index_key = self._index_key(approval.organization, approval.operator)
		existing_ids = get_entry(index_key)
		kept_ids: list[str] = []
		max_expiry = approval.expires_at
		if isinstance(existing_ids, list):
			for candidate_id in existing_ids:
				if not isinstance(candidate_id, str) or candidate_id == approval.approval_id:
					continue
				loaded = self.get(candidate_id)
				if loaded is not None and loaded.expires_at > now:
					kept_ids.append(candidate_id)
					max_expiry = max(max_expiry, loaded.expires_at)
		kept_ids.append(approval.approval_id)
		index_ttl = max(1, math.ceil(max_expiry - now))
		set_entry(index_key, kept_ids, expires_in_sec=index_ttl)

	def get(self, approval_id: str) -> SupportApproval | None:
		if not isinstance(approval_id, str) or not approval_id.strip():
			return None
		get_entry = getattr(self._cache, "get_value", None)
		if not callable(get_entry):
			return None
		return SupportApproval.from_dict(get_entry(self._record_key(approval_id.strip())))

	def read_back(self, approval_id: str) -> SupportApproval | None:
		"""Read the stored approval from the server. The cache client hides a failed write."""
		get_entry = self._cache.get_value  # type: ignore[attr-defined]
		return SupportApproval.from_dict(get_entry(self._record_key(approval_id), use_local_cache=False))

	def list_for_operator(self, organization: str, operator: str) -> tuple[SupportApproval, ...]:
		get_entry = getattr(self._cache, "get_value", None)
		if not callable(get_entry):
			return ()
		stored_ids = get_entry(self._index_key(organization, operator))
		if not isinstance(stored_ids, list):
			return ()
		found: list[SupportApproval] = []
		for candidate_id in stored_ids:
			if not isinstance(candidate_id, str):
				continue
			loaded = self.get(candidate_id)
			if loaded is not None and loaded.organization == organization and loaded.operator == operator:
				found.append(loaded)
		return tuple(found)


class FrappeTenantContext:
	"""Reads the tenant site, institution, roles and membership from an injected Frappe module."""

	def __init__(
		self,
		framework: object,
		*,
		active_membership_reader: Callable[[str | None, str], str | None],
	) -> None:
		self._framework = framework
		self._active_membership = active_membership_reader

	def _conf(self) -> dict:
		direct = getattr(self._framework, "conf", None)
		if isinstance(direct, dict):
			return direct
		local = getattr(self._framework, "local", None)
		nested = getattr(local, "conf", None)
		return nested if isinstance(nested, dict) else {}

	def current_user(self) -> str:
		session = getattr(self._framework, "session", None)
		user = getattr(session, "user", "")
		return user if isinstance(user, str) else ""

	def current_organization(self) -> str:
		configured = self._conf().get("keycloak_organization_id")
		return configured.strip() if isinstance(configured, str) else ""

	def current_site(self) -> str:
		local = getattr(self._framework, "local", None)
		site = getattr(local, "site", "")
		return site.strip() if isinstance(site, str) else ""

	def roles_of(self, user: str) -> tuple[str, ...]:
		get_roles = getattr(self._framework, "get_roles", None)
		if not callable(get_roles):
			return ()
		return tuple(role for role in get_roles(user) if isinstance(role, str))

	def user_enabled(self, user: str) -> bool:
		if not user or user in {"Guest", "Administrator"}:
			return False
		database = getattr(self._framework, "db", None)
		get_column = getattr(database, "get_value", None)
		if not callable(get_column):
			return False
		return bool(get_column("User", user, "enabled"))

	def is_eligible_operator(self, user: str) -> bool:
		if not user or user in {"Guest", "Administrator"}:
			return False
		configured = self._conf().get("support_session_user")
		if isinstance(configured, str) and user == configured:
			return True
		if isinstance(configured, list | tuple | set | frozenset) and user in configured:
			return True
		local = getattr(self._framework, "local", None)
		return getattr(local, "support_operator", None) == user

	def can_approve(self, user: str, organization: str) -> bool:
		if not user or user in {"Guest", "Administrator"}:
			return False
		if not organization or organization != self.current_organization():
			return False
		if not self.user_enabled(user):
			return False
		if "Tenant Admin" not in self.roles_of(user):
			return False
		return bool(self._active_membership(user, organization))


class FrappeRecordReader:
	"""Reads a single permitted record snapshot without exposing secrets or hidden fields."""

	def __init__(self, framework: object) -> None:
		self._framework = framework

	def read_record(self, doctype: str, record_name: str) -> dict[str, object]:
		if doctype in RESTRICTED_DOCTYPES:
			raise SupportAccessDeniedError("restricted_doctype")
		database = getattr(self._framework, "db", None)
		exists = getattr(database, "exists", None)
		if not callable(exists) or not exists("DocType", doctype):
			raise SupportAccessDeniedError("record_not_found")
		meta = self._framework.get_meta(doctype)  # type: ignore[attr-defined]
		if getattr(meta, "istable", 0) or getattr(meta, "is_virtual", 0):
			raise SupportAccessDeniedError("restricted_doctype")
		masked_fn = getattr(meta, "get_masked_fields", None)
		masked = {getattr(field, "fieldname", None) for field in (masked_fn() if callable(masked_fn) else ())}
		does_not_exist = getattr(self._framework, "DoesNotExistError", LookupError)
		try:
			doc = self._framework.get_doc(doctype, record_name)  # type: ignore[attr-defined]
		except does_not_exist as missing:
			raise SupportAccessDeniedError("record_not_found") from missing

		visible_fields: dict[str, object] = {}
		for field in getattr(meta, "fields", ()) or ():
			fieldname = getattr(field, "fieldname", None)
			fieldtype = getattr(field, "fieldtype", None)
			hidden = bool(getattr(field, "hidden", 0))
			if (
				not isinstance(fieldname, str)
				or not fieldname
				or hidden
				or fieldname in masked
				or fieldtype in NON_READABLE_FIELDTYPES
			):
				continue
			visible_fields[fieldname] = doc.get(fieldname)
		return {
			"doctype": doctype,
			"name": doc.name,
			"fields": visible_fields,
		}


class SupportAccessService:
	"""Coordinates institution-approved, record-scoped, read-only support access."""

	def __init__(
		self,
		*,
		store: ApprovalStore,
		context: TenantContext,
		records: RecordReader,
		clock: Clock | None = None,
	) -> None:
		self._store = store
		self._context = context
		self._records = records
		self._clock = clock if clock is not None else SystemClock()

	def _now(self) -> float:
		current = _time(self._clock.now())
		if current is None:
			raise SupportAccessDeniedError("invalid_clock")
		return current

	def _require_actor(self) -> str:
		actor = self._context.current_user()
		if not isinstance(actor, str) or not actor.strip() or actor.strip() == "Guest":
			raise SupportAccessDeniedError("unauthenticated")
		return actor.strip()

	def _require_organization(self) -> str:
		organization = self._context.current_organization()
		if not isinstance(organization, str) or not organization.strip():
			raise SupportAccessDeniedError("missing_organization")
		return _clean_identifier(organization, reason="missing_organization")

	def _require_site(self) -> str:
		site = self._context.current_site()
		if not isinstance(site, str) or not site.strip():
			raise SupportAccessDeniedError("missing_site")
		return _clean_identifier(site, reason="missing_site")

	def _require_valid_operator(self, operator: str) -> str:
		cleaned = _clean_identifier(operator, reason="invalid_operator")
		if cleaned in {"Guest", "Administrator"}:
			raise SupportAccessDeniedError("administrator_role_forbidden")
		if not self._context.is_eligible_operator(cleaned) or not self._context.user_enabled(cleaned):
			raise SupportAccessDeniedError("invalid_operator")
		roles = set(self._context.roles_of(cleaned))
		if FORBIDDEN_OPERATOR_ROLES & roles:
			raise SupportAccessDeniedError("administrator_role_forbidden")
		return cleaned

	def submit_request(
		self,
		*,
		operator: str,
		reason: str,
		scope: Sequence[object],
		expires_at: float,
	) -> SupportApproval:
		"""Submit reason, record scope and end time for institution approval."""
		actor = self._require_actor()
		organization = self._require_organization()
		site = self._require_site()
		now = self._now()

		checked_operator = self._require_valid_operator(operator)
		if actor != checked_operator and not self._context.can_approve(actor, organization):
			raise SupportAccessDeniedError("operator_mismatch")

		cleaned_reason = _normalize_reason(reason)
		checked_scope = _normalize_scope(scope)
		checked_expiry = _time(expires_at)
		if checked_expiry is None or checked_expiry <= now or checked_expiry > now + MAX_APPROVAL_SECONDS:
			raise SupportAccessDeniedError("invalid_expiry")

		approval = SupportApproval(
			approval_id=f"SUP-{secrets.token_hex(12)}",
			organization=organization,
			site=site,
			operator=checked_operator,
			reason=cleaned_reason,
			scope=checked_scope,
			requested_at=now,
			expires_at=checked_expiry,
			status=PENDING,
		)
		self._store.save(approval, now=now)
		return approval

	def approve_request(self, approval_id: str) -> SupportApproval:
		"""Approve a pending request as an authorized approver of the same institution."""
		approver = self._require_actor()
		organization = self._require_organization()
		site = self._require_site()
		now = self._now()

		cleaned_id = _clean_identifier(approval_id, reason="no_approval")
		pending = self._store.get(cleaned_id)
		if pending is None:
			raise SupportAccessDeniedError("no_approval")
		if pending.organization != organization or pending.site != site:
			raise SupportAccessDeniedError("organization_mismatch")
		if approver == pending.operator:
			raise SupportAccessDeniedError("self_approval_forbidden")
		if not self._context.can_approve(approver, organization):
			raise SupportAccessDeniedError("approver_not_authorized")
		if (
			pending.status != PENDING
			or pending.approved_by is not None
			or pending.approved_at is not None
			or pending.revoked_at is not None
		):
			raise SupportAccessDeniedError("invalid_approval_state")
		if now >= pending.expires_at:
			raise SupportAccessDeniedError("consent_expired")
		# Re-check that the operator still holds no general administrator role.
		self._require_valid_operator(pending.operator)

		approved = replace(
			pending,
			status=ACTIVE,
			approved_by=approver,
			approved_at=now,
		)
		self._store.save(approved, now=now)
		return approved

	def require_approver(self) -> str:
		"""The signed-in user when they may approve for this institution. Otherwise `SupportAccessDeniedError`."""
		approver = self._require_actor()
		if not self._context.can_approve(approver, self._require_organization()):
			raise SupportAccessDeniedError("approver_not_authorized")
		return approver

	def require_stored(self, approval: SupportApproval) -> SupportApproval:
		"""Return `approval` when the store really holds it. Otherwise `SupportAccessDeniedError`."""
		if self._store.read_back(approval.approval_id) != approval:
			raise SupportAccessDeniedError("not_stored")
		return approval

	def active_approvals(self, *, operator: str, target: object) -> tuple[SupportApproval, ...]:
		"""The active approvals of this institution and site that open `target` for `operator`."""
		self.require_approver()
		organization, site, now = self._require_organization(), self._require_site(), self._now()
		scope = RecordScope.coerce(target)
		return tuple(
			approval
			for approval in self._store.list_for_operator(organization, operator)
			if approval.site == site
			and approval.is_active_at(now)
			and approval.covers(scope.doctype, scope.record_name)
		)

	def revoke_request(self, approval_id: str) -> SupportApproval:
		"""Revoke an approved request immediately."""
		actor = self._require_actor()
		organization = self._require_organization()
		site = self._require_site()
		now = self._now()

		cleaned_id = _clean_identifier(approval_id, reason="no_approval")
		existing = self._store.get(cleaned_id)
		if existing is None:
			raise SupportAccessDeniedError("no_approval")
		if existing.organization != organization or existing.site != site:
			raise SupportAccessDeniedError("organization_mismatch")
		if actor != existing.operator and not self._context.can_approve(actor, organization):
			raise SupportAccessDeniedError("approver_not_authorized")
		if existing.status != ACTIVE or existing.revoked_at is not None:
			raise SupportAccessDeniedError("invalid_approval_state")

		revoked = replace(
			existing,
			status=REVOKED,
			revoked_by=actor,
			revoked_at=now,
		)
		self._store.save(revoked, now=now)
		return revoked

	def _verify_approval_for_record(
		self,
		approval: SupportApproval | None,
		*,
		actor: str,
		organization: str,
		site: str,
		target: RecordScope,
		now: float,
	) -> SupportApproval:
		if approval is None:
			raise SupportAccessDeniedError("no_approval")
		if approval.organization != organization or approval.site != site:
			raise SupportAccessDeniedError("organization_mismatch")
		if approval.operator != actor:
			raise SupportAccessDeniedError("operator_mismatch")
		if approval.revoked_at is not None or approval.status == REVOKED:
			raise SupportAccessDeniedError("consent_revoked")
		if approval.status != ACTIVE or not approval.approved_by or approval.approved_at is None:
			raise SupportAccessDeniedError("not_approved")
		if approval.approved_by == approval.operator or approval.approved_at > now:
			raise SupportAccessDeniedError("not_approved")
		if now >= approval.expires_at:
			raise SupportAccessDeniedError("consent_expired")
		if not approval.covers(target.doctype, target.record_name):
			raise SupportAccessDeniedError("out_of_scope")
		return approval

	def _find_matching_approval(
		self,
		*,
		actor: str,
		organization: str,
		site: str,
		target: RecordScope,
		now: float,
		approval_id: str | None = None,
	) -> SupportApproval:
		if approval_id is not None:
			cleaned_id = _clean_identifier(approval_id, reason="no_approval")
			return self._verify_approval_for_record(
				self._store.get(cleaned_id),
				actor=actor,
				organization=organization,
				site=site,
				target=target,
				now=now,
			)

		candidates = self._store.list_for_operator(organization, actor)
		if not candidates:
			raise SupportAccessDeniedError("no_approval")
		last_reason = "no_approval"
		for candidate in candidates:
			try:
				return self._verify_approval_for_record(
					candidate,
					actor=actor,
					organization=organization,
					site=site,
					target=target,
					now=now,
				)
			except SupportAccessDeniedError as refusal:
				last_reason = refusal.reason
		raise SupportAccessDeniedError(last_reason)

	def require_approval(
		self,
		*,
		doctype: str,
		record_name: str,
		approval_id: str | None = None,
	) -> SupportApproval:
		"""The active approval of the signed-in operator that covers `(doctype, record_name)`.

		The approval must be for this institution and this site. Otherwise `SupportAccessDeniedError`.
		"""
		actor = self._require_actor()
		self._require_valid_operator(actor)
		organization = self._require_organization()
		site = self._require_site()
		now = self._now()
		return self._find_matching_approval(
			actor=actor,
			organization=organization,
			site=site,
			target=RecordScope(doctype=doctype, record_name=record_name),
			now=now,
			approval_id=approval_id,
		)

	def open_record(
		self,
		*,
		doctype: str,
		record_name: str,
		approval_id: str | None = None,
	) -> dict[str, object]:
		"""Open one record in read-only mode when covered by an active institution approval."""
		approval = self.require_approval(doctype=doctype, record_name=record_name, approval_id=approval_id)
		target = RecordScope(doctype=doctype, record_name=record_name)
		snapshot = self._records.read_record(target.doctype, target.record_name)
		return {
			"approval_id": approval.approval_id,
			"organization": approval.organization,
			"operator": approval.operator,
			"approved_by": approval.approved_by,
			"approved_at": approval.approved_at,
			"doctype": snapshot["doctype"],
			"name": snapshot["name"],
			"fields": dict(snapshot.get("fields") or {}),  # type: ignore[arg-type]
			"read_only": True,
		}

	def allows_record(
		self,
		*,
		doctype: str,
		record_name: str,
		operation: str = "read",
		user: str | None = None,
	) -> bool:
		"""True only when `user` has an active institution approval for reading `(doctype, record_name)`."""
		if operation != "read":
			return False
		actor = user if user is not None else self._context.current_user()
		try:
			checked_actor = self._require_valid_operator(actor)
			organization = self._require_organization()
			site = self._require_site()
			now = self._now()
			target = RecordScope(doctype=doctype, record_name=record_name)
			self._find_matching_approval(
				actor=checked_actor,
				organization=organization,
				site=site,
				target=target,
				now=now,
			)
		except SupportAccessDeniedError:
			return False
		return True

	def allowed_record_names(self, *, doctype: str, user: str | None = None) -> tuple[str, ...]:
		"""All record names of `doctype` that `user` may currently read under institution approvals."""
		actor = user if user is not None else self._context.current_user()
		try:
			cleaned_doctype = _clean_identifier(doctype, reason="invalid_scope")
			if "*" in cleaned_doctype or cleaned_doctype in RESTRICTED_DOCTYPES:
				return ()
			checked_actor = self._require_valid_operator(actor)
			organization = self._require_organization()
			site = self._require_site()
			now = self._now()
		except SupportAccessDeniedError:
			return ()

		allowed: list[str] = []
		seen: set[str] = set()
		for candidate in self._store.list_for_operator(organization, checked_actor):
			if candidate.organization != organization or candidate.site != site:
				continue
			if not candidate.is_active_at(now):
				continue
			for entry in candidate.scope:
				if entry.doctype == cleaned_doctype and entry.record_name not in seen:
					seen.add(entry.record_name)
					allowed.append(entry.record_name)
		return tuple(allowed)
