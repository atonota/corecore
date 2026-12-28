# SPDX-License-Identifier: MIT
"""TEN-11: a custom domain change keeps two companies isolated.

The product call sites are used: the `before_request` hook `pin_request_site` from hooks.py
and `site_guard.verify_current_request`, which `session_policy.before_request` calls.
Each test builds its own temporary bench sites folder. No live site is touched.
`frappe` is replaced by a small stand-in, so the tests run with plain `unittest`.
"""

import importlib.util
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from werkzeug.exceptions import NotFound
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from platform_core.tests.test_cc_68 import PIN_HOOK, TemporarySites, before_request_hooks

SITE_A = "ten-11-company-a"
SITE_B = "ten-11-company-b"
OLD_DOMAIN = "old.ten-11.example.test"
NEW_DOMAIN = "new.ten-11.example.test"


class _Session(dict):
	"""Attribute and key access, like `frappe._dict` for `frappe.local.session`."""

	__getattr__ = dict.get

	def __setattr__(self, key, attribute):
		self[key] = attribute


class CustomDomainChangeTest(unittest.TestCase):
	def setUp(self):
		self.sites = TemporarySites()
		self.addCleanup(self.sites.close)
		self.sites.add(SITE_A, domains=[OLD_DOMAIN])
		self.sites.add(SITE_B, domains=[])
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

	def set_domains(self, site: str, domains: list[str], *, atomic: bool = False) -> None:
		"""Write the `domains` setting as Frappe (in place) or the Press agent (rename) does."""
		path = self.sites.path / site / "site_config.json"
		settings = {"db_name": f"_{site}", "domains": domains}
		if not atomic:
			self.sites.write(path, settings)
			return
		staged = path.with_suffix(".json.tmp")
		self.sites.write(staged, settings)
		os.replace(staged, path)

	def request(self, host: str, site: str, *, session_site: str | None, user="user@example.test"):
		"""Frappe opened `site` for `host`. Run the product hooks in request order."""
		local = self.frappe.local
		for name in ("request_site", "session"):
			if hasattr(local, name):
				delattr(local, name)
		local.site = site
		local.initialised = True
		local.request = Request(
			EnvironBuilder(
				path="/api/v2/document/ToDo/TEN-11-0001",
				headers={"Host": host},
				environ_base={"REMOTE_ADDR": "203.0.113.11"},
			).get_environ()
		)
		session_payload = _Session({"site": session_site} if session_site else {})
		local.session = (
			_Session(sid="ten-11-sid", user=user, data=session_payload)
			if session_site
			else _Session(sid="Guest", user="Guest", data=session_payload)
		)
		self.pin()
		self.verify(after_auth=False)

	def refused_by_routing(self, host: str, site: str, session_site: str | None) -> None:
		with self.assertRaises(NotFound):
			self.request(host, site, session_site=session_site)
		self.assertFalse(hasattr(self.frappe.local, "request_site"))

	def refused_by_guard(self, host: str, site: str, session_site: str | None) -> None:
		with self.assertRaises(PermissionError):
			self.request(host, site, session_site=session_site)
		self.assertEqual(self.frappe.local.session.user, "Guest")

	def move_old_domain_to_company_b(self, *, atomic: bool) -> None:
		# The worker has already cached OLD_DOMAIN -> company A.
		self.request(OLD_DOMAIN, SITE_A, session_site=SITE_A)
		self.assertEqual(self.frappe.local.request_site, SITE_A)
		self.set_domains(SITE_A, [NEW_DOMAIN], atomic=atomic)
		self.set_domains(SITE_B, [OLD_DOMAIN], atomic=atomic)

	def test_ten_11_a_old_domain_mapping_never_reaches_previous_site(self):
		for atomic in (False, True):
			with self.subTest(atomic=atomic):
				self.set_domains(SITE_A, [OLD_DOMAIN])
				self.set_domains(SITE_B, [])
				self.move_old_domain_to_company_b(atomic=atomic)
				# The default-site fallback opens company A for the old domain: refused.
				self.refused_by_routing(OLD_DOMAIN, SITE_A, SITE_A)
				# Company A's session cannot follow the old domain into company B.
				self.refused_by_guard(OLD_DOMAIN, SITE_B, SITE_A)
				# Company A's new domain never opens company B either.
				self.refused_by_routing(NEW_DOMAIN, SITE_B, SITE_B)
				# A guest with a forged session cookie gets no record on company B.
				with self.assertRaises(PermissionError):
					self.request_with_cookie(OLD_DOMAIN, SITE_B)

	def request_with_cookie(self, host: str, site: str) -> None:
		local = self.frappe.local
		local.site = site
		local.initialised = True
		local.request = Request(
			EnvironBuilder(
				path="/api/v2/document/ToDo/TEN-11-0001",
				headers={"Host": host, "Cookie": "sid=ten-11-sid"},
				environ_base={"REMOTE_ADDR": "203.0.113.11"},
			).get_environ()
		)
		local.session = _Session(sid="Guest", user="Guest", data=_Session())
		self.pin()
		self.verify(after_auth=True)

	def test_ten_11_b_same_company_request_succeeds_after_domain_change(self):
		self.move_old_domain_to_company_b(atomic=True)
		self.request(NEW_DOMAIN, SITE_A, session_site=SITE_A)
		self.assertEqual(self.frappe.local.request_site, SITE_A)
		self.assertEqual(self.frappe.local.session.user, "user@example.test")
		self.request(OLD_DOMAIN, SITE_B, session_site=SITE_B)
		self.assertEqual(self.frappe.local.request_site, SITE_B)
		self.assertEqual(self.frappe.local.session.user, "user@example.test")

	def test_a_domain_claimed_by_both_companies_during_the_change_opens_neither(self):
		self.request(OLD_DOMAIN, SITE_A, session_site=SITE_A)
		self.set_domains(SITE_B, [OLD_DOMAIN])
		self.refused_by_routing(OLD_DOMAIN, SITE_A, SITE_A)
		self.refused_by_routing(OLD_DOMAIN, SITE_B, SITE_B)


if __name__ == "__main__":
	unittest.main()
