# SPDX-License-Identifier: MIT
"""CC-P180: an empty company setting never skips the membership check on a Keycloak-only site.

- CC-P180-A: `identity_keycloak_only` is on and `keycloak_organization_id` is empty. A user without a
  membership opens no session. `session_values` and `membership_ended` follow the same rule.
- CC-P180-B: the company setting is filled. An active member opens a session. A member of another
  company does not.
- CC-P180-C: a production site without the company setting stops the deployment check. That case
  lives in deploy/tests/test_settings.py (`test_cc_p180_c_missing_company_setting_stops_deployment`),
  because the deployment check is a separate script with its own test job. This file also reads the
  list file, so the product side and the deployment side stay together.

Administrator stays exempt. A development site (`identity_keycloak_only` off) without a company setting
keeps its sign-in as it is.

With Frappe installed, the sign-in cases also run through the real callback address. Only the identity
provider is a local sample. Without Frappe, a small stand-in supplies the parts of Frappe that the
membership check reads, and the records live in memory.
"""

import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()
MEMBERSHIP = "PLT Organization Membership"
OWN_COMPANY = "test-ccp180-org-a"
OTHER_COMPANY = "test-ccp180-org-b"
MEMBER = "ccp180.uye@example.test"
OUTSIDER = "ccp180.disaridan@example.test"
SUBJECTS = {MEMBER: "ccp180-member-sub", OUTSIDER: "ccp180-outsider-sub"}
PACKAGE = Path(__file__).resolve().parents[1]
REPOSITORY = PACKAGE.parents[2]
# Turkish texts of the list file and the catalog. The escapes keep the dotless i readable for linters.
OPTIONAL_TAG = "[iste\u011fe ba\u011fl\u0131]"
OLD_NOTE = "Giri\u015f bu de\u011fere ba\u011fl\u0131 de\u011fildir"
TURKISH_REFUSAL = "Bu sitenin \u015firket kimli\u011fi yok. Giri\u015f kapal\u0131."
SITE_LIST = REPOSITORY / "deploy" / "settings" / "tenant-site.production.env.example"


class _Dict(dict):
	def __getattr__(self, name):
		return self.get(name)


class _Database:
	"""The part of `frappe.db` that the membership check reads, with the records in memory."""

	def __init__(self):
		self.rows = {}

	def exists(self, doctype, filters=None):
		if doctype != MEMBERSHIP:
			return None
		for name, row in self.rows.items():
			values = {"name": name, **row}
			if all(
				values.get(field) != wanted[1]
				if isinstance(wanted, tuple) and wanted[0] == "!="
				else values.get(field) == wanted
				for field, wanted in (filters or {}).items()
			):
				return name
		return None


if not REAL_FRAPPE and "frappe" not in sys.modules:
	_stand_in = types.ModuleType("frappe")
	_stand_in.conf = _Dict()
	_stand_in.db = _Database()
	_stand_in._dict = _Dict
	sys.modules["frappe"] = _stand_in

import frappe

from platform_core.identity import site_membership

# MEMBER is active in the own company. OUTSIDER is active only in the other company.
RECORDS = (
	(OWN_COMPANY, MEMBER, "active"),
	(OTHER_COMPANY, OUTSIDER, "active"),
)


def _write_records() -> None:
	if REAL_FRAPPE:
		from platform_core.identity import enterprise_membership

		frappe.db.delete(MEMBERSHIP, {"user": ("in", [MEMBER, OUTSIDER])})
		with enterprise_membership.identity_sync_write():
			for organization, user, status in RECORDS:
				frappe.get_doc(
					{"doctype": MEMBERSHIP, "organization": organization, "user": user, "status": status}
				).insert()
		return
	frappe.db.rows = {
		f"ccp180-{number}": {"organization": organization, "user": user, "status": status}
		for number, (organization, user, status) in enumerate(RECORDS)
	}


