# SPDX-License-Identifier: MIT
"""CC-196: a settings change clears the cache of its own company only.

Every company has its own Frappe site. The sites of one bench share one worker and one Redis.
Frappe's full cache clear empties the in-memory cache of every site (`frappe/cache_manager.py`,
`frappe.utils.caching._SITE_CACHE.clear()`). The site cache of the shell ties each value to the
cache version of its site. A change raises the version of the changed site only.

- CC-196-A: company A changes its brand setting. A sees the new setting.
- CC-196-B: company B did not change anything. The cache of B is not emptied.

Each case opens its own two sites with their own names and data, so the cases stay apart.
Redis and the database are local stand-ins. No test reaches a real service.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils.local import release_local

from platform_core.shell import cache
from platform_core.shell.branding import site_branding
from platform_core.shell.doctype.plt_tenant_branding.plt_tenant_branding import PLTTenantBranding

BRANDING = "PLT Tenant Branding"


class SharedRedis:
	"""One Redis for every site of the bench. Keys carry the database name, like Frappe's `make_key`."""

	def __init__(self):
		self.data = {}

	def make_key(self, key, user=None, shared=False):
		if shared:
			return key
		return f"{frappe.local.conf.db_name}|{key}".encode()

	def get_value(self, key, *args, **kwargs):
		return self.data.get(self.make_key(key))

	def set_value(self, key, stored, *args, **kwargs):
		self.data[self.make_key(key)] = stored


class AfterCommit:
	def __init__(self):
		self.callbacks = []

	def add(self, callback):
		self.callbacks.append(callback)

	def run(self):
		callbacks, self.callbacks = self.callbacks, []
		for callback in callbacks:
			callback()


class SiteDatabase:
	"""The database of one company. It counts how often the brand record is read."""

	def __init__(self, brand: dict):
		self.singles = {BRANDING: dict(brand)}
		self.reads = 0
		self.after_commit = AfterCommit()

	def get_singles_dict(self, doctype, *args, **kwargs):
		self.reads += 1
		return dict(self.singles.get(doctype, {}))

	def commit(self):
		self.after_commit.run()


class TwoCompanies(unittest.TestCase):
	"""A sandbox with company A and company B on one worker and one Redis."""

	def setUp(self):
		sandbox = uuid4().hex[:8]
		self.redis = SharedRedis()
		self.sites = {
			"A": (f"cc196-{sandbox}-a.localhost", SiteDatabase({"primary_color": "#112233"})),
			"B": (f"cc196-{sandbox}-b.localhost", SiteDatabase({"primary_color": "#445566"})),
		}
		redis_patch = patch.object(frappe, "cache", self.redis, create=True)
		redis_patch.start()
		self.addCleanup(redis_patch.stop)
		self.addCleanup(release_local, frappe.local)

	def open_site(self, company: str) -> SiteDatabase:
		"""Start a new request on the company's site, as a worker does."""
		site, database = self.sites[company]
		release_local(frappe.local)
		frappe.local.site = site
		frappe.local.conf = frappe._dict(db_name=f"_{site.split('.')[0].replace('-', '_')}")
		frappe.local.flags = frappe._dict()
		frappe.local.db = database
		return database

	def change_brand(self, company: str, color: str) -> None:
		"""The company administrator saves a new brand. The record controller runs, then the commit."""
		database = self.open_site(company)
		database.singles[BRANDING]["primary_color"] = color
		PLTTenantBranding.on_update(SimpleNamespace(doctype=BRANDING))
		database.commit()


class TestCC196CompanyCache(TwoCompanies):
	def test_cc_196_a_company_a_sees_its_new_setting(self):
		self.open_site("A")
		self.assertEqual(site_branding()["primary_color"], "#112233")
		self.open_site("B")
		self.assertEqual(site_branding()["primary_color"], "#445566")
		self.open_site("A")
		version_before = cache.permission_version()

		self.change_brand("A", "#0a7d5a")

		self.open_site("A")
		self.assertNotEqual(cache.permission_version(), version_before)
		self.assertEqual(site_branding()["primary_color"], "#0a7d5a")

	def test_cc_196_b_unchanged_company_b_keeps_its_cache(self):
		database_b = self.open_site("B")
		self.assertEqual(site_branding()["primary_color"], "#445566")
		version_b = cache.permission_version()
		self.open_site("A")
		site_branding()

		self.change_brand("A", "#0a7d5a")
		# Frappe's own full cache clear on A runs the clear_cache hook of this app.
		self.open_site("A")
		cache.clear_cache()

		self.open_site("B")
		self.assertEqual(cache.permission_version(), version_b)
		self.assertEqual(site_branding()["primary_color"], "#445566")
		# B is served from its cache. The record of B was read only once.
		self.assertEqual(database_b.reads, 1)

	def test_cached_value_is_never_shared_between_sites(self):
		self.open_site("A")
		site_branding()
		database_b = self.open_site("B")
		self.assertEqual(site_branding()["primary_color"], "#445566")
		self.assertEqual(database_b.reads, 1)

	def test_change_is_visible_in_its_own_request_before_the_commit(self):
		database = self.open_site("A")
		site_branding()
		database.singles[BRANDING]["primary_color"] = "#0a7d5a"
		PLTTenantBranding.on_update(SimpleNamespace(doctype=BRANDING))
		self.assertEqual(site_branding()["primary_color"], "#0a7d5a")

	def test_uncommitted_change_is_not_served_to_other_requests(self):
		database = self.open_site("A")
		site_branding()
		database.singles[BRANDING]["primary_color"] = "#0a7d5a"
		PLTTenantBranding.on_update(SimpleNamespace(doctype=BRANDING))
		site_branding()
		# The change was rolled back. Another request still gets the committed brand.
		database.singles[BRANDING]["primary_color"] = "#112233"
		database.after_commit.callbacks.clear()
		self.open_site("A")
		self.assertEqual(site_branding()["primary_color"], "#112233")

	def test_returned_value_does_not_change_the_cache(self):
		self.open_site("A")
		site_branding()["primary_color"] = "#000000"
		self.assertEqual(site_branding()["primary_color"], "#112233")


class TestSiteCacheAge(unittest.TestCase):
	def test_value_is_built_again_after_its_maximum_age(self):
		now = [100.0]
		builds = []
		site_cache = cache.SiteCache(
			version_of=lambda: "v1",
			site_of=lambda: "cc196-age.localhost",
			changed_in_request=lambda: False,
			clock=lambda: now[0],
			max_age=60,
		)
		build = lambda: builds.append(1) or len(builds)  # noqa: E731
		self.assertEqual(site_cache.get("brand", build), 1)
		now[0] += 59
		self.assertEqual(site_cache.get("brand", build), 1)
		now[0] += 1
		self.assertEqual(site_cache.get("brand", build), 2)

	def test_without_a_site_nothing_is_kept(self):
		builds = []
		site_cache = cache.SiteCache(
			version_of=lambda: "v1", site_of=lambda: None, changed_in_request=lambda: False
		)
		site_cache.get("brand", lambda: builds.append(1))
		site_cache.get("brand", lambda: builds.append(1))
		self.assertEqual(len(builds), 2)


if __name__ == "__main__":
	unittest.main()
