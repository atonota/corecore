# SPDX-License-Identifier: MIT
"""Upgrade company sites in small groups, one group at a time (CC-76).

Each company has its own Frappe site. A new version first reaches a small group of sites.
The next group opens only after every site in the current group upgraded and stays healthy.

The site host is a constructor argument (`SiteProvider`). Tests pass a temporary provider;
the product passes the real host client. This module itself never starts a site, a shell or a
timer: an operator starts each group by calling `run_next_group`.

Rules:

1. Before any change, every site in the group must accept the target version.
   One incompatible site stops the group, and no site in it changes.
2. A failed upgrade or a failed health check restores every site of the group
   that this run touched to its previous version.
3. After a failure the group is "failed" and every later group is "held".
   A held group never runs in this rollout.
"""

from dataclasses import dataclass
from typing import Protocol

GROUP_WAITING = "waiting"
GROUP_OPEN = "open"
GROUP_DONE = "done"
GROUP_FAILED = "failed"
GROUP_HELD = "held"

REASON_INCOMPATIBLE = "incompatible_version"
REASON_UPGRADE_FAILED = "upgrade_failed"
REASON_UNHEALTHY = "unhealthy_after_upgrade"

DEFAULT_GROUP_SIZE = 2
MAX_ID_LENGTH = 100


class SiteProvider(Protocol):
	"""The site host operations a staged upgrade needs."""

	def version(self, site: str) -> str: ...

	def is_compatible(self, site: str, version: str) -> bool: ...

	def upgrade(self, site: str, version: str) -> None: ...

	def is_healthy(self, site: str) -> bool: ...

	def restore(self, site: str, version: str) -> None: ...


class UpgradeHeldError(RuntimeError):
	"""No group may run: an earlier group failed, or every group is done."""


@dataclass
class UpgradeGroup:
	id: str
	sites: tuple[str, ...]
	status: str = GROUP_WAITING


class StagedSiteUpgrade:
	def __init__(
		self,
		provider: SiteProvider,
		rollout_id: str,
		target_version: str,
		sites: list[str],
		group_size: int = DEFAULT_GROUP_SIZE,
	):
		self._provider = provider
		self.rollout_id = _identifier(rollout_id, "rollout_id")
		self.target_version = _identifier(target_version, "target_version")
		self.groups = _plan_groups(self.rollout_id, _site_names(sites), _size(group_size))
		self.groups[0].status = GROUP_OPEN

	def run_next_group(self) -> dict:
		group = self._open_group()
		previous = {site: self._provider.version(site) for site in group.sites}

		incompatible = [
			site for site in group.sites if not self._provider.is_compatible(site, self.target_version)
		]
		if incompatible:
			return self._fail(group, REASON_INCOMPATIBLE, incompatible, touched=[], previous=previous)

		touched = []
		for site in group.sites:
			touched.append(site)
			try:
				self._provider.upgrade(site, self.target_version)
			except Exception:
				return self._fail(group, REASON_UPGRADE_FAILED, [site], touched, previous)
			if not self._provider.is_healthy(site):
				return self._fail(group, REASON_UNHEALTHY, [site], touched, previous)

		group.status = GROUP_DONE
		following = self._following(group)
		if following:
			following.status = GROUP_OPEN
		return self._result(group, upgraded=list(group.sites), following=following)

	def _open_group(self) -> UpgradeGroup:
		for group in self.groups:
			if group.status == GROUP_OPEN:
				return group
		raise UpgradeHeldError(f"Rollout {self.rollout_id} has no open group.")

	def _following(self, group: UpgradeGroup) -> UpgradeGroup | None:
		index = self.groups.index(group) + 1
		return self.groups[index] if index < len(self.groups) else None

	def _fail(self, group, reason, failed_sites, touched, previous) -> dict:
		restored = []
		for site in touched:
			self._provider.restore(site, previous[site])
			restored.append(site)
		group.status = GROUP_FAILED
		for later in self.groups[self.groups.index(group) + 1 :]:
			later.status = GROUP_HELD
		return self._result(
			group,
			upgraded=[],
			following=self._following(group),
			reason=reason,
			failed_sites=failed_sites,
			restored=restored,
		)

	def _result(self, group, *, upgraded, following, **extra) -> dict:
		return {
			"rollout": self.rollout_id,
			"version": self.target_version,
			"group": group.id,
			"status": group.status,
			"upgraded": upgraded,
			"next_group": following.id if following else None,
			"next_group_status": following.status if following else None,
			**extra,
		}


def _plan_groups(rollout_id: str, sites: list[str], size: int) -> list[UpgradeGroup]:
	return [
		UpgradeGroup(id=f"{rollout_id}-{number}", sites=tuple(sites[start : start + size]))
		for number, start in enumerate(range(0, len(sites), size), start=1)
	]


def _identifier(value: object, field: str) -> str:
	if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_ID_LENGTH:
		raise ValueError(f"{field} must be text of 1 to {MAX_ID_LENGTH} characters.")
	return value.strip()


def _site_names(sites: object) -> list[str]:
	if not isinstance(sites, list | tuple) or not sites:
		raise ValueError("sites must be a non-empty list.")
	names = [_identifier(site, "site") for site in sites]
	if len(set(names)) != len(names):
		raise ValueError("sites must not repeat.")
	return names


def _size(value: object) -> int:
	if isinstance(value, bool) or not isinstance(value, int) or value < 1:
		raise ValueError("group_size must be a positive whole number.")
	return value