class _SiteConfig:
	"""Sets the two site settings for one test and puts the old values back."""

	def __init__(self, test: unittest.TestCase):
		self.test = test

	def set(self, *, keycloak_only: int, organization: str) -> None:
		settings = {"identity_keycloak_only": keycloak_only, "keycloak_organization_id": organization}
		conf = frappe.local.conf if REAL_FRAPPE else frappe.conf
		for key, setting in settings.items():
			old = conf.get(key)
			conf[key] = setting
			self.test.addCleanup(self._restore, conf, key, old)

	@staticmethod
	def _restore(conf, key, old):
		if old is None:
			conf.pop(key, None)
		else:
			conf[key] = old


class TestCCP180MembershipRule(unittest.TestCase):
	"""The three functions the sign-in and every request call, from the module the product calls."""

	def setUp(self):
		if REAL_FRAPPE:
			frappe.set_user("Administrator")
			from platform_core.identity.tests import helpers

			helpers.ensure_user(MEMBER)
			helpers.ensure_user(OUTSIDER)
			self.addCleanup(frappe.db.rollback)
		else:
			patcher = patch.object(frappe, "db", _Database(), create=True)
			patcher.start()
			self.addCleanup(patcher.stop)
		_write_records()
		self.site = _SiteConfig(self)

	def test_cc_p180_a_empty_company_on_keycloak_only_site_refuses_session(self):
		self.site.set(keycloak_only=1, organization="")
		self.assertTrue(site_membership.company_missing())
		for user in (MEMBER, OUTSIDER):
			with self.subTest(user=user):
				self.assertFalse(site_membership.may_open_session(user))
				# The session data names no membership, so the session is not bound to a company.
				self.assertEqual(site_membership.session_values(user), {site_membership.SESSION_FIELD: ""})
				# An open session ends on its next request.
				self.assertTrue(site_membership.membership_ended(user, {}))

	def test_cc_p180_a_setting_written_as_text_counts_too(self):
		self.site.set(keycloak_only="1", organization="   ")
		self.assertFalse(site_membership.may_open_session(MEMBER))
		self.assertTrue(site_membership.membership_ended(MEMBER, {}))

	def test_cc_p180_b_filled_company_admits_only_its_own_active_member(self):
		self.site.set(keycloak_only=1, organization=OWN_COMPANY)
		self.assertFalse(site_membership.company_missing())
		self.assertTrue(site_membership.may_open_session(MEMBER))
		values = site_membership.session_values(MEMBER)
		self.assertTrue(values[site_membership.SESSION_FIELD])
		self.assertFalse(site_membership.membership_ended(MEMBER, {}))
		# A member of another company opens no session here.
		self.assertFalse(site_membership.may_open_session(OUTSIDER))
		self.assertEqual(site_membership.session_values(OUTSIDER), {site_membership.SESSION_FIELD: ""})
		self.assertTrue(site_membership.membership_ended(OUTSIDER, {}))

	def test_administrator_stays_exempt(self):
		self.site.set(keycloak_only=1, organization="")
		self.assertTrue(site_membership.may_open_session("Administrator"))
		self.assertFalse(site_membership.membership_ended("Administrator", {}))
		self.assertFalse(site_membership.may_open_session("Guest"))

	def test_development_site_without_company_keeps_its_sign_in(self):
		self.site.set(keycloak_only=0, organization="")
		self.assertFalse(site_membership.company_missing())
		self.assertTrue(site_membership.may_open_session(OUTSIDER))
		self.assertEqual(site_membership.session_values(OUTSIDER), {})
		self.assertFalse(site_membership.membership_ended(OUTSIDER, {}))

	def test_cc_p180_c_production_list_requires_company_setting(self):
		# The deployment check (deploy/remote/settings.py) treats a key without the optional tag as required.
		lines = SITE_LIST.read_text(encoding="utf-8").splitlines()
		index = next(i for i, line in enumerate(lines) if line.startswith("keycloak_organization_id="))
		comments = []
		for line in reversed(lines[:index]):
			if not line.startswith("#"):
				break
			comments.append(line)
		self.assertTrue(comments, "the key needs its explanation")
		self.assertFalse(any(OPTIONAL_TAG in line or "[optional]" in line for line in comments))
		self.assertFalse(any(OLD_NOTE in line for line in comments))

	def test_sign_in_refusal_names_the_missing_company(self):
		source = (PACKAGE / "identity" / "sign_in.py").read_text(encoding="utf-8")
		check = source.index("if not site_membership.may_open_session(user):")
		self.assertLess(check, source.index("if site_membership.company_missing():"))
		from platform_core import translation_catalog

		catalog = translation_catalog.read_rows(PACKAGE / "locale" / "tr.po")
		self.assertIn(
			["This site has no company identity. Sign-in is closed.", TURKISH_REFUSAL, "platform_core.identity"],
			catalog,
		)


