# SPDX-License-Identifier: MIT
"""The “Identity” section (decision 0046): the site asks the identity service in the person's own name.

The service and Keycloak are fake. No test opens a connection.
"""

import base64
import json
import time
from typing import ClassVar
from unittest.mock import patch

import frappe
import requests
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity import console, console_address, keycloak_session, provider_setup, step_up
from platform_core.identity.tests import helpers as h
from platform_core.session_storage import stored_sid

SERVICE = "https://console.identity.example.test"
API = "/api/method/platform_core.api.identity_console."
APP = "idpass-" + "a" * 32
FOREIGN = "idpass-" + "b" * 32
REFRESH = "refresh-token-one"


def access_token(sub="sub-ayse", aud="identity-console", nonce="1"):
	claims = base64.urlsafe_b64encode(json.dumps({"sub": sub, "aud": aud, "n": nonce}).encode()).decode()
	return f"header.{claims.rstrip('=')}.signature"


class FakeResponse:
	def __init__(self, status_code, body):
		self.status_code = status_code
		self.body = body

	def json(self):
		return self.body


class FakeKeycloak:
	"""Rotates the refresh token on every grant and refuses a used one, like the realm."""

	def __init__(self, aud="identity-console", status=200):
		self.valid = REFRESH
		self.aud = aud
		self.status = status
		self.grants = 0

	def __call__(self, url, **kwargs):
		if url.endswith("/introspect"):
			return FakeResponse(
				200, {"active": kwargs["data"]["token"] == self.valid, "exp": int(time.time()) + 3000}
			)
		self.grants += 1
		if self.status != 200 or kwargs["data"]["refresh_token"] != self.valid:
			return FakeResponse(self.status if self.status != 200 else 400, {"error": "invalid_grant"})
		self.valid = f"refresh-token-{self.grants + 1}"
		return FakeResponse(
			200,
			{
				"refresh_token": self.valid,
				"access_token": access_token(aud=self.aud, nonce=str(self.grants)),
				"expires_in": 300,
			},
		)


class FakeService:
	"""Knows the person from the token only and keeps two organizations apart."""

	members: ClassVar = {"sub-ayse": "ORG-A", "sub-mehmet": "ORG-B"}
	apps: ClassVar = {APP: ("ORG-A", "Portal"), FOREIGN: ("ORG-B", "Secret app")}

	def __init__(self, answer=None):
		self.answer = answer
		self.calls = []

	def __call__(self, method, url, values, token):
		self.calls.append((method, url, dict(values), token))
		if isinstance(self.answer, Exception):
			raise self.answer
		if self.answer is not None:
			return self.answer
		part = token.split(".")[1]
		sub = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["sub"]
		own = self.members[sub]
		target = values.get("organization") or self.apps.get(values.get("client_id"), (own,))[0]
		if target != own:
			return 403, {"exc_type": "PermissionError"}
		name = url.rsplit("idpass_cloud.", 1)[1]
		client_id = values.get("client_id")
		return 200, {
			"message": {
				"console.organizations": {
					"organizations": [
						{"organization": own, "organization_name": "Örnek A", "can_manage": True, "x": 1}
					],
					"invitation_path": "/invitations",
				},
				"organizations.create_organization": {
					"name": "ORG-NEW",
					"created": True,
					"organization_name": values.get("organization_name"),
				},
				"console.applications": {
					"organizations": [
						{
							"organization": own,
							"applications": [
								{"client_id": c, "application_name": n, "environment": "test"}
								for c, (o, n) in self.apps.items()
								if o == own
							],
						}
					]
				},
				"applications.application": {
					"organization": own,
					"client_id": client_id,
					"application_name": "Portal",
					"environment": "test",
					"public_client": True,
					"redirect_uris": ["https://app.example.test/back"],
				},
				"applications.register": {
					"organization": own,
					"client_id": APP,
					"application_name": values.get("application_name"),
					"environment": "test",
				},
				"callbacks.add": {
					"client_id": client_id,
					"redirect_uri": values.get("redirect_uri"),
					"status": "added",
				},
				"team.invitations": {
					"client_id": client_id,
					"invitations": [{"email": "dev@example.test", "status": "Invited"}],
				},
				"team.invite": {"client_id": client_id, "email": values.get("email"), "status": "Invited"},
				"usage.summary": {
					"organization": own,
					"month": "2026-12",
					"active_users": 3,
					"free_limit": 100,
					"free_remaining": 97,
				},
			}[name]
		}


