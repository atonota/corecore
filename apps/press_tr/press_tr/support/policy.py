"""Evaluate native Press Support Access records without granting an unbound tenant session (G-18, SA-42, CC-P230)."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

MAX_SUPPORT_HOURS = 24
MAX_ADMIN_HOURS = 3
SCOPE_FIELDS = ("login_as_administrator", "site_domains", "site_release_group", "bench_ssh")
IMMUTABLE_FIELDS = ("requested_by", "requested_team", "target_team", "reason")

SCOPE_VIEW = "view"
SCOPE_FOLLOW = "follow"
SCOPE_CONTROL = "control"
SCOPE_IMPERSONATE = "impersonate"
SUPPORT_SCOPES = (SCOPE_VIEW, SCOPE_FOLLOW, SCOPE_CONTROL, SCOPE_IMPERSONATE)
ENABLED_SUPPORT_SCOPES = (SCOPE_VIEW, SCOPE_FOLLOW)
CLOSED_SUPPORT_SCOPES = (SCOPE_CONTROL, SCOPE_IMPERSONATE)
SUPPORT_SCOPE_FIELD = "custom_ptr_support_scope"


class ConsentDenied(ValueError):
	"""The request does not carry valid, bounded customer consent."""


def _require(condition: bool) -> None:
	if not condition:
		raise ConsentDenied("Valid customer consent is required for support access.")


@dataclass(frozen=True, slots=True)
class SupportScopeDefinition:
	"""Immutable specification of one named customer support access scope."""

	name: str
	enabled: bool
	read_only: bool
	allows_administrator: bool
	allowed_hours: tuple[str, ...]
	max_hours: int


DEFAULT_SCOPE_DEFINITIONS: tuple[SupportScopeDefinition, ...] = (
	SupportScopeDefinition(
		name=SCOPE_VIEW,
		enabled=True,
		read_only=True,
		allows_administrator=False,
		allowed_hours=("3", "6", "12", "24"),
		max_hours=MAX_SUPPORT_HOURS,
	),
	SupportScopeDefinition(
		name=SCOPE_FOLLOW,
		enabled=True,
		read_only=True,
		allows_administrator=False,
		allowed_hours=("3", "6", "12", "24"),
		max_hours=MAX_SUPPORT_HOURS,
	),
	SupportScopeDefinition(
		name=SCOPE_CONTROL,
		enabled=False,
		read_only=False,
		allows_administrator=False,
		allowed_hours=(),
		max_hours=0,
	),
	SupportScopeDefinition(
		name=SCOPE_IMPERSONATE,
		enabled=False,
		read_only=False,
		allows_administrator=False,
		allowed_hours=(),
		max_hours=0,
	),
)


class SupportScopePolicy:
	"""Validates single-scope customer consent, per-scope duration bounds and non-escalation."""

	def __init__(
		self,
		definitions: tuple[SupportScopeDefinition, ...] = DEFAULT_SCOPE_DEFINITIONS,
	) -> None:
		self._definitions = {entry.name: entry for entry in definitions}

	def definition_for(self, scope_name: str) -> SupportScopeDefinition:
		_require(isinstance(scope_name, str) and scope_name in self._definitions)
		return self._definitions[scope_name]

	def require_enabled_scope(self, scope_name: Any) -> str:
		_require(isinstance(scope_name, str) and scope_name in self._definitions)
		definition = self._definitions[scope_name]
		_require(definition.enabled)
		return definition.name

	def resolve_record_scope(self, record: dict[str, Any]) -> str | None:
		"""Return the single active tenant support scope, or None for Press-only admin consent."""
		is_admin = _enabled(record, "login_as_administrator")
		raw_scope = record.get(SUPPORT_SCOPE_FIELD)
		if raw_scope in (None, ""):
			if is_admin:
				return None
			return SCOPE_VIEW
		definition = self.definition_for(raw_scope)
		_require(definition.enabled)
		# View and follow consents never combine with or turn into administrator access.
		_require(not is_admin and not definition.allows_administrator)
		return definition.name

	def allowed_hours_for(self, record: dict[str, Any]) -> int:
		allowed_for = str(record.get("allowed_for", ""))
		resolved_scope = self.resolve_record_scope(record)
		if resolved_scope is None:
			_require(allowed_for in {"3", "6", "12", "24"})
			hours = int(allowed_for)
			_require(hours <= MAX_ADMIN_HOURS)
			return hours
		definition = self.definition_for(resolved_scope)
		_require(allowed_for in definition.allowed_hours)
		hours = int(allowed_for)
		_require(0 < hours <= definition.max_hours)
		return hours


_DEFAULT_SCOPE_POLICY = SupportScopePolicy()


def _enabled(record: dict[str, Any], field: str) -> bool:
	flag = record.get(field, 0)
	_require(flag in (0, 1, "0", "1", None))
	return flag in (1, "1")


def _sites(record: dict[str, Any]) -> frozenset[str]:
	rows = record.get("resources")
	_require(isinstance(rows, (list, tuple)) and 0 < len(rows) <= 20)
	sites = set()
	for row in rows:
		_require(isinstance(row, dict) and row.get("document_type") == "Site")
		name = row.get("document_name")
		_require(isinstance(name, str) and bool(name.strip()))
		sites.add(name)
	_require(len(sites) == len(rows))
	return frozenset(sites)


def resolve_support_scope(
	record: dict[str, Any],
	*,
	scope_policy: SupportScopePolicy = _DEFAULT_SCOPE_POLICY,
) -> str | None:
	"""Resolve and validate the single support scope of a Support Access record."""
	return scope_policy.resolve_record_scope(record)


def _hours(
	record: dict[str, Any],
	*,
	scope_policy: SupportScopePolicy = _DEFAULT_SCOPE_POLICY,
) -> int:
	return scope_policy.allowed_hours_for(record)


def _shape(
	record: dict[str, Any],
	*,
	scope_policy: SupportScopePolicy = _DEFAULT_SCOPE_POLICY,
) -> None:
	for field in IMMUTABLE_FIELDS:
		field_value = record.get(field)
		_require(isinstance(field_value, str) and bool(field_value.strip()))
	_require(len(record["reason"]) <= 2000)
	_require(record["requested_by"] not in {"Guest", "Administrator"})
	_require(record["requested_team"] != record["target_team"])
	_sites(record)
	for field in SCOPE_FIELDS:
		_enabled(record, field)
	# SSH and release groups can expose other customers. This MVP grants site scope only.
	_require(not _enabled(record, "bench_ssh") and not _enabled(record, "site_release_group"))
	if _enabled(record, "login_as_administrator"):
		_require(len(_sites(record)) == 1 and not _enabled(record, "site_domains"))
	scope_policy.resolve_record_scope(record)
	_hours(record, scope_policy=scope_policy)


def validate_change(
	current: dict[str, Any],
	previous: dict[str, Any] | None,
	*,
	actor: str,
	customer_owner: str,
	now: datetime,
	scope_policy: SupportScopePolicy = _DEFAULT_SCOPE_POLICY,
) -> None:
	"""Validate a save using the customer owner read from the authoritative Team record."""
	_shape(current, scope_policy=scope_policy)
	_require(bool(actor) and actor != "Guest")
	if previous is None:
		_require(current["status"] == "Pending")
		_require(current["requested_by"] == actor)
		_require(current.get("access_allowed_till") is None)
		return

	for field in IMMUTABLE_FIELDS:
		_require(current.get(field) == previous.get(field))
	for field in SCOPE_FIELDS:
		_require(_enabled(current, field) == _enabled(previous, field))
	_require(scope_policy.resolve_record_scope(current) == scope_policy.resolve_record_scope(previous))
	_require(_sites(current) == _sites(previous))
	old, new = previous.get("status"), current.get("status")
	if old == "Pending" and new in {"Accepted", "Rejected"}:
		_require(actor == customer_owner and actor != current["requested_by"])
	elif old == "Accepted" and new == "Revoked":
		_require(actor == customer_owner and actor != current["requested_by"])
	elif old == "Accepted" and new == "Forfeited":
		_require(actor == current["requested_by"])
	else:
		_require(old == new and actor in {customer_owner, current["requested_by"]})

	if old == "Pending" and new == "Accepted":
		expiry = current.get("access_allowed_till")
		_require(isinstance(expiry, datetime))
		_require(now < expiry <= now + timedelta(hours=_hours(current, scope_policy=scope_policy)))
	else:
		_require(current.get("access_allowed_till") == previous.get("access_allowed_till"))
		if current.get("allowed_for") != previous.get("allowed_for"):
			_require(old == new == "Pending" and actor == customer_owner)


def authorize(
	grant: dict[str, Any],
	*,
	actor: str,
	team: str,
	site: str,
	administrator: bool,
	now: datetime,
	scope: str | None = None,
	scope_policy: SupportScopePolicy = _DEFAULT_SCOPE_POLICY,
) -> str:
	"""Recheck a persisted consent and its single scope for each use, including expiry boundary."""
	_shape(grant, scope_policy=scope_policy)
	_require(grant.get("status") == "Accepted")
	_require(grant["requested_by"] == actor and grant["requested_team"] == team)
	_require(site in _sites(grant))
	_require(_enabled(grant, "login_as_administrator") == administrator)
	grant_scope = scope_policy.resolve_record_scope(grant)
	if administrator:
		_require(grant_scope is None and scope is None)
	else:
		_require(grant_scope in ENABLED_SUPPORT_SCOPES)
		if scope is not None:
			checked_scope = scope_policy.require_enabled_scope(scope)
			_require(grant_scope == checked_scope)
	end = grant.get("access_allowed_till")
	_require(isinstance(end, datetime) and now < end)
	_require(bool(grant.get("name")))
	return grant["name"]
