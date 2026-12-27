# SPDX-License-Identifier: MIT
"""Guest and foreign data refusals of the Country / Region endpoints (CC-P282, G-143 endpoint tests).

The loader of `platform_core.tests.test_cc_p282` stands in only the Frappe boundary when no bench
is installed. Every call goes through the endpoint functions in `platform_core.api.region_catalogue`.
All data is synthetic.
"""

import inspect
import unittest

from platform_core.tests import test_cc_p282 as cc_p282

api = cc_p282.api
frappe = cc_p282.frappe

FOREIGN_USER = "reader-bb@example.com"


class TestRegionCatalogueEndpoints(unittest.TestCase):
	# Reuse the session and policy set up of the CC-P282 tests without running those tests again.
	setUp = cc_p282.CCP282Test.setUp
	use_policy = cc_p282.CCP282Test.use_policy
	as_reader = cc_p282.CCP282Test.as_reader

	def assert_guest_denied(self, endpoint):
		# Frappe lets a guest call only the functions in guest_methods. The endpoint is not one of them.
		self.assertIn(endpoint, frappe.whitelisted)
		self.assertNotIn(endpoint, frappe.guest_methods)

	def test_get_region_catalogue_guest_denied(self):
		self.assert_guest_denied(api.get_region_catalogue)

	def test_get_region_catalogue_foreign_data_denied(self):
		# The catalogue holds only public reference codes. The caller cannot name another user or
		# company, and no answer carries the caller's or another user's identity.
		self.assertEqual(list(inspect.signature(api.get_region_catalogue).parameters), ["code"])
		self.as_reader("AA")
		first = api.get_region_catalogue(code="TR")
		self.as_reader("BB")
		second = api.get_region_catalogue(code="TR")
		self.assertEqual(first, second)
		self.assertNotIn("example.com", repr(first))

	def test_get_boundary_view_guest_denied(self):
		self.assert_guest_denied(api.get_boundary_view)

	def test_get_boundary_view_foreign_data_denied(self):
		# A reader gets the view of their own country only. Naming another user or country is refused.
		self.use_policy()
		self.assertEqual(list(inspect.signature(api.get_boundary_view).parameters), [])
		self.as_reader("AA")
		for argument in ({"user": FOREIGN_USER}, {"reader_country": "BB"}):
			with self.subTest(argument=argument), self.assertRaises(TypeError):
				api.get_boundary_view(**argument)
		answer = api.get_boundary_view()
		self.assertEqual((answer["reader_country"], answer["view"]), ("AA", "view-of-aa"))

if __name__ == "__main__":
	unittest.main()
