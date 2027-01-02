"""Exercise identity HTTP routes with an ephemeral local OIDC issuer."""

import base64
import hashlib
import json
import re
import threading
import time
import unittest
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import frappe
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from identity_anonymization_tests import IdentityAnonymizationTests
from identity_deletion_tests import DELETION_ROUTE, IdentityDeletionTests
from identity_recovery_tests import RECOVERY_RESOURCE, RECOVERY_ROUTE, IdentityRecoveryTests
from identity_service_tests import ACCOUNT_ROUTE, IDENTITY_INVENTORY_ROUTE, ISSUER, IdentityServiceTests
from team_membership_tests import TeamMembershipTests
from test_auth_http import PressHttpClient

from press_tr.api.test___init__ import LogoutAccessTests
from press_tr.api.test_account import AccountAccessTests
from press_tr.api.test_auth import AuthAccessTests
from press_tr.api.test_deletion_history import DeletionHistoryAccessTests
from press_tr.api.test_disk_quota import DiskQuotaAccessTests
from press_tr.api.test_identity import IdentityAccessTests
from press_tr.api.test_maintenance import MaintenanceAccessTests
from press_tr.api.test_ops import OpsAccessTests
from press_tr.api.test_retention import RetentionAccessTests
from press_tr.api.test_site_setup import SiteSetupAccessTests
from press_tr.api.test_support import SupportAccessTests
from press_tr.api.test_support_sla import SupportSlaAccessTests
from press_tr.api.test_team import TeamAccessTests
from press_tr.api.test_tenant_erasure import TenantErasureAccessTests
from press_tr.api.test_trial import TrialAccessTests
from press_tr.mcp.test___init__ import McpAccessTests
from press_tr.test_ecb_rates import EcbRatesAccessTests
from press_tr.test_panel_settings import PanelSettingsAccessTests
from press_tr.test_pricing import PricingAccessTests
from press_tr.test_revenue_schedule import RevenueScheduleAccessTests

KID = uuid4().hex

__all__ = [
	"ACCOUNT_ROUTE",
	"DELETION_ROUTE",
	"IDENTITY_INVENTORY_ROUTE",
	"ISSUER",
	"KID",
	"RECOVERY_RESOURCE",
	"RECOVERY_ROUTE",
	"IdentityHttpTest",
]


