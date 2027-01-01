# SPDX-License-Identifier: MIT
"""TEN-10: a portal never shows the record of the same person in another company.

Expected behaviour comes from task TEN-10:

- TEN-10-A: one person (one IDPass identity, one e-mail) is a portal member of company A and of
  company B. The record of B never shows in A's portal: not with A's session and B's link token,
  not with B's session on A's address, not with A's session on B's address, and not with a site
  header or a `site` query that names B.
- TEN-10-B: the permitted portal operation of the same company succeeds. The person opens B's
  record link in B's portal. A member of B without the portal role is refused.

The tests call the portal method `platform_core.api.access.open_record_link` (it is on the
`website_user_allowed_methods` list), which runs `record_links.open_link` and the unchanged
`platform_core.site_guard`. The login binds each session with `site_guard.bind_current_session`.
Each company is its own isolated `ten-10` sample site with its own record store. Frappe is a small
local stand-in, so the tests run with plain `unittest`. No server and no customer data is used.
"""

import sys
import unittest
from datetime import datetime, timedelta
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core import site_guard

SITE_A = "ten-10-a.example.test"
SITE_B = "ten-10-b.example.test"
PERSON = "same.person@ten-10.example.test"
NO_ROLE = "no.role@ten-10.example.test"
PORTAL_ROLE = "TEN-10 Portal Member"
DOCTYPE = "TEN-10 Portal Record"
RECORD_B = "TEN-10-B-0001"
TOKEN_B = "b" * 43
OPEN_METHOD = "platform_core.api.access.open_record_link"
NOW = datetime(2026, 12, 31, 12, 0)
APP = Path(__file__).resolve().parents[1]


class _Session(dict):
	"""Attribute and key access, like `frappe._dict`."""

	__getattr__ = dict.get

	def __setattr__(self, key, attribute):
		self[key] = attribute


class _DoesNotExistError(Exception):
	pass


class _Record:
	def __init__(self, site, name):
		self.doctype = DOCTYPE
		self.name = name
		self.creation = NOW
		self._site = site

	def has_permission(self, ptype, user=None):
		return ptype == "read" and PORTAL_ROLE in self._site["roles"].get(user, ())


class _Frappe(SimpleNamespace):
	"""Two company sites. Every read goes to the database of `local.site` only."""

	@property
	def session(self):
		return self.local.session

	@property
	def db(self):
		return SimpleNamespace(get_value=self._get_value)

	def _site(self):
		return self.sites[self.local.site]

	def _get_value(self, doctype, filters, fields, *, as_dict, for_update, cache=False):
		self.reads.append((self.local.site, doctype))
		return self._site()["links"].get(filters["token_hash"])

	def get_doc(self, doctype, name):
		self.reads.append((self.local.site, doctype))
		if doctype != DOCTYPE or name not in self._site()["records"]:
			raise _DoesNotExistError(name)
		return _Record(self._site(), name)


def _load(name, relative_path):
	spec = spec_from_file_location(name, APP / relative_path)
	module = module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def _company(records=(), links=None, roles=None):
	return {"records": set(records), "links": links or {}, "roles": roles or {}}


