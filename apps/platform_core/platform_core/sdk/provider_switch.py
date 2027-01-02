# SPDX-License-Identifier: MIT
"""CC-P715 (HYB-SDK02): single-writer reference provider switch with checked forward move and rollback.

The switch copies the writer's records, compares count, links, roles and version per record identity,
then moves the writer. Any mismatch halts it and the source stays the writer. Nothing is deleted.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Protocol, runtime_checkable

from platform_core.sdk import SDK_VERSION
from platform_core.sdk import frappe_repository as profile_check

TRIAL_ID = "sdk02"
FRAPPE_RANGE = ">=16.56.0,<17.0.0"
PERMITTED_ROLE = "SDK02 Provider Manager"
UNPERMITTED_ROLE = "SDK02 Provider Viewer"


class SwitchHaltedError(RuntimeError):
	"""The switch stopped before the writer moved."""

	http_status_code = 409

	def __init__(self, reason: str, detail: str) -> None:
		super().__init__(f"{reason}: {detail}")
		self.reason = reason


class SwitchPermissionError(PermissionError):
	http_status_code = 403


class ProductionSwitchRefusedError(RuntimeError):
	"""Switches run only on a compatible trial or test site."""


@dataclass(frozen=True, slots=True)
class ReferenceRecord:
	tenant_id: str
	record_id: str  # identity kept across providers
	reference: str  # provider-side reference mapped to record_id
	links: tuple[str, ...] = ()
	roles: frozenset[str] = frozenset()
	version: int = 1


@runtime_checkable
class ReferenceProvider(Protocol):
	"""Provider port; put_record upserts by record_id and returns the stored record."""

	name: str

	def read_records(self, tenant_id: str) -> tuple[ReferenceRecord, ...]: ...

	def put_record(self, record: ReferenceRecord) -> ReferenceRecord: ...


def verify_sdk02_trial_site(frappe_module=None) -> dict:
	"""Refuse production sites, and Frappe, SDK or licence outside the supported range."""
	runtime = profile_check._frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	if site_env not in {"trial", "test"}:
		raise ProductionSwitchRefusedError("sdk02 provider switch cannot run on a production site.")
	version = getattr(runtime, "__version__", None)
	licenses = [profile_check._declared_license(runtime, app) for app in ("frappe", "platform_core")]
	if not (
		profile_check._version_in_range(version, FRAPPE_RANGE)
		and profile_check._version_in_range(SDK_VERSION, profile_check.SDK_RANGE)
		and all(isinstance(lic, str) and lic.lower() in profile_check.ACCEPTED_LICENSES for lic in licenses)
	):
		raise ProductionSwitchRefusedError(
			f"sdk02 requires Frappe {FRAPPE_RANGE}, SDK {profile_check.SDK_RANGE} and MIT licence."
		)
	return {"trial": TRIAL_ID, "frappe_version": version, "sdk_version": SDK_VERSION, "license": "MIT"}


def _records(provider: ReferenceProvider, tenant_id: str) -> dict[str, ReferenceRecord]:
	records = {}
	for row in provider.read_records(tenant_id):
		if row.tenant_id != tenant_id:
			raise SwitchHaltedError("tenant_mismatch", "The provider returned another tenant's record.")
		if not row.record_id or row.record_id in records:
			raise SwitchHaltedError("invalid_identity", "The provider returned a missing or duplicate record ID.")
		records[row.record_id] = row
	return records


def _compare(source: Mapping[str, ReferenceRecord], target: Mapping[str, ReferenceRecord]) -> None:
	if set(target) != set(source):
		raise SwitchHaltedError(
			"partial_transfer", f"{len(target)} of {len(source)} records reached the target."
		)
	for record_id, expected in source.items():
		copied = target[record_id]
		if copied.roles != expected.roles:
			raise SwitchHaltedError("permission_mismatch", f"Roles of {record_id} differ on the target.")
		if tuple(copied.links) != tuple(expected.links) or not set(copied.links) <= set(target):
			raise SwitchHaltedError("link_mismatch", f"Links of {record_id} differ on the target.")
		if copied.version != expected.version:
			raise SwitchHaltedError("version_mismatch", f"Version of {record_id} differs on the target.")


class ProviderSwitch:
	"""Single-writer provider switch with forward move and rollback for each tenant."""

	def __init__(
		self,
		providers: Iterable[ReferenceProvider],
		writers: Mapping[str, str],
		*,
		roles: Collection[str],
		runtime=None,
	) -> None:
		self._providers = {provider.name: provider for provider in providers}
		self._writers = dict(writers)
		self._locks = {tenant: RLock() for tenant in self._writers}
		self._previous: dict[str, str] = {}
		self._roles = frozenset(roles)
		self._runtime = runtime

	def writer(self, tenant_id: str) -> ReferenceProvider:
		return self._providers[self._writers[tenant_id]]

	def save(self, record: ReferenceRecord) -> ReferenceRecord:
		"""Writes go to the tenant's writer only."""
		with self._locks[record.tenant_id]:
			return self.writer(record.tenant_id).put_record(record)

	def _authorize(self) -> None:
		if PERMITTED_ROLE not in self._roles:
			raise SwitchPermissionError("Role is not permitted to switch providers.")

	def rollback(self, tenant_id: str) -> dict:
		self._authorize()
		with self._locks[tenant_id]:
			if tenant_id not in self._previous:
				raise SwitchHaltedError("no_previous_provider", f"Tenant {tenant_id} has no switch to roll back.")
			return self.switch(tenant_id, self._previous[tenant_id])

	def switch(self, tenant_id: str, target_name: str) -> dict:
		self._authorize()
		with self._locks[tenant_id]:
			return self._transfer(tenant_id, target_name)

	def _transfer(self, tenant_id: str, target_name: str) -> dict:
		profile = verify_sdk02_trial_site(self._runtime)
		source, target = self.writer(tenant_id), self._providers[target_name]
		if source is target:
			raise SwitchHaltedError("already_active", "The target is already the active writer.")
		source_rows = _records(source, tenant_id)
		before = _records(target, tenant_id)
		unmatched = sorted(set(before) - set(source_rows))
		if unmatched:
			raise SwitchHaltedError(
				"unmatched_record", f"Target holds records missing at the source: {unmatched}."
			)
		try:
			for row in source_rows.values():
				target.put_record(row)
		except Exception as failure:
			raise SwitchHaltedError("partial_transfer", f"Target write failed: {failure}.") from failure
		copied = _records(target, tenant_id)
		_compare(source_rows, copied)
		self._previous[tenant_id], self._writers[tenant_id] = source.name, target.name
		mapping = {rid: (row.reference, copied[rid].reference) for rid, row in source_rows.items()}
		return {
			"tenant": tenant_id,
			"from": source.name,
			"to": target.name,
			"count": len(copied),
			"mapping": mapping,
			"profile": profile,
		}