@unittest.skipUnless(REAL_FRAPPE, "The real sign-in callback needs a Frappe site.")
class TestCCP180SignInThroughCallback(unittest.TestCase):
	"""CC-P180-A and CC-P180-B through the real callback address, with a local sample identity provider."""

	@classmethod
	def setUpClass(cls):
		from platform_core.identity import provider_setup
		from platform_core.identity.tests import helpers as h

		super().setUpClass()
		cls.h = h
		cls.settings = h.SiteSettings().__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		frappe.set_user("Administrator")
		h.ensure_user(MEMBER)
		h.ensure_user(OUTSIDER)
		h.refresh()

	def setUp(self):
		h = self.h
		frappe.set_user("Administrator")
		for user, subject in SUBJECTS.items():
			h.clear_links(user)
			h.make_link(subject, user)
		self.addCleanup(self._clean)
		_write_records()
		h.refresh()

	def _clean(self):
		frappe.set_user("Administrator")
		frappe.db.delete(MEMBERSHIP, {"user": ("in", [MEMBER, OUTSIDER])})
		for user in SUBJECTS:
			self.h.clear_links(user)
		self.h.refresh()

	def _provider(self, user):
		from platform_core.identity import identity_provider

		subject = SUBJECTS[user]

		class LocalSampleProvider(identity_provider.IdentityProvider):
			"""Local stand-in for idpass or a compatible provider. It never calls the network."""

			def verify(self, code, attempt):
				if code != "ccp180-code":
					raise identity_provider.IdentityNotVerifiedError(400, "Not verified.")
				return identity_provider.VerifiedIdentity(
					issuer=self.issuer,
					subject=subject,
					claims={
						"sub": subject,
						"email": user,
						"email_verified": True,
						"auth_time": int(time.time()),
					},
					tokens={},
				)

		provider = LocalSampleProvider()
		provider.issuer = self.h.ISSUER
		return provider

	def _sign_in(self, user, organization):
		h = self.h
		client = h.new_client()
		with h.SiteSettings({"identity_keycloak_only": 1, "keycloak_organization_id": organization}):
			started, query = h.start_login(client, "/panel")
			self.assertEqual(started.status_code, 200, started.data[:300])
			with patch(
				"platform_core.identity.sign_in.identity_provider_for", return_value=self._provider(user)
			):
				response = h.request(
					client.get, h.CALLBACK, query_string={"code": "ccp180-code", "state": query["state"]}
				)
			signed_in = h.logged_user(client)
		h.refresh()
		return response, signed_in

	def test_cc_p180_a_user_without_membership_cannot_sign_in(self):
		response, user = self._sign_in(OUTSIDER, "")
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(user, "Guest")
		self.assertEqual(self.h.session_count(OUTSIDER), 0)

	def test_cc_p180_b_active_member_signs_in_and_other_company_member_does_not(self):
		response, user = self._sign_in(MEMBER, OWN_COMPANY)
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.assertEqual(user, MEMBER)
		response, user = self._sign_in(OUTSIDER, OWN_COMPANY)
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(user, "Guest")
		self.assertEqual(self.h.session_count(OUTSIDER), 0)


if __name__ == "__main__":
	unittest.main()
