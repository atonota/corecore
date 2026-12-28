# SPDX-License-Identifier: MIT
"""CC-07: signing out closes only the local session of that device.

The same member opens two sessions, O1 and O2, on two devices. The first device signs out through
`platform_core.api.auth.logout`. The product closes only the session that sent the request.

After that, the browser goes to the Keycloak logout address. Keycloak ends its own session of the
first device and sends a back-channel logout token with that Keycloak `sid`
(`platform_core.api.keycloak_backchannel_logout`). The token must not close the second device either.

The tests call the product where Frappe calls it: `sign_out.logout_current_session` from the logout
endpoint and `sign_out.handle_logout_token` from the back-channel endpoint. Keycloak and the database
are outside services, so the tests answer for them with stand-ins. When Frappe is not installed, a small
stand-in module supplies the Frappe parts these modules read. The tests need no Frappe site.

Frappe 16.55: `LoginManager.logout` deletes only `frappe.session.sid` (frappe/auth.py:368-379), and
`delete_session` removes the session record and its cache entry (frappe/sessions.py:82-100). The
stand-in session store below behaves the same way.
"""

import importlib.util
import json
import sys
import time
import types
import unittest
from datetime import datetime
from unittest.mock import patch


def _is_real(name: str) -> bool:
	"""True for an installed module. A stand-in of another test has no file, so it is not real."""
	if name in sys.modules:
		return getattr(sys.modules[name], "__file__", None) is not None
	return importlib.util.find_spec(name) is not None


REAL_FRAPPE = _is_real("frappe")
REAL_OIDC = _is_real("oidc_verify")


class _Dict(dict):
	"""Attribute access like `frappe._dict`."""

	def __getattr__(self, name):
		return self.get(name)

	def __setattr__(self, name, attribute_value):
		self[name] = attribute_value


class _Cache:
	"""The part of `frappe.cache` that sign-out uses, kept in memory."""

	def __init__(self):
		self.values = {}
		self.sets = {}

	def make_key(self, key):
		return key

	def set_value(self, key, cached_value, expires_in_sec=None, user=None):
		self.values[key] = cached_value

	def get_value(self, key, expires=False, use_local_cache=True, user=None):
		return self.values.get(key)

	def delete_value(self, key, user=None):
		self.values.pop(key, None)
		self.sets.pop(key, None)

	def set(self, key, cached_value, ex=None, nx=False):
		if nx and key in self.values:
			return False
		self.values[key] = cached_value
		return True

	def sadd(self, name, member):
		self.sets.setdefault(name, set()).add(member)

	def smembers(self, name):
		return set(self.sets.get(name, set()))

	def srem(self, name, member):
		self.sets.get(name, set()).discard(member)

	def expire_key(self, name, seconds):
		pass


class _ThrowError(Exception):
	pass


class _FrappeStandIn(types.ModuleType):
	"""Like real Frappe, `frappe.session` is the session of `frappe.local` (a LocalProxy there)."""

	@property
	def session(self):
		return getattr(self.local, "session", None)

	@session.setter
	def session(self, session):
		self.local.session = session


def _module(name: str) -> types.ModuleType:
	"""The stand-in module. Another test may have installed one first; this test reuses it."""
	if name in sys.modules:
		return sys.modules[name]
	return _FrappeStandIn(name) if name == "frappe" else types.ModuleType(name)


def _add(module: types.ModuleType, **names) -> None:
	"""Adds only the missing names, so a stand-in of another test keeps its own parts."""
	for name, attribute_value in names.items():
		vars(module).setdefault(name, attribute_value)


def _install_frappe_stand_in() -> None:
	frappe = _module("frappe")
	validation_error = getattr(frappe, "ValidationError", None) or type(
		"ValidationError", (Exception,), {"http_status_code": 417}
	)

	def throw(message, exc=_ThrowError, *args, **kwargs):
		raise exc(message)

	def set_user(user):
		frappe.local.session.user = user
		frappe.session = frappe.local.session

	_add(
		frappe,
		ValidationError=validation_error,
		SessionExpired=type("SessionExpired", (Exception,), {"http_status_code": 401}),
		AuthenticationError=type("AuthenticationError", (Exception,), {"http_status_code": 401}),
		PermissionError=type("PermissionError", (Exception,), {"http_status_code": 403}),
		DoesNotExistError=type("DoesNotExistError", (validation_error,), {"http_status_code": 404}),
		_dict=_Dict,
		_=lambda text, context=None: text,
		local=types.SimpleNamespace(),
		flags=_Dict(),
		form_dict=_Dict(),
		conf=_Dict(),
		cache=_Cache(),
		log_error=lambda *args, **kwargs: None,
		throw=throw,
		set_user=set_user,
	)
	if not isinstance(frappe, _FrappeStandIn):
		_add(frappe, session=_Dict())

	def time_diff_in_seconds(later, earlier):
		if isinstance(earlier, str):
			earlier = datetime.fromisoformat(earlier)
		return (later - earlier).total_seconds()

	frappe_utils = _module("frappe.utils")
	_add(
		frappe_utils,
		cint=lambda number: int(number or 0),
		cstr=lambda text: "" if text is None else str(text),
		now_datetime=datetime.now,
		get_datetime=lambda moment: moment
		if isinstance(moment, datetime)
		else datetime.fromisoformat(moment),
		get_url=lambda path="": "https://birinci-sirket.example.test" + (path or ""),
		time_diff_in_seconds=time_diff_in_seconds,
	)
	translate = _module("frappe.translate")
	_add(translate, get_all_languages=lambda *args, **kwargs: ["tr", "en"])
	auth = _module("frappe.auth")
	_add(auth, clear_cookies=lambda: None)
	sessions = _module("frappe.sessions")
	_add(
		sessions,
		delete_session=lambda sid=None, user=None, reason=None: None,
		get_expiry_in_seconds=lambda *args, **kwargs: 86400,
	)
	_add(frappe, utils=frappe_utils, auth=auth, sessions=sessions, translate=translate)
	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": frappe_utils,
			"frappe.auth": auth,
			"frappe.sessions": sessions,
			"frappe.translate": translate,
		}
	)


