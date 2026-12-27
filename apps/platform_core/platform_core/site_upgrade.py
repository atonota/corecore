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

Maintenance windows (CC-P273): when the rollout gets `site_windows` and a `clock`, the open group
takes only the sites whose own maintenance window (CC-77) contains the current instant.

4. A site outside its window stays for the next group.
5. A site without a valid window joins no group. The preview gives the reason.
6. Without any site inside its window, the run changes nothing and the group stays open.

`preview_next_group` shows each site's local window and its UTC equivalent before a run.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

GROUP_WAITING = "waiting"
GROUP_OPEN = "open"
GROUP_DONE = "done"
GROUP_FAILED = "failed"
GROUP_HELD = "held"

REASON_INCOMPATIBLE = "incompatible_version"
REASON_UPGRADE_FAILED = "upgrade_failed"
REASON_UNHEALTHY = "unhealthy_after_upgrade"
REASON_NO_SITE_IN_WINDOW = "no_site_in_maintenance_window"
REASON_OUTSIDE_WINDOW = "outside_maintenance_window"
REASON_NO_WINDOW = "no_maintenance_window"
REASON_GROUP_FULL = "group_full"

SITE_SELECTED = "selected"
SITE_DEFERRED = "deferred"
SITE_EXCLUDED = "excluded"

DEFAULT_GROUP_SIZE = 2
MAX_ID_LENGTH = 100


class SiteProvider(Protocol):
	"""The site host operations a staged upgrade needs."""

	def version(self, site: str) -> str: ...

	def is_compatible(self, site: str, version: str) -> bool: ...

	def upgrade(self, site: str, version: str) -> None: ...

	def is_healthy(self, site: str) -> bool: ...

	def restore(self, site: str, version: str) -> None: ...


class SiteWindowLookup(Protocol):
	"""Returns a site's parsed maintenance window, or None when it has no valid window.

	`platform_core.maintenance_window.MaintenanceWriteGuard` provides this for real sites.
	"""

	def window(self, site: str): ...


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
		site_windows: SiteWindowLookup | None = None,
		clock: Callable[[], datetime] | None = None,
	):
		if site_windows is not None and clock is None:
			raise ValueError("clock is required when site_windows is given.")
		self._provider = provider
		self._windows = site_windows
		self._clock = clock
		self.rollout_id = _identifier(rollout_id, "rollout_id")
		self.target_version = _identifier(target_version, "target_version")
		self.group_size = _size(group_size)
		self.groups = _plan_groups(self.rollout_id, _site_names(sites), self.group_size)
		self.groups[0].status = GROUP_OPEN

	def preview_next_group(self) -> dict:
		"""Show which sites the next run takes, with each site's local and UTC window."""
		group = self._open_group()
		return self._preview(group, self._now())

	def run_next_group(self) -> dict:
		group = self._open_group()
		window_extra = {}
		if self._windows is not None:
			preview = self._preview(group, self._now())
			window_extra = {
				"checked_at_utc": preview["checked_at_utc"],
				"deferred": _entries(preview, SITE_DEFERRED),
				"excluded": _entries(preview, SITE_EXCLUDED),
			}
			if not preview["sites"]:
				return self._result(
					group,
					upgraded=[],
					following=self._following(group),
					reason=REASON_NO_SITE_IN_WINDOW,
					**window_extra,
				)
			self._regroup(group, preview)
		outcome = self._run(group)
		outcome.update(window_extra)
		return outcome

	def _run(self, group: UpgradeGroup) -> dict:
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

	def _now(self) -> datetime | None:
		if self._clock is None:
			return None
		moment = self._clock()
		if moment.tzinfo is None or moment.utcoffset() is None:
			raise ValueError("clock must return an aware datetime.")
		return moment.astimezone(UTC)

	def _pending_sites(self, group: UpgradeGroup) -> list[str]:
		return [site for later in self.groups[self.groups.index(group) :] for site in later.sites]

	def _preview(self, group: UpgradeGroup, now: datetime | None) -> dict:
		candidates = []
		selected = []
		for site in self._pending_sites(group):
			entry = self._candidate(site, now)
			if entry["status"] == SITE_SELECTED:
				if len(selected) < self.group_size:
					selected.append(site)
				else:
					entry["status"] = SITE_DEFERRED
					entry["reason"] = REASON_GROUP_FULL
			candidates.append(entry)
		return {
			"rollout": self.rollout_id,
			"group": group.id,
			"checked_at_utc": now.isoformat() if now else None,
			"sites": selected,
			"candidates": candidates,
		}

	def _candidate(self, site: str, now: datetime | None) -> dict:
		entry = {
			"site": site,
			"status": SITE_SELECTED,
			"reason": None,
			"timezone": None,
			"local_time": None,
			"local_window": None,
			"utc_window": None,
		}
		if self._windows is None:
			return entry
		window = self._windows.window(site)
		if window is None:
			entry.update(status=SITE_EXCLUDED, reason=REASON_NO_WINDOW)
			return entry
		local_now = now.astimezone(window.zone)
		start, end = _utc_bounds(window, local_now)
		entry.update(
			timezone=window.zone.key,
			local_time=local_now.strftime("%H:%M"),
			local_window=f"{window.start:%H:%M}-{window.end:%H:%M}",
			utc_window=f"{start:%H:%M}-{end:%H:%M}",
		)
		if not window.contains(now):
			entry.update(status=SITE_DEFERRED, reason=REASON_OUTSIDE_WINDOW)
		return entry

	def _regroup(self, group: UpgradeGroup, preview: dict) -> None:
		"""Put the chosen sites in the open group and plan the deferred sites into later groups."""
		index = self.groups.index(group)
		group.sites = tuple(preview["sites"])
		rest = [entry["site"] for entry in preview["candidates"] if entry["status"] == SITE_DEFERRED]
		later = _plan_groups(self.rollout_id, rest, self.group_size, first_number=index + 2)
		self.groups[index + 1 :] = later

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


