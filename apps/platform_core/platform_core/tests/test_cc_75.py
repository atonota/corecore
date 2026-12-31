# SPDX-License-Identifier: MIT
"""CC-75: reopen a suspended company. A closed company stays closed.

A company site is active, suspended or closed. Suspension is a pause. Closing is a permanent decision.

- CC-75-A: the suspended A site ("askidaki A sitesi") is suspended. Reactivation opens it, so members can request
  access again.
- CC-75-B: the site of a permanent closing decision ("kalici kapanis karari") is closed. Reactivation is refused, and the company does not
  become active by itself.

The tests call the product where it is called: the identity-sync handler
`provisioning.set_company_status` (behind `platform_core.api.identity.set_company_status`), the
`on_session_creation` hook after sign-in and `before_request` on every request.

Each test builds its own temporary site provider. No live site is created. The A example and the B
example share no site and no status. When Frappe is not installed, a small stand-in module supplies the
Frappe parts that the product reads.
"""

import importlib.util
import sys
import types
import unittest
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch


def _has_real_frappe() -> bool:
	module = sys.modules.get("frappe")
	if module is not None:
		return getattr(module, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _FrappeModule(types.ModuleType):
	"""Like real Frappe, `frappe.session` is the session of `frappe.local`."""

	@property
	def session(self):
		return getattr(self.local, "session", None)

	@session.setter
	def session(self, session):
		self.local.session = session


def _module(name: str) -> types.ModuleType:
	return sys.modules.get(name) or types.ModuleType(name)


def _install_frappe_stand_in() -> None:
	frappe = _module("frappe")
	if not hasattr(frappe, "local"):
		frappe.local = types.SimpleNamespace(session=_Dict())
	frappe.__class__ = _FrappeModule
	for name, base in (
		("ValidationError", Exception),
		("PermissionError", Exception),
		("AuthenticationError", Exception),
		("DoesNotExistError", Exception),
	):
		if not hasattr(frappe, name):
			setattr(frappe, name, type(name, (base,), {}))
	frappe.SessionExpired = getattr(
		frappe, "SessionExpired", type("SessionExpired", (Exception,), {"http_status_code": 401})
	)

	def throw(message, exc=None):
		raise (exc or frappe.ValidationError)(message)

	frappe._ = getattr(frappe, "_", None) or (lambda text, context=None: text)
	frappe.throw = getattr(frappe, "throw", None) or throw
	frappe.whitelist = getattr(frappe, "whitelist", None) or (lambda **kwargs: lambda fn: fn)
	frappe.get_request_header = getattr(frappe, "get_request_header", None) or (
		lambda name: frappe.local.request.headers.get(name)
	)
	frappe._dict = _Dict
	frappe.flags = getattr(frappe, "flags", None) or _Dict()
	frappe.form_dict = getattr(frappe, "form_dict", None) or _Dict()
	frappe.local.form_dict = frappe.form_dict
	frappe.conf = getattr(frappe, "conf", None) or _Dict()
	frappe.log_error = getattr(frappe, "log_error", None) or (lambda *args, **kwargs: None)
	frappe.clear_cache = getattr(frappe, "clear_cache", None) or (lambda user=None, doctype=None: None)
	if not hasattr(frappe, "db"):
		frappe.db = types.SimpleNamespace(exists=lambda *args, **kwargs: None)
	frappe.set_user = getattr(frappe, "set_user", None) or (
		lambda user: setattr(frappe.local.session, "user", user)
	)

	frappe_utils = _module("frappe.utils")
	frappe_utils.cint = getattr(frappe_utils, "cint", None) or (lambda number: int(number or 0))
	frappe_utils.cstr = getattr(frappe_utils, "cstr", None) or (
		lambda text: "" if text is None else str(text)
	)
	frappe_utils.now_datetime = getattr(frappe_utils, "now_datetime", None) or datetime.now
	frappe_utils.get_datetime = getattr(frappe_utils, "get_datetime", None) or (
		lambda moment: moment if isinstance(moment, datetime) else datetime.fromisoformat(str(moment))
	)
	frappe_utils.get_system_timezone = getattr(frappe_utils, "get_system_timezone", None) or (lambda: "UTC")
	frappe_utils.time_diff_in_seconds = getattr(
		frappe_utils, "time_diff_in_seconds", lambda later, earlier: 0
	)
	frappe_utils.validate_email_address = getattr(
		frappe_utils, "validate_email_address", lambda email, throw=False: email
	)
	frappe.utils = frappe_utils

	frappe_model = _module("frappe.model")
	document = _module("frappe.model.document")
	document.Document = getattr(document, "Document", object)
	rename = _module("frappe.model.rename_doc")
	rename.rename_doc = getattr(rename, "rename_doc", None) or (lambda *args, **kwargs: None)
	auth = _module("frappe.auth")
	auth.clear_cookies = lambda: None
	sessions = _module("frappe.sessions")
	sessions.delete_session = lambda sid=None, user=None, reason=None: None
	sessions.clear_sessions = lambda user=None, keep_current=False, force=False: None
	frappe.auth, frappe.sessions = auth, sessions

	# Outside this rule: the shell caches, Keycloak and the sign-in module get stand-ins.
	shell_api = _module("platform_core.shell.api")
	shell_api.forget_user_bootstrap = lambda user: None
	keycloak_session = _module("platform_core.identity.keycloak_session")
	keycloak_session.ensure_active = lambda sid, session_data, renew=True: True
	keycloak_session.forget = lambda sid: None
	sign_in = _module("platform_core.identity.sign_in")
	sign_in.SignInRefusedError = getattr(
		sign_in, "SignInRefusedError", type("SignInRefusedError", (Exception,), {})
	)
	site_settings = _module("platform_core.identity.site_settings")
	site_settings.issuer = getattr(site_settings, "issuer", None) or (lambda: "")

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": frappe_utils,
			"frappe.model": frappe_model,
			"frappe.model.document": document,
			"frappe.model.rename_doc": rename,
			"frappe.auth": auth,
			"frappe.sessions": sessions,
			"platform_core.shell.api": shell_api,
			"platform_core.identity.keycloak_session": keycloak_session,
			"platform_core.identity.sign_in": sign_in,
			"platform_core.identity.site_settings": site_settings,
		}
	)


