# SPDX-License-Identifier: MIT
"""CC-P273: upgrade groups follow each site's own maintenance window.

The tests call `platform_core.site_upgrade.StagedSiteUpgrade`, the product entry point, with the
window parser of `platform_core.maintenance_window`. Temporary providers stand in for the site host
and the per-site configuration, so no live site is created. Each test uses its own invented sites.
"""

import sys
import unittest
from datetime import UTC, datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from platform_core.site_upgrade import (
	GROUP_DONE,
	GROUP_OPEN,
	REASON_NO_SITE_IN_WINDOW,
	SITE_DEFERRED,
	SITE_EXCLUDED,
	SITE_SELECTED,
	StagedSiteUpgrade,
)

OLD = "16.1.0"
NEW = "16.2.0"
# 23:30 UTC is 02:30 in Istanbul (UTC+3) and 08:30 the next day in Tokyo (UTC+9).
GROUP_TIME = datetime(2026, 12, 26, 23, 30, tzinfo=UTC)


class TemporarySiteProvider:
	def __init__(self, sites):
		self.versions = dict.fromkeys(sites, OLD)
		self.upgraded = []

	def version(self, site):
		return self.versions[site]

	def is_compatible(self, site, version):
		return True

	def upgrade(self, site, version):
		self.upgraded.append(site)
		self.versions[site] = version

	def is_healthy(self, site):
		return True

	def restore(self, site, version):
		self.versions[site] = version


class TemporaryWindowSource:
	"""Per-site `maintenance_window` settings, as each site's configuration holds them."""

	def __init__(self, settings):
		self._settings = settings

	def window_settings(self, site):
		return self._settings.get(site), "UTC"


class WindowedGroupTest(unittest.TestCase):
	def setUp(self):
		# maintenance_window imports Frappe. A stand-in module keeps the test off a live bench.
		stand_in = ModuleType("frappe")
		stand_in.ValidationError = Exception
		stand_in.local = SimpleNamespace(site="")
		self.stack = patch.dict(sys.modules, {"frappe": stand_in})
		self.stack.start()
		self.addCleanup(self.stack.stop)
		sys.modules.pop("platform_core.maintenance_window", None)
		self.addCleanup(sys.modules.pop, "platform_core.maintenance_window", None)
		from platform_core.maintenance_window import MaintenanceWriteGuard

		self.guard_class = MaintenanceWriteGuard

	def rollout(self, rollout_id, sites, settings, now):
		provider = TemporarySiteProvider(sites)
		windows = self.guard_class(TemporaryWindowSource(settings), clock=lambda: now)
		rollout = StagedSiteUpgrade(
			provider, rollout_id, NEW, sites, group_size=2, site_windows=windows, clock=lambda: now
		)
		return rollout, provider

	def test_cc_p273_a_only_the_site_inside_its_window_joins_the_group(self):
		istanbul = "cc-p273-a-istanbul.test"
		tokyo = "cc-p273-a-tokyo.test"
		settings = {
			istanbul: {"start": "02:00", "end": "04:00", "timezone": "Europe/Istanbul"},
			tokyo: {"start": "02:00", "end": "04:00", "timezone": "Asia/Tokyo"},
		}
		rollout, provider = self.rollout("cc-p273-a", [istanbul, tokyo], settings, GROUP_TIME)

		preview = rollout.preview_next_group()
		self.assertEqual(preview["group"], "cc-p273-a-1")
		self.assertEqual(preview["sites"], [istanbul])
		self.assertEqual(preview["checked_at_utc"], "2026-12-26T23:30:00+00:00")
		by_site = {entry["site"]: entry for entry in preview["candidates"]}
		self.assertEqual(
			by_site[istanbul],
			{
				"site": istanbul,
				"status": SITE_SELECTED,
				"reason": None,
				"timezone": "Europe/Istanbul",
				"local_time": "02:30",
				"local_window": "02:00-04:00",
				"utc_window": "23:00-01:00",
			},
		)
		self.assertEqual(by_site[tokyo]["status"], SITE_DEFERRED)
		self.assertEqual(by_site[tokyo]["reason"], "outside_maintenance_window")
		self.assertEqual(by_site[tokyo]["local_time"], "08:30")
		self.assertEqual(by_site[tokyo]["local_window"], "02:00-04:00")
		self.assertEqual(by_site[tokyo]["utc_window"], "17:00-19:00")

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["status"], GROUP_DONE)
		self.assertEqual(outcome["upgraded"], [istanbul])
		self.assertEqual(provider.upgraded, [istanbul])
		self.assertEqual(provider.versions[tokyo], OLD)
		# Tokyo waits for the next group.
		self.assertEqual(outcome["next_group"], "cc-p273-a-2")
		self.assertEqual(outcome["next_group_status"], GROUP_OPEN)
		self.assertEqual(rollout.groups[1].sites, (tokyo,))

	def test_cc_p273_b_site_without_a_window_stays_out_and_preview_says_why(self):
		windowed = "cc-p273-b-windowed.test"
		bare = "cc-p273-b-no-window.test"
		settings = {windowed: {"start": "02:00", "end": "04:00", "timezone": "Europe/Istanbul"}}
		rollout, provider = self.rollout("cc-p273-b", [bare, windowed], settings, GROUP_TIME)

		preview = rollout.preview_next_group()
		by_site = {entry["site"]: entry for entry in preview["candidates"]}
		self.assertEqual(preview["sites"], [windowed])
		self.assertEqual(by_site[bare]["status"], SITE_EXCLUDED)
		self.assertEqual(by_site[bare]["reason"], "no_maintenance_window")
		self.assertIsNone(by_site[bare]["local_window"])
		self.assertIsNone(by_site[bare]["utc_window"])

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["upgraded"], [windowed])
		self.assertEqual(provider.versions[bare], OLD)
		self.assertIsNone(outcome["next_group"])
		self.assertNotIn(bare, [site for group in rollout.groups for site in group.sites])
		self.assertEqual(outcome["excluded"], [{"site": bare, "reason": "no_maintenance_window"}])

	def test_no_site_in_window_changes_nothing_and_keeps_the_group_open(self):
		tokyo = "cc-p273-c-tokyo.test"
		settings = {tokyo: {"start": "02:00", "end": "04:00", "timezone": "Asia/Tokyo"}}
		rollout, provider = self.rollout("cc-p273-c", [tokyo], settings, GROUP_TIME)

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["status"], GROUP_OPEN)
		self.assertEqual(outcome["reason"], REASON_NO_SITE_IN_WINDOW)
		self.assertEqual(outcome["upgraded"], [])
		self.assertEqual(provider.upgraded, [])
		self.assertEqual(rollout.groups[0].status, GROUP_OPEN)

	def test_malformed_window_counts_as_no_window(self):
		broken = "cc-p273-d-broken.test"
		settings = {broken: {"start": "25:00", "end": "04:00"}}
		rollout, _provider = self.rollout("cc-p273-d", [broken], settings, GROUP_TIME)

		entry = rollout.preview_next_group()["candidates"][0]
		self.assertEqual(entry["status"], SITE_EXCLUDED)
		self.assertEqual(entry["reason"], "no_maintenance_window")

	def test_window_check_needs_a_clock(self):
		provider = TemporarySiteProvider(["cc-p273-e.test"])
		windows = self.guard_class(TemporaryWindowSource({}), clock=lambda: GROUP_TIME)
		with self.assertRaises(ValueError):
			StagedSiteUpgrade(provider, "cc-p273-e", NEW, ["cc-p273-e.test"], site_windows=windows)


if __name__ == "__main__":
	unittest.main()
