# SPDX-License-Identifier: AGPL-3.0
"""Account deletion and step-up reauthentication HTTP tests."""

import json
import re
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from identity_service_tests import ACCOUNT_ROUTE, ISSUER
from test_account_deletion_white_label import page_problems

DELETION_ROUTE = "/api/method/press_tr.api.account.request_deletion"


class IdentityDeletionTests:
	def test_account_deletion_requires_reauthentication(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, response_headers, payload = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertIn("no-store", response_headers["Cache-Control"])
		self.assertEqual(page_problems(payload.decode("utf-8")), [])
		self.assertEqual(self.exchange("GET", "/account-deletion")[0], 403)
		self.assertEqual(self.exchange("POST", DELETION_ROUTE, body='{"confirm": true}')[0], 403)
		self.assertIn(b"cannot be undone", payload)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', payload).group(1).decode()
		headers = {**session, "X-CSRF-Token": csrf, "Content-Type": "application/json"}
		self.assertIn(
			self.exchange(
				"POST",
				DELETION_ROUTE,
				{**session, "Content-Type": "application/json"},
				json.dumps({"confirm": False, "csrf_token": csrf}),
			)[0],
			{400, 403},
		)
		self.assertIn(
			self.exchange(
				"POST",
				DELETION_ROUTE,
				{**session, "X-CSRF-Token": "wrong", "Content-Type": "application/json"},
				json.dumps({"confirm": False, "csrf_token": csrf}),
			)[0],
			{400, 403},
		)
		self.assertEqual(
			self.exchange("POST", DELETION_ROUTE, headers, json.dumps({"confirm": True, "csrf_token": csrf}))[
				0
			],
			403,
		)
		self.assertEqual(
			self.exchange(
				"POST", DELETION_ROUTE, headers, json.dumps({"confirm": "false", "csrf_token": csrf})
			)[0],
			403,
		)
		status, _headers, payload = self.exchange(
			"POST", DELETION_ROUTE, headers, json.dumps({"confirm": False, "csrf_token": csrf})
		)
		self.assertEqual(status, 200)
		query = parse_qs(urlsplit(json.loads(payload)["message"]["url"]).query)
		self.assertEqual(query["prompt"], ["login"])
		self.assertEqual(query["max_age"], ["0"])
		self.assertEqual(query["code_challenge_method"], ["S256"])

	def reauthenticate_deletion(self):
		subject = uuid4().hex
		email = f"{subject}@example.test"
		session = self.sign_in(subject, email, uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertEqual(page_problems(page.decode("utf-8")), [])
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-CSRF-Token": csrf, "Content-Type": "application/json"}
		self.assertIn(self.exchange("POST", DELETION_ROUTE, session, '{"confirm": true}')[0], {400, 403})
		status, response_headers, payload = self.exchange(
			"POST", DELETION_ROUTE, headers, json.dumps({"confirm": False, "csrf_token": csrf})
		)
		self.assertEqual(status, 200)
		query = parse_qs(urlsplit(json.loads(payload)["message"]["url"]).query)
		cookies = SimpleCookie()
		for cookie in response_headers.get_all("Set-Cookie"):
			cookies.load(cookie)
		callback_session = {
			"Cookie": f"{session['Cookie']}; press_tr_login={cookies['press_tr_login'].value}"
		}
		auth_time = int(time.time())
		code = uuid4().hex
		self.codes[code] = (
			query["code_challenge"][0],
			self.token(
				authorized_party="press",
				sub=subject,
				email=email,
				sid=uuid4().hex,
				nonce=query["nonce"][0],
				auth_time=auth_time,
			),
		)
		callback = "/api/method/press_tr.api.auth.keycloak_callback?" + urlencode(
			{"state": query["state"][0], "code": code}
		)
		status, result_headers, payload = self.exchange("GET", callback, callback_session)
		self.assertEqual(status, 302)
		self.assertEqual(result_headers["Location"], "/account-deletion")
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertEqual(page_problems(page.decode("utf-8")), [])
		self.assertIn(b"Confirm account deletion", page)

		service_token = self.token(audience="identity-sync", authorized_party="press-service")
		self.service_tokens[service_token] = True
		return subject, session, headers, auth_time, csrf

	def test_account_deletion_waits_for_slow_service_and_sends_only_verified_identity(self):
		subject, _session, headers, auth_time, csrf = self.reauthenticate_deletion()
		self.deletion_delays[subject] = 11
		confirm_body = json.dumps({"confirm": True, "csrf_token": csrf})
		status, _headers, payload = self.exchange("POST", DELETION_ROUTE, headers, confirm_body, timeout=20)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(payload)["message"], {"submitted": True})
		self.assertEqual(
			self.deletion_requests[-1],
			{
				"issuer": ISSUER,
				"subject": subject,
				"reauthenticated_at": auth_time,
			},
		)
		self.assertEqual(self.exchange("POST", DELETION_ROUTE, headers, confirm_body)[0], 403)

	def test_account_deletion_timeout_refresh_and_retry(self):
		subject, session, headers, _auth_time, csrf = self.reauthenticate_deletion()
		confirm_body = json.dumps({"confirm": True, "csrf_token": csrf})
		self.deletion_delays[subject] = 16
		status, _headers, payload = self.exchange("POST", DELETION_ROUTE, headers, confirm_body, timeout=25)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(payload)["message"], {"pending": True})

		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertEqual(page_problems(page.decode("utf-8")), [])
		self.assertIn(b'id="account-deletion-status">Account deletion is in progress.', page)
		self.assertEqual(sum(request["subject"] == subject for request in self.deletion_requests), 1)

		self.deletion_delays[subject] = 0
		self.deletion_statuses[subject] = "unknown"
		status, _headers, payload = self.exchange("POST", DELETION_ROUTE, headers, confirm_body)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(payload)["message"], {"pending": True})
		requests = [request for request in self.deletion_requests if request["subject"] == subject]
		self.assertEqual(len(requests), 2)
		self.assertEqual(requests[0], requests[1])

		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertEqual(page_problems(page.decode("utf-8")), [])
		self.assertIn(b"Last status known to Press.", page)
		self.assertIn(b'id="account-deletion-status">Account deletion is in progress.', page)
		self.assertEqual(sum(request["subject"] == subject for request in self.deletion_requests), 2)

		self.deletion_statuses[subject] = "processed"
		status, _headers, payload = self.exchange("POST", DELETION_ROUTE, headers, confirm_body)
		self.assertEqual(status, 200)
		self.assertEqual(json.loads(payload)["message"], {"submitted": True})

		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		self.assertEqual(page_problems(page.decode("utf-8")), [])
		self.assertIn(b'role="status">Your deletion request was submitted.', page)

	def test_reauthentication_links_the_new_keycloak_session(self):
		subject = uuid4().hex
		email = f"{subject}@example.test"
		original_sid, reauthenticated_sid = uuid4().hex, uuid4().hex
		session = self.sign_in(subject, email, original_sid)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-Frappe-CSRF-Token": csrf, "Content-Type": "application/json"}
		status, response_headers, payload = self.exchange(
			"POST", DELETION_ROUTE, headers, '{"confirm": false}'
		)
		self.assertEqual(status, 200)
		query = parse_qs(urlsplit(json.loads(payload)["message"]["url"]).query)
		cookies = SimpleCookie()
		for cookie in response_headers.get_all("Set-Cookie"):
			cookies.load(cookie)
		callback_session = {
			"Cookie": f"{session['Cookie']}; press_tr_login={cookies['press_tr_login'].value}"
		}
		code = uuid4().hex
		self.codes[code] = (
			query["code_challenge"][0],
			self.token(
				authorized_party="press",
				sub=subject,
				sid=reauthenticated_sid,
				nonce=query["nonce"][0],
				auth_time=int(time.time()),
			),
		)
		callback = "/api/method/press_tr.api.auth.keycloak_callback?" + urlencode(
			{"state": query["state"][0], "code": code}
		)
		self.assertEqual(self.exchange("GET", callback, callback_session)[0], 302)
		logout = self.token(
			authorized_party="press",
			sub=subject,
			sid=reauthenticated_sid,
			jti=uuid4().hex,
			events={"http://schemas.openid.net/event/backchannel-logout": {}},
		)
		self.assertEqual(self.post_logout(logout), 200)
		self.assertIn(self.exchange("GET", ACCOUNT_ROUTE, session)[0], {401, 403})