if not REAL_FRAPPE:
	_install_frappe_stand_in()

import frappe

from platform_core.identity import company_status, provisioning, session_policy
from platform_core.identity.exceptions import CompanyClosed, InvalidInput

SUSPENDED_SITE = "cc75-askidaki-a.example.test"
CLOSED_SITE = "cc75-kalici-kapanis-b.example.test"
MEMBER = "cc75.uye@example.test"
PACKAGE = Path(__file__).resolve().parents[1]


class _TemporarySites:
	"""A temporary site provider. Each site keeps its own company status in memory."""

	def __init__(self, statuses: dict[str, str]):
		self.statuses = dict(statuses)
		self.writes: list[tuple[str, str]] = []
		self.withdraw_until: dict[str, str | None] = {}
		self.closing: dict[str, bool] = {}
		self.keep_suspended: dict[str, bool] = {}

	def read(self, site: str, fresh: bool = False) -> str | None:
		return self.statuses.get(site)

	def lock(self, site: str):
		return nullcontext()

	def write(self, site: str, status: str) -> None:
		self.writes.append((site, status))
		self.statuses[site] = status

	def read_withdraw_until(self, site: str, fresh: bool = False) -> str | None:
		return self.withdraw_until.get(site)

	def write_withdraw_until(self, site: str, until: str | None) -> None:
		self.writes.append((site, f"withdraw_until={until}"))
		self.withdraw_until[site] = until

	def read_closing(self, site: str, fresh: bool = False) -> bool:
		return self.closing.get(site, False)

	def write_closing(self, site: str, closing: bool) -> None:
		self.writes.append((site, f"closing={closing}"))
		self.closing[site] = closing

	def read_keep_suspended(self, site: str, fresh: bool = False) -> bool:
		return self.keep_suspended.get(site, False)

	def write_keep_suspended(self, site: str, keep: bool) -> None:
		self.writes.append((site, f"keep_suspended={keep}"))
		self.keep_suspended[site] = keep