class ConsoleCase(FrappeAPITestCase):
	overrides: ClassVar = {"identity_console_url": SERVICE}

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings = h.SiteSettings(cls.overrides).__enter__()
		cls.addClassCleanup(cls.settings.__exit__, None, None, None)
		provider_setup.ensure_social_login_key()
		for user in (h.AYSE, h.MEHMET):
			h.ensure_user(user)
			frappe.get_doc("User", user).add_roles("Tenant Admin")
		h.refresh()
		patcher = h.jwks_patch()
		patcher.start()
		cls.addClassCleanup(patcher.stop)

	@classmethod
	def tearDownClass(cls):
		for user in (h.AYSE, h.MEHMET):
			frappe.get_doc("User", user).remove_roles("Tenant Admin")
		h.clear_links()
		super().tearDownClass()

	def setUp(self):
		super().setUp()
		h.clear_links()
		self.client = h.new_client()
		self.keycloak = FakeKeycloak()
		self.service = FakeService()
		for target, name, side_effect in (
			(requests, "post", lambda *a, **k: self.keycloak(*a, **k)),
			(console, "_send", lambda *a: self.service(*a)),
		):
			patcher = patch.object(target, name, side_effect=side_effect)
			patcher.start()
			self.addCleanup(patcher.stop)

	def sign_in(self):
		# A “Tenant Admin” signs in at the admin level (G-163).
		_response, query = h.start_login(self.client)
		self.scope = query["scope"]
		userinfo = h.userinfo("sub-ayse", h.AYSE)
		token = h.id_token(query, userinfo, acr="admin")
		with h.fake_exchange(token, refresh_token=REFRESH):
			response = h.request(
				self.client.get, h.CALLBACK, query_string={"code": "test-code", "state": query["state"]}
			)
		self.assertEqual(response.status_code, 302, response.data[:300])
		self.csrf = h.request(self.client.get, "/api/method/platform_core.api.auth.get_csrf_token").json[
			"message"
		]
		if isinstance(self.csrf, dict):
			self.csrf = self.csrf["csrf_token"]

	def get(self, name, **values):
		return h.request(self.client.get, API + name, query_string=values)

	def post(self, name, csrf=True, **values):
		headers = {"X-Frappe-CSRF-Token": self.csrf} if csrf else {}
		return h.request(self.client.post, API + name, json=values, headers=headers)


