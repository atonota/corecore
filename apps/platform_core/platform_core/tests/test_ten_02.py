# SPDX-License-Identifier: MIT
"""TEN-02: two companies hold a record under the same key. Its values never cross to the other site.

Each company is its own Frappe site with its own database (CC-197). Both databases here hold
`TEN02 Contract` `TEN02-0001` with different values, and both sites know the same user names.
A request runs the product hooks in Frappe 16 order:

1. `platform_core.net.site_routing.pin_request_site`, the `before_request` hook of hooks.py.
2. `platform_core.site_guard.verify_current_request`, which `session_policy.before_request` calls.
3. The document read of the opened site. Frappe's role check is a stand-in: only readers read.

- TEN-02-A: a session of company B, a spoofed site header, a site query selector and an
  Administrator session bound to B never get A's values. B's own read returns only B's values.
- TEN-02-B: a reader of company A reads A's values on both document routes. A user of A without
  the reader role is refused.

Every test builds its own temporary sites folder with invented `ten-02` samples. `frappe` is a
small stand-in, so the tests run with plain `unittest`. No live site or production data is used.
"""

import importlib.util
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.exceptions import NotFound
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from platform_core.tests.test_cc_68 import PIN_HOOK, TemporarySites, before_request_hooks

SITE_A = "ten-02-company-a"
SITE_B = "ten-02-company-b"
HOST_A = "a.ten-02.example.test"
HOST_B = "b.ten-02.example.test"
DOCTYPE = "TEN02 Contract"
SHARED_KEY = "TEN02-0001"
SHARED_SID = "ten-02-sid"
READER = "reader@ten-02.example.test"
NO_ROLE = "no-role@ten-02.example.test"
ADMIN = "Administrator"
VALUES = {
	SITE_A: {"name": SHARED_KEY, "title": "Company A contract", "amount": 1100},
	SITE_B: {"name": SHARED_KEY, "title": "Company B contract", "amount": 2200},
}
DOCUMENT_ROUTES = ("/api/v2/document", "/api/resource")


class _Session(dict):
	"""Attribute and key access, like `frappe._dict` for `frappe.local.session`."""

	__getattr__ = dict.get

	def __setattr__(self, key, attribute):
		self[key] = attribute


class SameKeyRecordIsolationTest(unittest.TestCase):
	def setUp(self):
		self.sites = TemporarySites()
		self.addCleanup(self.sites.close)
		self.sites.add(SITE_A, domains=[HOST_A])
		self.sites.add(SITE_B, domains=[HOST_B])
		# One database per site. The same key and the same user names exist on both sites.
		self.databases = {site: {(DOCTYPE, SHARED_KEY): dict(row)} for site, row in VALUES.items()}
		self.readers = {SITE_A: {READER, ADMIN}, SITE_B: {READER, ADMIN}}
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(sites_path=str(self.sites.path)),
			form_dict={},
			cache=None,
			_=lambda text, **kwargs: text,
			_dict=_Session,
			PermissionError=PermissionError,
		)
		self.frappe.throw = self._throw
		self.frappe.set_user = lambda user: setattr(self.frappe.local.session, "user", user)
		modules = patch.dict(sys.modules, {"frappe": self.frappe})
		modules.start()
		self.addCleanup(modules.stop)
		self.pin = self._load_pin_hook()
		from platform_core import site_guard

		self.verify = site_guard.verify_current_request

	@staticmethod
	def _throw(message, error):
		raise error(message)

	def _load_pin_hook(self):
		hooks = before_request_hooks()
		self.assertEqual(hooks.count(PIN_HOOK), 1)
		module_name, _separator, function_name = PIN_HOOK.rpartition(".")
		spec = importlib.util.find_spec(module_name)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return getattr(module, function_name)

	def read(self, site, host, *, user, bound_site, route=DOCUMENT_ROUTES[0], headers=None, query=""):
		"""Frappe opened `site` for the request. Run the hooks, then read the shared key there."""
		local = self.frappe.local
		for name in ("request_site", "session"):
			if hasattr(local, name):
				delattr(local, name)
		local.site = site
		local.initialised = True
		local.request = Request(
			EnvironBuilder(
				path=f"{route}/{DOCTYPE}/{SHARED_KEY}",
				query_string=query,
				headers={"Host": host, "Cookie": f"sid={SHARED_SID}", **(headers or {})},
				environ_base={"REMOTE_ADDR": "203.0.113.2"},
			).get_environ()
		)
		local.session = _Session(sid=SHARED_SID, user=user, data=_Session(site=bound_site))
		self.pin()
		self.verify(after_auth=False)
		session_user = local.session.user
		if session_user not in self.readers[local.site]:
			raise PermissionError(f"{session_user} may not read {DOCTYPE}")
		return dict(self.databases[local.site][(DOCTYPE, SHARED_KEY)])

	def assert_refused(self, site, host, **request):
		with self.assertRaises((PermissionError, NotFound)) as refusal:
			self.read(site, host, **request)
		# Routing refuses with NotFound before the guard. A guard refusal drops a foreign session.
		if isinstance(refusal.exception, PermissionError) and request["bound_site"] != site:
			self.assertEqual(self.frappe.local.session.user, "Guest")

	def test_ten_02_a_same_key_values_never_reach_other_site(self):
		for route in DOCUMENT_ROUTES:
			with self.subTest(route=route, case="B reader session on A's host"):
				self.assert_refused(SITE_A, HOST_A, user=READER, bound_site=SITE_B, route=route)
			with self.subTest(route=route, case="Administrator bound to B on A's host"):
				self.assert_refused(SITE_A, HOST_A, user=ADMIN, bound_site=SITE_B, route=route)
			with self.subTest(route=route, case="site header names A on B's host"):
				self.assert_refused(
					SITE_A,
					HOST_B,
					user=READER,
					bound_site=SITE_B,
					route=route,
					headers={"X-Frappe-Site-Name": SITE_A},
				)
			with self.subTest(route=route, case="site query selector names A"):
				self.assert_refused(
					SITE_B, HOST_B, user=READER, bound_site=SITE_B, route=route, query=f"site={SITE_A}"
				)
			with self.subTest(route=route, case="B reads its own record under the same key"):
				own = self.read(SITE_B, HOST_B, user=READER, bound_site=SITE_B, route=route)
				self.assertEqual(own, VALUES[SITE_B])
				self.assertNotIn(VALUES[SITE_A]["title"], own.values())
		# The refused requests changed nothing in either database.
		self.assertEqual(self.databases[SITE_A][(DOCTYPE, SHARED_KEY)], VALUES[SITE_A])
		self.assertEqual(self.databases[SITE_B][(DOCTYPE, SHARED_KEY)], VALUES[SITE_B])

	def test_ten_02_b_same_company_reader_reads_own_values(self):
		for route in DOCUMENT_ROUTES:
			with self.subTest(route=route, user=READER):
				own = self.read(SITE_A, HOST_A, user=READER, bound_site=SITE_A, route=route)
				self.assertEqual(own, VALUES[SITE_A])
				self.assertEqual(self.frappe.local.request_site, SITE_A)
				self.assertEqual(self.frappe.local.session.user, READER)
			with self.subTest(route=route, user=NO_ROLE):
				with self.assertRaises(PermissionError):
					self.read(SITE_A, HOST_A, user=NO_ROLE, bound_site=SITE_A, route=route)
				# The guard kept the user's own-site session. Only the role check refused the read.
				self.assertEqual(self.frappe.local.session.user, NO_ROLE)


if __name__ == "__main__":
	unittest.main()
