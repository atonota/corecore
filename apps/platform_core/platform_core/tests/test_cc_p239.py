# SPDX-License-Identifier: MIT
"""Exercise the request hook against disposable bench sites, including external edits."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.test_cc_74 import DomainSiteCase, update_site_config


class DomainRoutingCacheTest(DomainSiteCase):
	site = "cc-p239"
	host = "shop.cc-p239.example.test"

	def setUp(self):
		super().setUp()
		self.sites.add(self.site, domains=[{"domain": self.host}])

	def request(self, site="cc-p239"):
		local = self.frappe.local
		local.site = site
		local.request_site = None
		local.request = SimpleNamespace(host=self.host, headers={}, remote_addr="192.0.2.1")
		self.router.pin_request_site()
		self.assertEqual(local.request_site, site)

	def test_second_request_skips_site_scan(self):
		self.request()
		with (
			patch.object(Path, "iterdir", side_effect=AssertionError("second scan")),
			patch.object(self.router, "read_site_config", side_effect=AssertionError("second read")),
		):
			self.request()
			with self.assertRaises(self.router.NotFound):
				self.request("site-b")

	def test_removed_alias_stops_routing_immediately(self):
		self.request()
		update_site_config("domains", [], site_config_path=self.sites.path / self.site / "site_config.json")
		with self.assertRaises(self.router.NotFound):
			self.request()

	def test_duplicate_after_cache_hit_blocks_both_sites(self):
		self.request()
		self.service.SiteConfigBinder(self.sites.path, "site-b").bind(self.host)
		for site in (self.site, "site-b"):
			with self.assertRaises(self.router.NotFound):
				self.request(site)

	def test_new_site_with_conflicting_alias_blocks_cached_site(self):
		self.request()
		self.sites.add("new-site", host_name=f"https://{self.host}")
		with self.assertRaises(self.router.NotFound):
			self.request()

	def test_unavailable_notifications_use_safe_scan(self):
		with patch.object(self.router._aliases, "_observe", side_effect=OSError):
			self.request()
			self.sites.add("conflicting", domains=[self.host])
			with self.assertRaises(self.router.NotFound):
				self.request()

	def test_replaced_config_with_invalid_json_blocks_cached_alias(self):
		self.request()
		replacement = self.sites.path / "site-b" / "replacement"
		replacement.write_text("{", encoding="utf-8")
		replacement.replace(replacement.parent / "site_config.json")
		with self.assertRaises(self.router.NotFound):
			self.request()