def _install_outside_stand_ins() -> None:
	"""Modules that reach Keycloak, the shell or the token verifier. Only their used parts exist here."""
	shell_api = _module("platform_core.shell.api")
	_add(shell_api, forget_user_bootstrap=lambda user: None)
	keycloak_session = _module("platform_core.identity.keycloak_session")
	_add(
		keycloak_session,
		ensure_active=lambda sid, session_data, renew=True: True,
		forget=lambda sid: None,
	)
	jwks = _module("platform_core.identity.jwks")
	_add(
		jwks,
		jwks_cache=lambda url: None,
		is_keys_unavailable=lambda error: False,
		report_keys_unavailable=lambda url: None,
	)
	identity_api = _module("platform_core.identity.api")
	_add(identity_api, mobile_azp=frozenset)
	sys.modules.update(
		{
			"platform_core.shell.api": shell_api,
			"platform_core.identity.keycloak_session": keycloak_session,
			"platform_core.identity.jwks": jwks,
			"platform_core.identity.api": identity_api,
		}
	)


def _install_oidc_stand_in() -> None:
	oidc = types.ModuleType("oidc_verify")

	class TokenError(Exception):
		def __init__(self, code):
			super().__init__(code)
			self.code = code

	oidc.TokenError = TokenError
	oidc.verify_logout_token = lambda token, **kwargs: json.loads(token)
	sys.modules["oidc_verify"] = oidc


if not REAL_FRAPPE:
	_install_frappe_stand_in()
	_install_outside_stand_ins()
if not REAL_OIDC:
	_install_oidc_stand_in()

import frappe

from platform_core.identity import sign_in, sign_out

MEMBER = "uye.ornek@example.test"
SUBJECT = "uye-kimligi-7"
ISSUER = "https://kimlik.example.test/realms/platform"
# Each device has its own Keycloak session and its own Frappe session.
KEYCLOAK_O1 = "c7a1c7a1-0001-4c07-8c07-c7a1c7a10001"
KEYCLOAK_O2 = "c7a2c7a2-0002-4c07-8c07-c7a2c7a20002"
FRAPPE_O1 = "cc07" + "1" * 28
FRAPPE_O2 = "cc07" + "2" * 28
SETTINGS = _Dict(
	public_url="https://kimlik.example.test",
	realm="platform",
	client_id="sirket-sitesi",
	panel_url="https://birinci-sirket.example.test/panel",
	issuer=ISSUER,
	jwks_url="https://kimlik.example.test/realms/platform/protocol/openid-connect/certs",
)


class _LoginManager:
	"""Frappe's `LoginManager.logout` for the current user: it deletes only `frappe.session.sid`."""

	def __init__(self, test):
		self.test = test

	def logout(self, arg="", user=None):
		session = frappe.local.session
		sign_out.delete_session(session.sid, user=session.user, reason="User Manually Logged Out")
		frappe.local.session = _Dict(sid="Guest", user="Guest", data=_Dict())