class _Request:
	"""A plain user request of the panel. It is not background polling."""

	def __init__(self):
		self.path = "/api/method/frappe.client.get_list"
		self.headers = {}
		self.form = {}
		self.args = {}


class _SessionObject:
	def __init__(self, session):
		self.sid = session.sid
		self.session = session
		self.stored = None

	def update(self, force=False):
		self.stored = dict(self.session.data)
		return True


class _CompanySiteCase(unittest.TestCase):
	STATUSES: ClassVar[dict[str, str]] = {}

	def setUp(self):
		saved = {
			name: getattr(frappe.local, name, None) for name in ("site", "session", "session_obj", "request")
		}
		self.addCleanup(self._restore, saved)
		self.sites = _TemporarySites(self.STATUSES)
		self.deleted = []
		for target, replacement in (
			(
				"platform_core.identity.company_status.service",
				lambda: company_status.CompanyStatus(self.sites),
			),
			("frappe.sessions.delete_session", self._record_deleted_session),
			("frappe.sessions.clear_sessions", lambda user=None, keep_current=False, force=False: None),
			("frappe.auth.clear_cookies", lambda: None),
			(
				"platform_core.identity.keycloak_session.ensure_active",
				lambda sid, session_data, renew=True: True,
			),
			("platform_core.identity.keycloak_session.forget", lambda sid: None),
			("platform_core.identity.session_policy.mark_activity", lambda sid, user: None),
			("platform_core.identity.session_policy.forget_session", lambda sid, user: None),
			# Lifetime, idle time and membership are other rules (G-43, CC-10).
			("platform_core.identity.session_policy._lifespan_reached", lambda: False),
			("platform_core.identity.session_policy._idle_limit_reached", lambda sid: False),
			("platform_core.identity.site_membership.site_organization", lambda: ""),
			# Role changes of open sessions are another rule (CC-200).
			("platform_core.identity.session_policy.access_snapshot", lambda user: {}),
			("platform_core.identity.session_policy.refresh_access", lambda sid, user, session: False),
		):
			patcher = patch(target, replacement)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.flags.pop("identity_sign_in_pending", None)
		frappe.local.request = _Request()

	def _restore(self, saved):
		for name, saved_value in saved.items():
			setattr(frappe.local, name, saved_value)

	def _record_deleted_session(self, sid=None, user=None, reason=None):
		self.deleted.append((sid, user, reason))

	def _use_session(self, session):
		frappe.local.session = session

	def sign_in(self, site: str, sid: str) -> dict:
		"""Frappe opens a session on the site and then calls the `on_session_creation` hook."""
		frappe.local.site = site
		session = frappe._dict(
			sid=sid, user=MEMBER, data=frappe._dict(user=MEMBER, creation=datetime.now().isoformat(sep=" "))
		)
		self._use_session(session)
		frappe.local.session_obj = _SessionObject(session)
		session_policy.on_session_creation()
		return frappe.local.session_obj.stored

	def request(self, site: str, sid: str, stored: dict) -> dict:
		"""A later member request: Frappe reads the stored session record and runs `before_request`."""
		frappe.local.site = site
		self._use_session(frappe._dict(sid=sid, user=MEMBER, data=frappe._dict(stored)))
		session_policy.before_request()
		return session_policy.session_member()

	def identity_sync(self, site: str, status: object, **fields) -> dict:
		"""identity-sync calls the endpoint on the company's own site with its service token."""
		frappe.local.site = site
		return provisioning.set_company_status({"status": status, **fields})


