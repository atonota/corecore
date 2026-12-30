# SPDX-License-Identifier: MIT
"""CC-76: a site upgrade runs in small groups, one group at a time.

The tests call `platform_core.site_upgrade.StagedSiteUpgrade`, the product entry point.
A temporary site provider stands in for the real site host, so no live site is created.
Each test builds its own provider and its own invented sites. The two examples share no data.
"""

import unittest

from platform_core.site_upgrade import (
	GROUP_DONE,
	GROUP_FAILED,
	GROUP_HELD,
	GROUP_OPEN,
	GROUP_WAITING,
	StagedSiteUpgrade,
	UpgradeHeldError,
)

OLD = "16.1.0"
NEW = "16.2.0"


class TemporarySiteProvider:
	"""In-memory sites. Each site has a version, a health flag and a list of versions it accepts."""

	def __init__(self, sites, *, incompatible=(), unhealthy_after_upgrade=()):
		self.versions = dict.fromkeys(sites, OLD)
		self.incompatible = set(incompatible)
		self.unhealthy_after_upgrade = set(unhealthy_after_upgrade)
		self.calls = []

	def version(self, site):
		return self.versions[site]

	def is_compatible(self, site, version):
		self.calls.append(("is_compatible", site, version))
		return site not in self.incompatible

	def upgrade(self, site, version):
		self.calls.append(("upgrade", site, version))
		if site in self.incompatible:
			raise RuntimeError("incompatible")
		self.versions[site] = version

	def is_healthy(self, site):
		return site not in self.unhealthy_after_upgrade or self.versions[site] == OLD

	def restore(self, site, version):
		self.calls.append(("restore", site, version))
		self.versions[site] = version


class StagedSiteUpgradeTest(unittest.TestCase):
	def test_cc_76_a_two_healthy_sites_open_the_second_group(self):
		sites = ["cc76-a-site-1.test", "cc76-a-site-2.test", "cc76-a-site-3.test"]
		provider = TemporarySiteProvider(sites)
		rollout = StagedSiteUpgrade(provider, "cc76-a", NEW, sites, group_size=2)

		self.assertEqual([group.id for group in rollout.groups], ["cc76-a-1", "cc76-a-2"])
		self.assertEqual(rollout.groups[0].sites, ("cc76-a-site-1.test", "cc76-a-site-2.test"))
		self.assertEqual([group.status for group in rollout.groups], [GROUP_OPEN, GROUP_WAITING])

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["group"], "cc76-a-1")
		self.assertEqual(outcome["status"], GROUP_DONE)
		self.assertEqual(outcome["upgraded"], ["cc76-a-site-1.test", "cc76-a-site-2.test"])
		self.assertEqual(outcome["next_group"], "cc76-a-2")
		self.assertEqual(outcome["next_group_status"], GROUP_OPEN)
		self.assertEqual(provider.versions["cc76-a-site-1.test"], NEW)
		self.assertEqual(provider.versions["cc76-a-site-2.test"], NEW)
		# The second group waits for its own run.
		self.assertEqual(provider.versions["cc76-a-site-3.test"], OLD)

		second = rollout.run_next_group()
		self.assertEqual(second["status"], GROUP_DONE)
		self.assertIsNone(second["next_group"])
		self.assertEqual(provider.versions["cc76-a-site-3.test"], NEW)

	def test_cc_76_b_incompatible_version_in_first_group_changes_no_other_site(self):
		sites = ["cc76-b-site-1.test", "cc76-b-site-2.test", "cc76-b-site-3.test"]
		provider = TemporarySiteProvider(sites, incompatible=["cc76-b-site-2.test"])
		rollout = StagedSiteUpgrade(provider, "cc76-b", NEW, sites, group_size=2)

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["group"], "cc76-b-1")
		self.assertEqual(outcome["status"], GROUP_FAILED)
		self.assertEqual(outcome["reason"], "incompatible_version")
		self.assertEqual(outcome["failed_sites"], ["cc76-b-site-2.test"])
		self.assertEqual(outcome["upgraded"], [])
		self.assertEqual(outcome["next_group"], "cc76-b-2")
		self.assertEqual(outcome["next_group_status"], GROUP_HELD)
		self.assertEqual(provider.versions, dict.fromkeys(sites, OLD))
		self.assertNotIn("upgrade", [call[0] for call in provider.calls])

		with self.assertRaises(UpgradeHeldError):
			rollout.run_next_group()
		self.assertEqual(provider.versions, dict.fromkeys(sites, OLD))

	def test_unhealthy_site_restores_its_group_and_holds_the_next_group(self):
		sites = ["cc76-c-site-1.test", "cc76-c-site-2.test", "cc76-c-site-3.test"]
		provider = TemporarySiteProvider(sites, unhealthy_after_upgrade=["cc76-c-site-2.test"])
		rollout = StagedSiteUpgrade(provider, "cc76-c", NEW, sites, group_size=2)

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["status"], GROUP_FAILED)
		self.assertEqual(outcome["reason"], "unhealthy_after_upgrade")
		self.assertEqual(outcome["failed_sites"], ["cc76-c-site-2.test"])
		self.assertEqual(outcome["restored"], ["cc76-c-site-1.test", "cc76-c-site-2.test"])
		self.assertEqual(outcome["next_group_status"], GROUP_HELD)
		self.assertEqual(provider.versions, dict.fromkeys(sites, OLD))

	def test_interrupted_upgrade_restores_data_and_version_before_next_group(self):
		class InterruptedProvider(TemporarySiteProvider):
			def upgrade(self, site, version):
				self.backup = self.records.copy()
				super().upgrade(site, version)
				self.records.clear()
				raise RuntimeError("interrupted migration")

			def restore(self, site, version):
				super().restore(site, version)
				self.records = self.backup

		sites = ["upgrade.test", "waiting.test"]
		provider = InterruptedProvider(sites)
		provider.versions = dict.fromkeys(sites, "16.56.0")
		provider.records = ["before-upgrade"]
		rollout = StagedSiteUpgrade(provider, "cc-p371", "16.68.0", sites, group_size=1)

		outcome = rollout.run_next_group()

		self.assertEqual(outcome["restored"], ["upgrade.test"])
		self.assertEqual(outcome["next_group_status"], GROUP_HELD)
		self.assertEqual(provider.versions, dict.fromkeys(sites, "16.56.0"))
		self.assertEqual(provider.records, ["before-upgrade"])

	def test_group_size_and_ids_are_checked(self):
		provider = TemporarySiteProvider(["cc76-d-site-1.test"])
		for size in (0, -1, True, "2"):
			with self.subTest(size=size), self.assertRaises(ValueError):
				StagedSiteUpgrade(provider, "cc76-d", NEW, ["cc76-d-site-1.test"], group_size=size)
		with self.assertRaises(ValueError):
			StagedSiteUpgrade(provider, "cc76-d", NEW, ["cc76-d-site-1.test", "cc76-d-site-1.test"])
		with self.assertRaises(ValueError):
			StagedSiteUpgrade(provider, "", NEW, ["cc76-d-site-1.test"])
		with self.assertRaises(ValueError):
			StagedSiteUpgrade(provider, "cc76-d", NEW, [])


if __name__ == "__main__":
	unittest.main()
