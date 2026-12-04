"""Two tenant sites on one bench and one Redis never see each other's brand (AJA-6421).

A tenant is a site. This check needs two test sites, so the normal test run skips it.
Run it in a separate process from the bench `sites` folder:

    PLT_SHELL_TEST_SITE=test-platform-core.localhost \
    PLT_BRANDING_FOREIGN_TEST_SITE=test-branding-foreign.localhost \
    /home/frappe/frappe-bench/env/bin/python -B -m unittest -v platform_core.shell.test_branding_tenant_isolation
"""

import os
import unittest

import frappe

DOCTYPE = "PLT Tenant Branding"
USER = "Administrator"
FOREIGN_SITE = "test-branding-foreign.localhost"
FIRST = {"logo_url": "/files/first-tenant-logo.png", "primary_color": "#112233"}
SECOND = {"logo_url": "/files/second-tenant-logo.png", "primary_color": "#445566"}
DEFAULT = {"logo_url": None, "primary_color": None}
PRIOR = {"logo_url": "/files/prior-tenant-logo.png", "primary_color": "#778899"}


class TestBrandingTenantIsolation(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.first_site = os.environ.get("PLT_SHELL_TEST_SITE")
		cls.second_site = os.environ.get("PLT_BRANDING_FOREIGN_TEST_SITE")
		if not cls.first_site or not cls.second_site:
			raise unittest.SkipTest("Set both test sites to run the two-tenant brand check.")
		if cls.second_site != FOREIGN_SITE or cls.first_site == cls.second_site:
			raise RuntimeError("Use the isolated test-branding-foreign.localhost site as the second tenant.")
		if getattr(frappe.local, "site", None):
			raise RuntimeError("Start this check in a separate process with no active Frappe site.")

	def open_site(self, site: str) -> None:
		frappe.destroy()
		frappe.init(site=site, sites_path=os.getcwd())
		frappe.connect()
		if frappe.local.site != site or not frappe.conf.allow_tests:
			raise RuntimeError("Tests are disabled on this site.")
		frappe.set_user(USER)

	def write_brand(self, site: str, brand: dict) -> None:
		self.open_site(site)
		doc = frappe.get_doc(DOCTYPE)
		doc.update({"logo": brand["logo_url"], "primary_color": brand["primary_color"]})
		doc.save()
		frappe.db.commit()

	def read_brand(self, site: str) -> dict:
		from platform_core.shell.bootstrap import get_bootstrap

		self.open_site(site)
		return get_bootstrap(USER)["branding"]

	def stored_brand(self, site: str) -> dict:
		"""The record as the database holds it, before any safety check."""
		self.open_site(site)
		stored = frappe.db.get_singles_dict(DOCTYPE)
		return {"logo": stored.get("logo"), "primary_color": stored.get("primary_color")}

	def restore_brand(self, site: str, stored: dict) -> None:
		"""Put back exactly what the site held, even a value that a save would refuse."""
		from platform_core.shell.cache import bump_permission_version

		self.open_site(site)
		frappe.db.set_single_value(DOCTYPE, stored)
		frappe.db.commit()
		bump_permission_version()

	def setUp(self):
		self.addCleanup(frappe.destroy)
		# The check leaves each site with the brand it found.
		for site in (self.first_site, self.second_site):
			self.addCleanup(self.restore_brand, site, self.stored_brand(site))

	def test_each_tenant_reads_only_its_own_brand(self):
		self.write_brand(self.second_site, DEFAULT)
		self.write_brand(self.first_site, FIRST)
		# The first tenant's response is now cached in the shared Redis for the same user name.
		self.assertEqual(self.read_brand(self.first_site), FIRST)

		# The second tenant has no brand. It gets the default, never the first tenant's values.
		self.assertEqual(self.read_brand(self.second_site), DEFAULT)

		self.write_brand(self.second_site, SECOND)
		self.assertEqual(self.read_brand(self.second_site), SECOND)
		# The second tenant's write and cache do not change what the first tenant reads.
		self.assertEqual(self.read_brand(self.first_site), FIRST)

	def test_the_check_restores_the_brand_it_found(self):
		for site in (self.first_site, self.second_site):
			self.write_brand(site, PRIOR)
		outcome = unittest.TestResult()
		type(self)("test_each_tenant_reads_only_its_own_brand").run(outcome)
		self.assertTrue(outcome.wasSuccessful(), outcome.errors + outcome.failures)
		self.assertEqual(outcome.testsRun, 1)
		for site in (self.first_site, self.second_site):
			self.assertEqual(self.read_brand(site), PRIOR, site)

	def test_the_two_sites_use_separate_databases_and_cache_keys(self):
		self.open_site(self.first_site)
		first = (frappe.conf.db_name, frappe.cache.make_key("platform_core:shell:bootstrap:", user=USER))
		self.open_site(self.second_site)
		second = (frappe.conf.db_name, frappe.cache.make_key("platform_core:shell:bootstrap:", user=USER))
		self.assertNotEqual(first[0], second[0])
		self.assertNotEqual(first[1], second[1])