class TestIdentityConsole(ConsoleCase):
	def test_reads_and_writes_go_out_with_the_persons_own_token(self):
		self.sign_in()
		self.assertEqual(self.scope, "openid aud-identity-console")
		reply = self.get("list_organizations")
		self.assertEqual(reply.status_code, 200, reply.data[:300])
		self.assertEqual(
			reply.json["message"],
			{
				"account_ready": True,
				"service_url": SERVICE,
				"invitation_url": SERVICE + "/invitations",
				"organizations": [
					{"organization": "ORG-A", "organization_name": "Örnek A", "can_manage": True}
				],
			},
		)
		self.assertIn("no-store", reply.headers["Cache-Control"])
		apps = self.get("list_applications", organization="ORG-A").json["message"]["applications"]
		self.assertEqual([row["client_id"] for row in apps], [APP])
		self.assertEqual(
			self.get("get_application", client_id=APP).json["message"]["redirect_uris"],
			["https://app.example.test/back"],
		)
		self.assertEqual(self.get("get_usage", organization="ORG-A").json["message"]["active_users"], 3)
		self.assertEqual(len(self.get("list_invitations", client_id=APP).json["message"]["invitations"]), 1)
		for name, values in {
			"create_organization": {"organization_name": "Yeni"},
			"register_application": {
				"organization": "ORG-A",
				"application_name": "Mobil",
				"environment": "test",
			},
			"add_return_address": {"client_id": APP, "redirect_uri": "https://app.example.test/two"},
			"invite_member": {"client_id": APP, "email": "dev@example.test"},
		}.items():
			reply = self.post(name, **values)
			self.assertEqual(reply.status_code, 200, (name, reply.data[:300]))
		self.assertTrue(
			all(call[1].startswith(SERVICE + "/api/method/idpass_cloud.") for call in self.service.calls)
		)
		# One grant serves all nine calls. The rotated refresh token keeps the session open.
		self.assertEqual(self.keycloak.grants, 1)
		self.assertEqual(h.logged_user(self.client), h.AYSE)

	def test_another_organization_is_refused_in_every_operation(self):
		self.sign_in()
		calls = [
			self.get("list_applications", organization="ORG-B"),
			self.get("get_usage", organization="ORG-B"),
			self.get("get_application", client_id=FOREIGN),
			self.get("list_invitations", client_id=FOREIGN),
			self.post("add_return_address", client_id=FOREIGN, redirect_uri="https://evil.test/x"),
			self.post("invite_member", client_id=FOREIGN, email="evil@example.test"),
			self.post("register_application", organization="ORG-B", application_name="X", environment="test"),
		]
		for reply in calls:
			self.assertEqual(reply.status_code, 403, reply.data[:200])
			self.assertNotIn(b"Secret app", reply.data)

	def test_a_reply_about_another_record_is_not_shown(self):
		self.sign_in()
		self.service = FakeService(
			(200, {"message": {"organizations": [{"organization": "ORG-B", "applications": []}]}})
		)
		self.assertEqual(self.get("list_applications", organization="ORG-A").status_code, 503)

	def test_the_browser_never_gets_a_token(self):
		self.sign_in()
		reply = self.get("list_organizations")
		token = self.service.calls[0][3]
		self.assertNotIn(token.encode(), reply.data)
		self.assertNotIn(token, str(reply.headers))
		sid = self.client.get_cookie("sid", frappe.local.site).value
		raw = frappe.cache.get_value(keycloak_session._access_key(sid), use_local_cache=False)
		self.assertNotIn(token, raw)
		h.request(
			self.client.post,
			"/api/method/platform_core.api.auth.logout",
			headers={"X-Frappe-CSRF-Token": self.csrf},
		)
		self.assertIsNone(frappe.cache.get_value(keycloak_session._access_key(sid), use_local_cache=False))

	def test_guest_member_missing_csrf_and_extra_fields_reach_no_service(self):
		self.assertIn(self.get("list_organizations").status_code, (401, 403))
		self.sign_in()
		self.assertEqual(
			self.post("invite_member", csrf=False, client_id=APP, email="a@example.test").status_code, 400
		)
		self.assertEqual(self.get("list_organizations", user=h.MEHMET).status_code, 400)
		self.assertEqual(self.get("get_application", client_id="../x").status_code, 400)
		frappe.get_doc("User", h.AYSE).remove_roles("Tenant Admin")
		frappe.db.commit()  # nosemgrep
		try:
			# Losing the role closed the session. The new session of a plain member is still refused.
			self.client = h.new_client()
			self.sign_in()
			self.assertEqual(self.get("list_organizations").status_code, 403)
		finally:
			frappe.get_doc("User", h.AYSE).add_roles("Tenant Admin")
			frappe.db.commit()  # nosemgrep
		self.assertEqual(self.service.calls, [])

	def test_answers_of_the_service_become_clear_states(self):
		self.sign_in()
		for answer, status, exc_type in (
			((403, {"exc_type": "PermissionError"}), 403, "IdentityConsoleForbidden"),
			((403, {"idpass_error": "account_missing"}), 409, "IdentityConsoleNoAccount"),
			((409, None), 409, "IdentityConsoleConflict"),
			((417, None), 400, "InvalidInput"),
			((500, None), 503, "IdentityServiceUnavailable"),
			((302, None), 503, "IdentityServiceUnavailable"),
			((200, {"message": {}}), 503, "IdentityServiceUnavailable"),
			(OSError("down"), 503, "IdentityServiceUnavailable"),
			((401, None), 409, "IdentityConsoleSignInAgain"),
		):
			with self.subTest(answer=str(answer)):
				self.service = FakeService(answer)
				reply = self.get("get_usage", organization="ORG-A")
				self.assertEqual((reply.status_code, reply.json["exc_type"]), (status, exc_type))
		self.service = FakeService((403, {"idpass_error": "account_missing"}))
		self.assertEqual(
			self.get("list_organizations").json["message"],
			{"account_ready": False, "service_url": SERVICE, "invitation_url": None, "organizations": []},
		)

	def test_a_refused_invitation_keeps_its_reason(self):
		self.sign_in()
		for status, reason, expected, exc_type in (
			(503, "invitation_mail_failed", 503, "IdentityConsoleMailFailed"),
			(429, "invitation_sender_limit", 429, "IdentityConsoleSenderLimit"),
			(429, "invitation_person_limit", 429, "IdentityConsolePersonLimit"),
			(417, "invitation_mail_refused", 400, "IdentityConsoleMailRefused"),
			(417, "application_disabled", 400, "IdentityConsoleApplicationDisabled"),
			(417, "something_new", 400, "InvalidInput"),
			(503, ["invitation_mail_failed"], 503, "IdentityServiceUnavailable"),
		):
			with self.subTest(reason=str(reason)):
				self.service = FakeService((status, {"idpass_error": reason}))
				reply = self.post("invite_member", client_id=APP, email="dev@example.test")
				self.assertEqual((reply.status_code, reply.json["exc_type"]), (expected, exc_type))
				# The word belongs to an invitation only.
				reply = self.get("get_application", client_id=APP)
				self.assertIn(reply.json["exc_type"], ("InvalidInput", "IdentityServiceUnavailable"))

	def test_the_reply_says_if_an_email_is_on_its_way(self):
		self.sign_in()
		for sent, expected in ((True, True), (False, False), (None, None), ("yes", None)):
			with self.subTest(sent=sent):
				message = {
					"client_id": APP,
					"email": "dev@example.test",
					"status": "Invited",
					"email_queued": sent,
				}
				self.service = FakeService((200, {"message": message}))
				reply = self.post("invite_member", client_id=APP, email="dev@example.test")
				self.assertIs(reply.json["message"]["email_queued"], expected)
		row = {"email": "dev@example.test", "status": "Invited"}
		self.service = FakeService(
			(200, {"message": {"client_id": APP, "invitations": [row, {**row, "email_failed": True}]}})
		)
		rows = self.get("list_invitations", client_id=APP).json["message"]["invitations"]
		self.assertEqual([entry["email_failed"] for entry in rows], [False, True])

	def test_the_page_for_accepting_stays_on_the_service_of_the_site_setting(self):
		self.sign_in()
		for path, expected in (
			("/invitations", SERVICE + "/invitations"),
			("/team/invitations", SERVICE + "/team/invitations"),
			# An older service sends no path.
			(None, None),
			("//evil.test", None),
			("@evil.test/x", None),
			(".evil.test/x", None),
			("/x?next=https://evil.test", None),
			("/../x", None),
			("/x\n", None),
			(["/x"], None),
			("/" + "x" * 2048, None),
		):
			with self.subTest(path=path):
				message = {"organizations": []} | ({} if path is None else {"invitation_path": path})
				self.service = FakeService((200, {"message": message}))
				reply = self.get("list_organizations").json["message"]
				self.assertEqual(reply["invitation_url"], expected)

	def test_a_session_without_the_audience_signs_in_again(self):
		self.sign_in()
		self.keycloak.aud = "account"
		self.assertEqual(self.get("list_organizations").json["exc_type"], "IdentityConsoleSignInAgain")
		self.assertEqual(self.service.calls, [])

	def test_redirects_and_invitations_need_a_fresh_sign_in(self):
		self.sign_in()
		with patch.object(step_up, "time") as clock:
			clock.time.return_value = time.time() + 400
			for name, values in (
				("add_return_address", {"redirect_uri": "https://app.example.test/new"}),
				("invite_member", {"email": "dev@example.test"}),
			):
				with self.subTest(name):
					reply = self.post(name, client_id=APP, **values)
					self.assertEqual(reply.status_code, 403)
					self.assertEqual(reply.json["error"], "reauthentication_required")
					self.assertIn("prompt=login", reply.json["reauthentication_url"])
			self.assertEqual(self.get("list_applications", organization="ORG-A").status_code, 200)
		self.assertEqual({call[0] for call in self.service.calls}, {"GET"})

	def test_a_token_that_arrives_after_sign_out_is_not_kept(self):
		self.sign_in()
		sid = self.client.get_cookie("sid", frappe.local.site).value

		def sign_out_wins(*args, **kwargs):
			keycloak_session.forget(sid)
			return self.keycloak(*args, **kwargs)

		stored = {keycloak_session.SESSION_TOKEN_FIELD: keycloak_session.encrypt_token(REFRESH)}
		with (
			patch.object(requests, "post", side_effect=sign_out_wins),
			self.assertRaises(keycloak_session.AccessTokenError),
		):
			keycloak_session.access_token(sid, stored)
		for prefix in (keycloak_session.ACCESS_PREFIX, keycloak_session.TOKEN_PREFIX):
			self.assertIsNone(frappe.cache.get_value(f"{prefix}:{stored_sid(sid)}", use_local_cache=False))

	def test_a_sign_out_during_the_write_leaves_nothing_behind(self):
		self.sign_in()
		sid = self.client.get_cookie("sid", frappe.local.site).value
		with patch.object(keycloak_session, "_is_closed", side_effect=[False, True]):
			self.assertFalse(keycloak_session._store_token(sid, "late-token"))
		self.assertIsNone(frappe.cache.get_value(keycloak_session._token_key(sid), use_local_cache=False))
		self.assertIsNone(frappe.cache.hget("session", stored_sid(sid)))

	def test_a_close_by_the_stored_session_id_leaves_no_token(self):
		"""Back-channel sign-out and account deletion know only the stored id, a hash in newer Frappe versions."""
		stored = {keycloak_session.SESSION_TOKEN_FIELD: keycloak_session.encrypt_token(REFRESH)}
		with patch("frappe.sessions.hash_sid", lambda sid: f"stored-{sid}", create=True):
			keycloak_session.access_token("TEST-ONLY-raw", stored)
			keys = [
				f"{prefix}:stored-TEST-ONLY-raw"
				for prefix in (keycloak_session.ACCESS_PREFIX, keycloak_session.TOKEN_PREFIX)
			]
			for key in keys:
				self.assertTrue(frappe.cache.get_value(key, use_local_cache=False), key)
				self.assertIsNone(frappe.cache.get_value(key.replace("stored-", ""), use_local_cache=False))
			frappe.cache.hset("session", "stored-TEST-ONLY-raw", {"user": h.AYSE})
			keycloak_session.forget("stored-TEST-ONLY-raw", stored=True)
			for key in keys:
				self.assertIsNone(frappe.cache.get_value(key, use_local_cache=False), key)
			self.assertIsNone(frappe.cache.hget("session", "stored-TEST-ONLY-raw"))
			# A renewal that was in flight during the close stores nothing.
			self.assertFalse(keycloak_session._store_token("TEST-ONLY-raw", "late-token"))
			self.assertIsNone(frappe.cache.get_value(keys[1], use_local_cache=False))

	def test_a_slow_request_does_not_remove_the_lock_of_the_next_one(self):
		first = keycloak_session._take_lock("TEST-ONLY-sid")
		self.assertIsNone(keycloak_session._take_lock("TEST-ONLY-sid"))
		frappe.cache.delete(keycloak_session._lock_key("TEST-ONLY-sid"))
		second = keycloak_session._take_lock("TEST-ONLY-sid")
		self.addCleanup(keycloak_session._release_lock, "TEST-ONLY-sid", second)
		keycloak_session._release_lock("TEST-ONLY-sid", first)
		self.assertTrue(frappe.cache.get(keycloak_session._lock_key("TEST-ONLY-sid")))

	def test_a_renewal_that_is_still_running_does_not_end_the_session(self):
		self.sign_in()
		sid = self.client.get_cookie("sid", frappe.local.site).value
		stored = {
			keycloak_session.SESSION_TOKEN_FIELD: keycloak_session.encrypt_token("used-token"),
			keycloak_session.SESSION_CHECKED_FIELD: int(time.time()),
			"keycloak_sub": "sub-ayse",
		}
		keycloak_session.forget(sid)
		owner = keycloak_session._take_lock(sid)
		self.addCleanup(keycloak_session._release_lock, sid, owner)
		with patch.object(keycloak_session, "RENEWAL_WAIT_SECONDS", 0):
			self.assertTrue(keycloak_session.ensure_active(sid, stored))

	def test_a_renewal_never_sends_a_token_that_was_already_used(self):
		self.sign_in()
		sid = self.client.get_cookie("sid", frappe.local.site).value
		stored = {keycloak_session.SESSION_TOKEN_FIELD: keycloak_session.encrypt_token(REFRESH)}
		keycloak_session.access_token(sid, stored)
		self.assertEqual(self.keycloak.grants, 1)
		# This request read the first token before the rotation above.
		now = int(time.time())
		keycloak_session._renew_if_expiring(sid, stored, REFRESH, {"exp": now + 60}, now)
		self.assertEqual(self.keycloak.grants, 1)
		self.assertFalse(frappe.cache.get(keycloak_session._lock_key(sid)))

	def test_a_refused_grant_signs_in_again(self):
		self.sign_in()
		self.keycloak.status = 400
		self.assertEqual(self.get("list_organizations").json["exc_type"], "IdentityConsoleSignInAgain")

	def test_a_waiting_request_takes_the_token_of_the_first_one(self):
		self.sign_in()
		sid = self.client.get_cookie("sid", frappe.local.site).value
		frappe.cache.set(keycloak_session._lock_key(sid), 1, ex=5)
		ready = keycloak_session.encrypt_token(access_token())

		def first_request_finishes(_seconds):
			frappe.cache.set_value(keycloak_session._access_key(sid), ready, expires_in_sec=60)

		with patch.object(keycloak_session.time, "sleep", side_effect=first_request_finishes):
			self.assertEqual(keycloak_session.access_token(sid, {}), access_token())
		self.assertEqual(self.keycloak.grants, 0)