class IdentityHttpTest(
	LogoutAccessTests,
	AccountAccessTests,
	AuthAccessTests,
	DeletionHistoryAccessTests,
	EcbRatesAccessTests,
	IdentityAccessTests,
	DiskQuotaAccessTests,
	MaintenanceAccessTests,
	McpAccessTests,
	OpsAccessTests,
	PanelSettingsAccessTests,
	PricingAccessTests,
	RetentionAccessTests,
	RevenueScheduleAccessTests,
	SiteSetupAccessTests,
	SupportAccessTests,
	SupportSlaAccessTests,
	TeamAccessTests,
	TenantErasureAccessTests,
	TrialAccessTests,
	IdentityDeletionTests,
	IdentityRecoveryTests,
	IdentityServiceTests,
	IdentityAnonymizationTests,
	TeamMembershipTests,
	PressHttpClient,
	unittest.TestCase,
):
	token_issuer = ISSUER

	@classmethod
	def setUpClass(cls):
		cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
		jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key()))
		jwk.update(kid=KID, alg="RS256", use="sig")
		jwks = json.dumps({"keys": [jwk]}).encode()

		cls.codes = {}
		cls.service_tokens = {}
		cls.deletion_requests = []
		cls.deletion_delays = {}
		cls.deletion_statuses = {}

		class IssuerHandler(BaseHTTPRequestHandler):
			def do_GET(self):
				if self.path != "/realms/platform/protocol/openid-connect/certs":
					self.send_error(404)
					return
				self.send_json(jwks)

			def do_POST(self):
				body = self.rfile.read(int(self.headers["Content-Length"])).decode()
				if self.path == "/v1/account-deletions":
					token = self.headers.get("Authorization", "").removeprefix("Bearer ")
					if token not in cls.service_tokens:
						self.send_error(403)
						return
					request = json.loads(body)
					cls.deletion_requests.append(request)
					try:
						status = cls.deletion_statuses.get(request["subject"], "accepted")
						self.send_json(
							json.dumps({"status": status}).encode(),
							delay=cls.deletion_delays.get(request["subject"], 0),
						)
					except BrokenPipeError:
						pass  # Press may have stopped waiting for the delayed response.
					return
				if self.path != "/realms/platform/protocol/openid-connect/token":
					self.send_error(404)
					return
				values = parse_qs(body)
				if values.get("grant_type") == ["client_credentials"]:
					expected = base64.b64encode(b"press-service:press-test-fixture").decode()
					if self.headers.get("Authorization") != f"Basic {expected}" or values.get("scope") != [
						"aud-identity-sync"
					]:
						self.send_error(403)
						return
					self.send_json(json.dumps({"access_token": next(iter(cls.service_tokens))}).encode())
					return
				code = values.get("code", [""])[0]
				fixture = cls.codes.pop(code, None)
				verifier = values.get("code_verifier", [""])[0]
				challenge = (
					base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
				)
				if not fixture or fixture[0] != challenge:
					self.send_error(400)
					return
				self.send_json(json.dumps({"id_token": fixture[1]}).encode())

			def send_json(self, body, *, delay=0):
				self.send_response(200)
				self.send_header("Content-Type", "application/json")
				self.send_header("Content-Length", str(len(body)))
				self.end_headers()
				self.wfile.flush()
				if delay:
					time.sleep(delay)
				self.wfile.write(body)

		cls.server = ThreadingHTTPServer(("127.0.0.1", 3205), IssuerHandler)
		worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
		worker.start()
		cls.addClassCleanup(cls.server.server_close)
		cls.addClassCleanup(cls.server.shutdown)

	def token(self, audience="press", authorized_party="identity-sync", **claims):
		fields = {
			"iss": ISSUER,
			"sub": "service-account",
			"aud": audience,
			"azp": authorized_party,
			"iat": int(time.time()),
			"exp": int(time.time()) + 120,
		}
		return jwt.encode(
			{name: value for name, value in (fields | claims).items() if value is not None},
			self.key,
			algorithm="RS256",
			headers={"kid": KID},
		)

	def call(self, method, body, token=None, extra_headers=None):
		headers = {"Content-Type": "application/json", **(extra_headers or {})}
		if token:
			headers["Authorization"] = f"Bearer {token}"
		status, _headers, response = self.exchange(
			"POST", f"/api/method/press_tr.api.identity.{method}", headers, json.dumps(body)
		)
		return status, json.loads(response) if response.startswith(b"{") else response.decode()

	def test_press_guest_post_respects_frappe_request_body_limit(self):
		path = "/api/method/press_tr.api.auth.get_login_url"
		headers = {"Content-Type": "application/json"}
		body = b"{}".ljust(32768)
		self.assertEqual(self.exchange("POST", path, headers, body)[0], 200)
		self.assertEqual(self.exchange("POST", path, headers, body + b" ")[0], 413)

	def test_press_website_user_cannot_open_frappe_desk(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		self.assertEqual(self.exchange("GET", ACCOUNT_ROUTE, session)[0], 200)

		status, headers, _body = self.exchange("GET", "/app", session)
		self.assertIn(status, {301, 302, 307, 308})
		self.assertEqual(urlsplit(headers["Location"]).path, "/desk")
		for path in ("/desk", "/desk/build"):
			with self.subTest(path=path):
				self.assertEqual(self.exchange("GET", path, session)[0], 403)

	def test_signed_in_user_cannot_call_local_login_or_team_invitation(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, payload = self.exchange("GET", ACCOUNT_ROUTE, session)
		self.assertEqual(status, 200)
		team = json.loads(payload)["message"]["team"]["name"]
		self.assertEqual(
			self.exchange("GET", "/api/method/press.api.account.send_login_link", session)[0], 403
		)
		arguments = urlencode({"dt": "Team", "dn": team, "method": "invite_team_member"})
		status, _headers, _body = self.exchange(
			"GET", f"/api/method/press.api.client.run_doc_method?{arguments}", session
		)
		self.assertEqual(status, 403)

	def start_login(self):
		status, headers, payload = self.exchange("POST", "/api/method/press_tr.api.auth.get_login_url")
		self.assertEqual(status, 200)
		query = parse_qs(urlsplit(json.loads(payload)["message"]["url"]).query)
		cookies = SimpleCookie()
		for header in headers.get_all("Set-Cookie"):
			cookies.load(header)
		browser = cookies["press_tr_login"].value
		return query, {"Cookie": f"press_tr_login={browser}"}

	def sign_in(
		self,
		subject,
		email,
		keycloak_sid,
		expected_status=302,
		*,
		other_browser=None,
		location="/dashboard",
		**overrides,
	):
		query, state_cookie = self.start_login()
		state, nonce, challenge = (query[key][0] for key in ("state", "nonce", "code_challenge"))
		code = uuid4().hex
		self.codes[code] = (
			challenge,
			self.token(
				authorized_party="press",
				**{
					"sub": subject,
					"email": email,
					"email_verified": True,
					"sid": keycloak_sid,
					"nonce": nonce,
					**overrides,
				},
			),
		)
		callback = "/api/method/press_tr.api.auth.keycloak_callback?" + urlencode(
			{"state": state, "code": code}
		)
		if other_browser is not None:
			self.assertNotEqual(state_cookie, other_browser)
			status, _headers, _body = self.exchange("GET", callback, other_browser)
			self.assertEqual(status, 403)
			self.assertIn(code, self.codes)
		status, headers, _body = self.exchange("GET", callback, state_cookie)
		self.assertEqual(status, expected_status)
		if expected_status != 302:
			return None
		self.assertEqual(headers["Location"], location)
		cookies = SimpleCookie()
		for value in headers.get_all("Set-Cookie"):
			cookies.load(value)
		sid = cookies["sid"].value
		self.assertNotEqual(sid, "Guest")
		status, _headers, _body = self.exchange("GET", callback, state_cookie)
		self.assertEqual(status, 403)

		return {"Cookie": f"sid={sid}"}

	def owned_teams(self, email):
		frappe.init("press.localhost")
		frappe.connect()
		try:
			return frappe.get_all("Team", {"user": email}, pluck="name")
		finally:
			frappe.destroy()

	def test_trial_owner_gets_one_team_in_either_order(self):
		# G-79 (PO decision): identity-sync sets up the team. The sign-in callback adds a personal
		# team only as a fallback. ensure_team takes over that team, so the owner has one team.
		token = self.token()
		for order in ("callback first", "identity-sync first"):
			with self.subTest(order=order):
				subject = uuid4().hex
				email = f"{subject}@example.test"
				body = {
					"issuer": ISSUER,
					"subject": subject,
					"email": email,
					"organization_id": uuid4().hex,
					"organization_name": f"t-{subject}",
					"email_verified": True,
				}
				if order == "callback first":
					self.sign_in(subject, email, uuid4().hex)
					self.assertEqual(len(self.owned_teams(email)), 1)
				status, reply = self.call("ensure_team", body, token)
				self.assertEqual(status, 200)
				team = reply["message"]["team"]
				if order != "callback first":
					self.sign_in(subject, email, uuid4().hex)
				self.assertEqual(self.owned_teams(email), [team])
				self.assertEqual(self.call("ensure_team", body, token)[1]["message"]["team"], team)

	def test_pending_trial_returns_to_the_trial_start_page(self):
		# G-79: after the first sign-in an open trial request leads to /trial/baslat/.
		subject = uuid4().hex
		email = f"{subject}@example.test"
		frappe.init("press.localhost")
		frappe.connect()
		try:
			from press_tr.press_identity.trial_signup import email_digest

			product = frappe.db.get_value("Product Trial", {}, "name")
			if not product or not frappe.conf.press_trial_signup_hmac_key:
				self.skipTest("The test site has no Product Trial or no trial key.")
			frappe.get_doc(
				{
					"doctype": "PTR Trial Signup",
					"email_digest": email_digest(email),
					"product": product,
					"status": "Pending",
					"expires_at": frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=1),
				}
			).insert(ignore_permissions=True)
			frappe.db.commit()
		finally:
			frappe.destroy()
		self.sign_in(subject, email, uuid4().hex, location="/trial/baslat/")

	def customer_headers(self):
		"""Sign a new customer in. Return the session cookie, the CSRF token and the JSON content type."""
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		return {**session, "X-Frappe-CSRF-Token": csrf, "Content-Type": "application/json"}

	def test_callback_validates_nonce_and_audience(self):
		for claims in ({"nonce": "wrong"}, {"audience": "wrong"}):
			subject = uuid4().hex
			self.sign_in(subject, f"{subject}@example.test", uuid4().hex, 403, **claims)

	def post_logout(self, token, prefix="/api/method/"):
		return self.exchange(
			"POST",
			prefix + "press_tr.api.keycloak_backchannel_logout",
			{"Content-Type": "application/x-www-form-urlencoded"},
			urlencode({"logout_token": token}),
		)[0]

	def test_logout_token_requires_events_and_accepts_both_selectors(self):
		event = {"http://schemas.openid.net/event/backchannel-logout": {}}
		subject, keycloak_sid = uuid4().hex, uuid4().hex
		common = {"sub": subject, "sid": keycloak_sid}
		with_nonce = self.token(
			authorized_party="press", **common, events=event, nonce="unexpected", jti=uuid4().hex
		)
		without_events = self.token(authorized_party="press", **common, jti=uuid4().hex)
		self.assertEqual(self.post_logout(with_nonce), 403)
		self.assertEqual(self.post_logout(without_events), 403)
		for claims in ({"sid": keycloak_sid, "sub": None}, {"sub": subject}):
			session = self.sign_in(subject, f"{subject}@example.test", keycloak_sid)
			token = self.token(authorized_party="press", **claims, events=event, jti=uuid4().hex)
			self.assertEqual(self.post_logout(token), 200)
			self.assertIn(self.exchange("GET", ACCOUNT_ROUTE, session)[0], {401, 403})

	def test_only_rejected_logout_tokens_reach_rate_limit(self):
		subject, sid = uuid4().hex, uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", sid)
		valid = self.token(
			authorized_party="press",
			sub=None,
			sid=sid,
			jti=uuid4().hex,
			events={"http://schemas.openid.net/event/backchannel-logout": {}},
		)
		for _iteration in range(120):
			self.assertEqual(self.post_logout("invalid-fixture"), 403)
		self.assertEqual(self.post_logout("invalid-fixture", "/api/v2/method/"), 429)
		# Seed the old shared ceiling without sending 1,200 requests.
		frappe.init("press.localhost")
		frappe.connect()
		try:
			limit_key = (
				frappe.cache.make_key(f"rl:press_tr.api.keycloak_backchannel_logout:{self.request_ip}")
				+ b":60"
			)
			frappe.cache.setex(limit_key, 60, 1200)
			self.assertEqual(self.post_logout(valid, "/api/v2/method/"), 200)
			self.assertEqual(int(frappe.cache.get(limit_key)), 1200)
			self.assertEqual(self.exchange("GET", ACCOUNT_ROUTE, session)[0], 403)
		finally:
			frappe.cache.delete(limit_key)
			frappe.destroy()
		self.assertEqual(self.request("POST", "/api/v2/method/press_tr.api.auth.get_login_url")[0], 200)

	def test_callback_and_backchannel_logout(self):
		subject = uuid4().hex
		keycloak_sid = uuid4().hex
		session_cookie = self.sign_in(subject, f"{subject}@example.test", keycloak_sid)
		status, _headers, _body = self.exchange("GET", ACCOUNT_ROUTE, session_cookie)
		self.assertEqual(status, 200)

		token = self.token(
			authorized_party="press",
			sub=subject,
			sid=keycloak_sid,
			jti=uuid4().hex,
			events={"http://schemas.openid.net/event/backchannel-logout": {}},
		)
		for _iteration in range(2):
			status, _headers, _body = self.exchange(
				"POST",
				"/api/method/press_tr.api.keycloak_backchannel_logout",
				{"Content-Type": "application/x-www-form-urlencoded"},
				urlencode({"logout_token": token}),
			)
			self.assertEqual(status, 200)

		status, _headers, _body = self.exchange("GET", ACCOUNT_ROUTE, session_cookie)
		self.assertIn(status, {401, 403})