class TestCC75ASuspendedSiteReopens(_CompanySiteCase):
	STATUSES: ClassVar[dict[str, str]] = {SUSPENDED_SITE: company_status.SUSPENDED}

	def test_cc_75_a_reactivated_suspended_site_lets_members_request_access_again(self):
		stored = self.sign_in(SUSPENDED_SITE, "cc75a" + "a" * 27)
		with self.assertRaises(frappe.SessionExpired):
			self.request(SUSPENDED_SITE, "cc75a" + "a" * 27, stored)
		self.assertEqual(self.deleted, [("cc75a" + "a" * 27, MEMBER, session_policy.COMPANY_NOT_ACTIVE)])

		reopened = self.identity_sync(SUSPENDED_SITE, "active")

		self.assertEqual(
			reopened,
			{"site": SUSPENDED_SITE, "status": "active", "members_can_request_access": True},
		)
		self.assertEqual(self.sites.writes, [(SUSPENDED_SITE, company_status.ACTIVE)])
		again = self.sign_in(SUSPENDED_SITE, "cc75b" + "b" * 27)
		member = self.request(SUSPENDED_SITE, "cc75b" + "b" * 27, again)
		self.assertEqual((member["site"], member["user"]), (SUSPENDED_SITE, MEMBER))
		self.assertEqual(len(self.deleted), 1)

	def test_reactivation_is_repeatable(self):
		self.identity_sync(SUSPENDED_SITE, "active")
		second = self.identity_sync(SUSPENDED_SITE, "active")
		self.assertEqual(second["status"], "active")
		self.assertEqual(self.sites.writes, [(SUSPENDED_SITE, company_status.ACTIVE)])

	def test_active_site_can_be_suspended_and_reopened(self):
		self.identity_sync(SUSPENDED_SITE, "active")
		suspended = self.identity_sync(SUSPENDED_SITE, "suspended")
		self.assertEqual(suspended["members_can_request_access"], False)
		self.assertEqual(self.identity_sync(SUSPENDED_SITE, "active")["status"], "active")

	def test_unknown_status_is_refused(self):
		for status in ("open", "", None, 1):
			with self.subTest(status=status), self.assertRaises(InvalidInput):
				self.identity_sync(SUSPENDED_SITE, status)
		self.assertEqual(self.sites.writes, [])


class TestCC75BClosedCompanyStaysClosed(_CompanySiteCase):
	STATUSES: ClassVar[dict[str, str]] = {CLOSED_SITE: company_status.CLOSED}

	def test_cc_75_b_permanently_closed_company_is_not_reactivated(self):
		with self.assertRaises(CompanyClosed):
			self.identity_sync(CLOSED_SITE, "active")

		self.assertEqual(self.sites.statuses, {CLOSED_SITE: company_status.CLOSED})
		self.assertEqual(self.sites.writes, [])
		stored = self.sign_in(CLOSED_SITE, "cc75c" + "c" * 27)
		with self.assertRaises(frappe.SessionExpired):
			self.request(CLOSED_SITE, "cc75c" + "c" * 27, stored)
		self.assertEqual(self.deleted, [("cc75c" + "c" * 27, MEMBER, session_policy.COMPANY_NOT_ACTIVE)])

	def test_closed_company_cannot_go_back_to_suspended(self):
		with self.assertRaises(CompanyClosed):
			self.identity_sync(CLOSED_SITE, "suspended")
		self.assertEqual(self.identity_sync(CLOSED_SITE, "closed")["status"], "closed")
		self.assertEqual(self.sites.writes, [])

	def test_unknown_stored_status_fails_closed(self):
		self.sites.statuses[CLOSED_SITE] = "broken"
		with self.assertRaises(CompanyClosed):
			self.identity_sync(CLOSED_SITE, "active")
		self.assertFalse(company_status.service().access_open(CLOSED_SITE))


class TestCC75EndpointIsWired(unittest.TestCase):
	def test_endpoint_takes_the_identity_sync_token_and_calls_the_handler(self):
		source = (PACKAGE / "api" / "identity.py").read_text(encoding="utf-8")
		endpoint = source.split("def set_company_status(", 1)[1].split("\n\n\n", 1)[0]
		self.assertIn("service_token.require_service(SERVICE)", endpoint)
		self.assertIn('_only("status", "withdraw", "withdraw_until")', endpoint)
		self.assertIn("provisioning.set_company_status(", endpoint)


if __name__ == "__main__":
	unittest.main()