class PortalCompanyIsolationTest(unittest.TestCase):
	def setUp(self):
		link_b = SimpleNamespace(
			name="c" * 32,
			target_type=DOCTYPE,
			target_name=RECORD_B,
			target_created_at=NOW,
			expires_at=NOW + timedelta(days=7),
			revoked_at=None,
		)
		self.frappe = _Frappe(
			sites={
				SITE_A: _company(roles={PERSON: {PORTAL_ROLE}}),
				SITE_B: _company(
					records=[RECORD_B],
					links={sha256(TOKEN_B.encode("ascii")).hexdigest(): link_b},
					roles={PERSON: {PORTAL_ROLE}, NO_ROLE: {"TEN-10 Other Member"}},
				),
			},
			reads=[],
			local=SimpleNamespace(),
			response={},
			flags=SimpleNamespace(mute_messages=False),
			form_dict={},
			cache=None,
			whitelist=lambda **kwargs: lambda function: function,
			get_meta=lambda doctype: SimpleNamespace(istable=False, issingle=False, is_virtual=False),
			_=lambda text, **kwargs: text,
			_dict=_Session,
			PermissionError=PermissionError,
			DoesNotExistError=_DoesNotExistError,
		)
		self.frappe.throw = self._throw
		self.frappe.set_user = lambda user: setattr(self.frappe.local.session, "user", user)
		decorator = SimpleNamespace(rate_limit=lambda **kwargs: lambda function: function)
		modules = patch.dict(
			sys.modules,
			{
				"frappe": self.frappe,
				"frappe.permissions": Mock(),
				"frappe.rate_limiter": decorator,
				"frappe.utils": SimpleNamespace(now_datetime=lambda: NOW, get_datetime=lambda timestamp: timestamp),
				"frappe.utils.synchronization": Mock(),
				"frappe.database": Mock(),
				"frappe.database.database": Mock(),
				"platform_core.audit_history": Mock(),
				"platform_core.idempotency.write_guard": Mock(),
				"platform_core.identity": Mock(),
				"platform_core.identity.api": Mock(),
				"platform_core.net": Mock(),
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		sys.modules["platform_core.access"] = Mock(
			record_links=_load("ten_10_record_links", "access/record_links.py")
		)
		self.api = _load("ten_10_access_api", "api/access.py")
		self.sessions = {
			(site, user): self.login(site, user) for site in (SITE_A, SITE_B) for user in (PERSON, NO_ROLE)
		}

	@staticmethod
	def _throw(message, error):
		raise error(message)

	def login(self, site, user):
		"""The login hook binds the new session to the site that created it."""
		self.frappe.local.site = site
		self.frappe.local.session = _Session(sid=f"ten-10-{site}-{user}", user=user, data=_Session())
		site_guard.bind_current_session()
		return self.frappe.local.session

	def open_link(self, site, session, *, host=None, headers=None, args=None):
		"""Frappe opened `site` for the portal request and restored the cookie's session."""
		self.frappe.response = {}
		self.frappe.local.response_headers = {}
		self.frappe.local.site = site
		self.frappe.local.initialised = True
		self.frappe.local.session = _Session(session, data=_Session(session.data))
		self.frappe.form_dict = {"cmd": OPEN_METHOD, "token": TOKEN_B}
		self.frappe.local.request = SimpleNamespace(
			method="POST",
			path=f"/api/method/{OPEN_METHOD}",
			host=host or site,
			headers={"Host": host or site, **(headers or {})},
			args=args or {},
			cookies={"sid": session.sid},
		)
		return self.api.open_record_link(TOKEN_B)

	def assert_refused_before_read(self, site, session, *, replayed=False, **request):
		with self.assertRaises(PermissionError):
			self.open_link(site, session, **request)
		# A session of another site is also dropped, so no later hook runs as that person.
		if replayed:
			self.assertEqual(self.frappe.local.session.user, "Guest")
		self.assertEqual(self.frappe.reads, [])

	def test_ten_10_a_same_person_never_sees_other_company_portal_record(self):
		person_a, person_b = self.sessions[(SITE_A, PERSON)], self.sessions[(SITE_B, PERSON)]
		# A's portal with A's own session: B's link token finds nothing in A's database.
		reply = self.open_link(SITE_A, person_a)
		self.assertEqual(reply, {"status": "unavailable"})
		self.assertEqual(self.frappe.response["http_status_code"], 404)
		self.assertNotIn(RECORD_B, repr(reply))
		self.assertTrue(all(site == SITE_A for site, _doctype in self.frappe.reads))
		self.frappe.reads.clear()
		# B's portal session cannot be replayed on A's address, nor A's session on B's address.
		self.assert_refused_before_read(SITE_A, person_b, replayed=True)
		self.assert_refused_before_read(SITE_B, person_a, replayed=True)
		# A's portal cannot name B by a site header or a site query.
		self.assert_refused_before_read(SITE_A, person_a, headers={site_guard.SITE_HEADER: SITE_B})
		self.assert_refused_before_read(SITE_A, person_a, args={"site": SITE_B})
		self.assert_refused_before_read(SITE_A, person_a, host=SITE_B)

	def test_ten_10_b_same_company_portal_member_opens_own_record(self):
		reply = self.open_link(SITE_B, self.sessions[(SITE_B, PERSON)])
		self.assertEqual(reply, {"doctype": DOCTYPE, "name": RECORD_B})
		self.assertEqual(self.frappe.response["http_status_code"], 200)
		self.assertEqual(self.frappe.local.session.user, PERSON)
		self.assertTrue(all(site == SITE_B for site, _doctype in self.frappe.reads))

	def test_ten_10_b_member_without_portal_role_is_refused(self):
		reply = self.open_link(SITE_B, self.sessions[(SITE_B, NO_ROLE)])
		self.assertEqual(reply, {"status": "unavailable"})
		self.assertEqual(self.frappe.response["http_status_code"], 404)
		self.assertNotIn(RECORD_B, repr(reply))


if __name__ == "__main__":
	unittest.main()