def _plan_groups(rollout_id: str, sites: list[str], size: int, first_number: int = 1) -> list[UpgradeGroup]:
	return [
		UpgradeGroup(id=f"{rollout_id}-{number}", sites=tuple(sites[start : start + size]))
		for number, start in enumerate(range(0, len(sites), size), start=first_number)
	]


def _entries(preview: dict, status: str) -> list[dict]:
	return [
		{"site": entry["site"], "reason": entry["reason"]}
		for entry in preview["candidates"]
		if entry["status"] == status
	]


def _utc_bounds(window, local_now: datetime) -> tuple[datetime, datetime]:
	"""UTC start and end of the window that belongs to the local day of `local_now`."""
	day = local_now.date()
	if window.start > window.end and local_now.time().replace(tzinfo=None) < window.end:
		# Before the end of a window that started yesterday evening.
		day -= timedelta(days=1)
	start = datetime.combine(day, window.start, tzinfo=window.zone)
	end_day = day + timedelta(days=1) if window.start > window.end else day
	end = datetime.combine(end_day, window.end, tzinfo=window.zone)
	return start.astimezone(UTC), end.astimezone(UTC)


def _identifier(raw: object, field: str) -> str:
	if not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > MAX_ID_LENGTH:
		raise ValueError(f"{field} must be text of 1 to {MAX_ID_LENGTH} characters.")
	return raw.strip()


def _site_names(sites: object) -> list[str]:
	if not isinstance(sites, list | tuple) or not sites:
		raise ValueError("sites must be a non-empty list.")
	names = [_identifier(site, "site") for site in sites]
	if len(set(names)) != len(names):
		raise ValueError("sites must not repeat.")
	return names


def _size(count: object) -> int:
	if isinstance(count, bool) or not isinstance(count, int) or count < 1:
		raise ValueError("group_size must be a positive whole number.")
	return count