class TestCC07LocalSignOut(unittest.TestCase):
	def setUp(self):
		saved = {name: getattr(frappe.local, name, None) for name in ("session", "login_manager", "request")}
		saved_headers = getattr(frappe.local, "response_headers", None)

		def restore():
			for name, saved_value in saved.items():
				setattr(frappe.local, name, saved_value)
			frappe.local.response_headers = saved_headers
			if not REAL_FRAPPE:
				frappe.session = frappe.local.session

		self.addCleanup(restore)
		# The Frappe "Sessions" table: sid -> (user, creation time).
		self.records = {}
		self.cache = _Cache()
		for target, replacement in (
			("frappe.cache", self.cache),
			("frappe.sessions.get_expiry_in_seconds", lambda *args, **kwargs: 86400),
			("platform_core.identity.sign_out.delete_session", self._delete_session),
			("platform_core.identity.sign_out._session_owner", self._session_owner),
			("platform_core.identity.sign_out.sessions_for_user_before", self._sessions_before),
			("platform_core.identity.sign_out.site_settings.get", lambda: SETTINGS),
			("platform_core.identity.sign_out.session_policy.forget_session", lambda *a, **k: None),
			("platform_core.identity.sign_out.session_policy.forget_user_cache", lambda user: None),
			("platform_core.identity.sign_out.keycloak_session.forget", lambda sid, *, stored=False: None),
			# Keycloak signs the logout token. The stand-in verifier returns the claims it was given.
			("oidc_verify.verify_logout_token", lambda token, **kwargs: json.loads(token)),
			# The member is linked to this Keycloak subject.
			("frappe.db", types.SimpleNamespace(get_value=self._linked_user)),
		):
			patcher = patch(target, replacement, create=True)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.local.request = None
		frappe.local.response_headers = {}
		frappe.local.login_manager = _LoginManager(self)

	# The database stand-in.

	def _delete_session(self, sid=None, user=None, reason=None, *, sid_hash=None):
		self.records.pop(sid_hash or sid, None)

	def _session_owner(self, frappe_sid):
		record = self.records.get(frappe_sid)
		return record[0] if record else None

	def _sessions_before(self, user, iat):
		return [
			(sid, owner)
			for sid, (owner, created) in self.records.items()
			if owner == user and created < iat + 1
		]

	def _linked_user(self, doctype, filters, field):
		return MEMBER if filters.get("subject") == SUBJECT else None

	def _resume(self, frappe_sid):
		"""Frappe reads the session record for the cookie. A missing record means a Guest request."""
		record = self.records.get(frappe_sid)
		if record is None:
			return _Dict(sid="Guest", user="Guest", data=_Dict())
		return _Dict(sid=frappe_sid, user=record[0], data=_Dict(keycloak_sid=self.keycloak[frappe_sid]))

	# Steps of the scenario.

	def _sign_in_two_devices(self):
		"""The member signs in on two devices. The sign-in callback indexes each Keycloak session."""
		created = time.time() - 60
		self.keycloak = {FRAPPE_O1: KEYCLOAK_O1, FRAPPE_O2: KEYCLOAK_O2}
		for frappe_sid, keycloak_sid in self.keycloak.items():
			self.records[frappe_sid] = (MEMBER, created)
			sign_in.remember_keycloak_session(keycloak_sid, frappe_sid)

	def _sign_out(self, frappe_sid):
		"""The device sends `platform_core.api.auth.logout` with its own session cookie."""
		frappe.local.session = self._resume(frappe_sid)
		if not REAL_FRAPPE:
			frappe.session = frappe.local.session
		return sign_out.logout_current_session()

	def _keycloak_logs_out(self, keycloak_sid):
		"""Keycloak ends its session and sends the back-channel logout token without a cookie."""
		frappe.local.session = _Dict(sid="Guest", user="Guest", data=_Dict())
		if not REAL_FRAPPE:
			frappe.session = frappe.local.session
		now = int(time.time())
		token = {
			"iss": ISSUER,
			"aud": SETTINGS.client_id,
			"sub": SUBJECT,
			"sid": keycloak_sid,
			"iat": now,
			"exp": now + 120,
			"jti": f"cc07-{keycloak_sid}",
			"events": {sign_out.LOGOUT_EVENT: {}},
		}
		return sign_out.handle_logout_token(json.dumps(token))

	def test_cc_07_a_second_device_keeps_its_session(self):
		self._sign_in_two_devices()

		answer = self._sign_out(FRAPPE_O1)
		self.assertIn("logout_url", answer)
		self.assertEqual(self._resume(FRAPPE_O2).user, MEMBER)

		# The browser of the first device follows the logout address. Keycloak reports the end of O1.
		closed = self._keycloak_logs_out(KEYCLOAK_O1)

		self.assertEqual(closed, {"closed_sessions": 0})
		# The second device refreshes the page. Its session goes on.
		second = self._resume(FRAPPE_O2)
		self.assertEqual(second.sid, FRAPPE_O2)
		self.assertEqual(second.user, MEMBER)
		self.assertEqual(sign_in.frappe_sids_for(KEYCLOAK_O2), [FRAPPE_O2])

	def test_cc_07_b_old_session_of_first_device_cannot_read(self):
		self._sign_in_two_devices()
		self._sign_out(FRAPPE_O1)

		# The first device sends its old cookie again.
		old = self._resume(FRAPPE_O1)

		self.assertEqual(old.user, "Guest")
		self.assertNotIn(FRAPPE_O1, self.records)
		self.assertEqual(sign_in.frappe_sids_for(KEYCLOAK_O1), [])
		# A later back-channel token for the old Keycloak session cannot bring it back.
		self._keycloak_logs_out(KEYCLOAK_O1)
		self.assertEqual(self._resume(FRAPPE_O1).user, "Guest")

	def test_lost_index_still_falls_back_to_the_subject(self):
		"""Without a local sign-out the old fallback stays: a lost index closes the member's older sessions."""
		self._sign_in_two_devices()
		self.cache.sets.clear()

		closed = self._keycloak_logs_out(KEYCLOAK_O1)

		self.assertEqual(closed, {"closed_sessions": 2})
		self.assertEqual(self.records, {})


if __name__ == "__main__":
	unittest.main()
