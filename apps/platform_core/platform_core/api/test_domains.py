# SPDX-License-Identifier: MIT
"""Authorization tests of the custom domain endpoints (CC-74, G-3).

The tests use the temporary site provider of `platform_core.tests.test_cc_74`: two throwaway site
folders, a stand-in DNS-over-HTTPS service and a test clock. No live site is created.
A guest is refused before any DNS read. A company administrator never reaches another company's
domain or verification value.
"""

from platform_core.tests import test_cc_74 as cc74

GUEST = "Guest"


class DomainEndpointAccessTest(cc74.DomainSiteCase):
	def as_guest(self):
		self.frappe.session.user = GUEST
		self.frappe.roles[GUEST] = ["Guest"]

	def assert_nothing_changed(self):
		self.assertEqual(self.dns.queries, [])
		self.assertNotIn("domains", self.sites.config("site-a"))
		self.assertEqual(self.sites.config("site-b")["domains"], ["b.example.test"])

	def test_request_domain_verification_guest_denied(self):
		self.as_guest()
		with self.assertRaises(cc74._PermissionError):
			self.endpoints.request_domain_verification(domain=cc74.DOMAIN)
		self.assertIsNone(self.frappe.cache.get_value(self.service.CACHE_KEY + cc74.DOMAIN))
		self.assert_nothing_changed()

	def test_request_domain_verification_foreign_data_denied(self):
		"""Site A's administrator gets no value for a domain that site B registered."""
		with self.assertRaises(self.service.DomainTaken):
			self.endpoints.request_domain_verification(domain="b.example.test")
		self.assertIsNone(self.frappe.cache.get_value(self.service.CACHE_KEY + "b.example.test"))
		self.assert_nothing_changed()
		self.assertTrue(self.opens("b.example.test", "site-b"))

	def test_confirm_domain_verification_guest_denied(self):
		challenge = self.endpoints.request_domain_verification(domain=cc74.DOMAIN)
		self.dns.txt[cc74.RECORD] = [challenge["record_value"]]
		self.as_guest()
		with self.assertRaises(cc74._PermissionError):
			self.endpoints.confirm_domain_verification(domain=cc74.DOMAIN)
		self.assert_nothing_changed()
		self.assertFalse(self.opens(cc74.DOMAIN, "site-a"))

	def test_confirm_domain_verification_foreign_data_denied(self):
		"""Site A cannot take site B's domain, even with a TXT record that names site A's value."""
		self.dns.txt["_corecore-challenge.b.example.test"] = ["corecore-domain-verification=forged"]
		with self.assertRaises(self.service.DomainTaken):
			self.endpoints.confirm_domain_verification(domain="b.example.test")
		self.assert_nothing_changed()
		self.assertTrue(self.opens("b.example.test", "site-b"))
		self.assertFalse(self.opens("b.example.test", "site-a"))
