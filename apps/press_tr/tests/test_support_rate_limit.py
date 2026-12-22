# SPDX-License-Identifier: AGPL-3.0
"""The check_tenant_session limit is counted per tenant site, not per tenant server (AJA-3138, G-18).

Many tenant sites share one server and so one source address. Frappe's rate_limit counts by the
request IP alone unless a key is given (frappe/rate_limiter.py, v16.56.0, lines 149-173). Then all
support sessions on one server share 1200 requests a minute, and a busy site ends the valid
sessions of its neighbours. With key="site" the counter is "<ip>:<site>".
"""

import unittest
from unittest.mock import patch

import frappe
import frappe.rate_limiter

from press_tr.api import support

LIMIT = 1200
SERVER_IP = "198.18.0.20"


class MemoryCache:
	"""The three Redis calls the Frappe rate limiter makes."""

	def __init__(self):
		self.values = {}

	def make_key(self, key):
		return f"press.localhost|{key}".encode()

	def get(self, key):
		return self.values.get(key)

	def setex(self, key, seconds, count):
		self.values[key] = count

	def incrby(self, key, amount):
		self.values[key] = self.values.get(key, 0) + amount
		return self.values[key]


class Limited(Exception):
	pass


class CheckTenantSessionLimitTest(unittest.TestCase):
	def setUp(self):
		patcher = patch.object(frappe.rate_limiter, "frappe")
		self.framework = patcher.start()
		self.addCleanup(patcher.stop)
		translate = patch.object(frappe.rate_limiter, "_", side_effect=str)
		translate.start()
		self.addCleanup(translate.stop)
		self.framework.request.method = "POST"
		self.framework.local.request_ip = SERVER_IP
		self.framework.cache = MemoryCache()
		self.framework.RateLimitExceededError = frappe.RateLimitExceededError

		def throw(message, exc=None):
			raise Limited(exc)

		self.framework.throw.side_effect = throw
		service = patch.object(support.service, "check_tenant_session", return_value={"ok": True})
		self.checked = service.start()
		self.addCleanup(service.stop)

	def call(self, site):
		self.framework.form_dict = frappe._dict(
			cmd="press_tr.api.support.check_tenant_session", session_key="k" * 43, site=site
		)
		return support.check_tenant_session(session_key="k" * 43, site=site)

	def test_a_busy_site_does_not_end_the_sessions_of_another_site_on_the_same_server(self):
		for _attempt in range(LIMIT):
			self.call("busy.example.test")
		self.assertEqual(self.call("quiet.example.test"), {"ok": True})

	def test_one_site_is_still_limited_to_1200_checks_a_minute(self):
		for _attempt in range(LIMIT):
			self.call("busy.example.test")
		with self.assertRaises(Limited):
			self.call("busy.example.test")
		self.assertEqual(self.checked.call_count, LIMIT)

	def test_the_counter_names_the_endpoint_the_ip_and_the_site(self):
		self.call("tenant.example.test")
		(key,) = self.framework.cache.values
		self.assertTrue(
			key.decode().startswith("press.localhost|rl:press_tr.api.support.check_tenant_session:")
		)
		self.assertIn(f":{SERVER_IP}:tenant.example.test:60", key.decode())


if __name__ == "__main__":
	unittest.main()