class TestIdentityConsoleClosed(ConsoleCase):
	overrides: ClassVar = {}

	def test_without_the_address_the_section_is_closed_and_sign_in_is_unchanged(self):
		self.sign_in()
		self.assertEqual(self.scope, "openid")
		reply = self.get("list_organizations")
		self.assertEqual((reply.status_code, reply.json["exc_type"]), (503, "IdentityConsoleNotConfigured"))
		self.assertEqual((self.service.calls, self.keycloak.grants), ([], 0))

	def test_a_broken_address_stays_closed(self):
		for console_url in (
			"http://console.example.test",
			"https://user@console.example.test",
			"https://console.example.test/path",
			"https://console.example.test?x=1",
			"https://",
			" https://console.example.test",
			1,
		):
			with (
				self.subTest(console_url),
				patch.dict(frappe.local.conf, {"identity_console_url": console_url}),
			):
				self.assertIsNone(console_address.service_url())


class TestIdentityConsoleOtherProvider(ConsoleCase):
	def test_another_provider_has_no_identity_section(self):
		self.sign_in()
		with patch.object(console.site_settings, "other_issuer", return_value="https://login.other.test"):
			with patch.object(keycloak_session, "ensure_active", return_value=True):
				self.assertEqual(self.get("list_organizations").status_code, 503)
		self.assertEqual((self.service.calls, self.keycloak.grants), ([], 0))
		with patch.object(console.site_settings, "other_issuer", return_value="https://login.other.test"):
			self.assertEqual(console_address.sign_in_scopes(), ())
