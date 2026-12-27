# SPDX-License-Identifier: MIT
"""Personal data download request over the Frappe request path (G-97, KVKK, AJA-2493).

Frappe gives the `All` role only read access to `Personal Data Download Request`, so a panel
account cannot create the record through `/api/resource`. The panel calls
`platform_core.api.privacy.request_personal_data` instead. The person comes only from the session.
A guest gets 403. A body that names a user is refused and creates no record.
The expected results come from `contracts/platform_core-identity.openapi.yaml`.

On a live site a background worker builds the JSON file outside any request, so Frappe skips the
upload extension check (File.validate_file_extension). In tests Frappe builds it inside the request
(`now=frappe.in_test`), where the tenant upload whitelist refuses JSON. The tests therefore hold the
file step during the request and run it afterwards outside the request, as the worker does.
"""

import json
import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.tests.test_api import make_request
from frappe.utils import get_test_client
from frappe.website.doctype.personal_data_download_request.personal_data_download_request import (
	PersonalDataDownloadRequest,
)

API = "/api/method/platform_core.api.privacy.request_personal_data"
DOCTYPE = "Personal Data Download Request"
OWNER = "privacy-owner@example.test"
OTHER = "privacy-other@example.test"
PEOPLE = (OWNER, OTHER)
# CC-P323: the legal hold endpoints. Neither person holds the legal hold manager role.
LEGAL_HOLD = "PLT Legal Hold"
PLACE_HOLD = "/api/method/platform_core.api.privacy.place_legal_hold"
RELEASE_HOLD = "/api/method/platform_core.api.privacy.release_legal_hold"
ERASE_RECORD = "/api/method/platform_core.api.privacy.erase_record"
# CC-P325: the age and guardian consent endpoints.
AGE_STATUS = "PLT Age Consent Status"
GUARDIAN_CONSENT = "PLT Parental Consent"
SUBMIT_AGE = "/api/method/platform_core.api.privacy.submit_age_consent"
CONSENT_STATUS = "/api/method/platform_core.api.privacy.get_parental_consent_status"
CONFIRM_CONSENT = "/api/method/platform_core.api.privacy.confirm_parental_consent"


class TestPersonalDataRequest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.password = secrets.token_urlsafe(30)
		cls.delete_requests()
		for email in PEOPLE:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": "Sample",
					"user_type": "Website User",
					"send_welcome_email": 0,
					"new_password": cls.password,
				}
			).insert()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		cls.delete_requests()
		cls.delete_holds()
		for email in PEOPLE:
			if frappe.db.exists("User", email):
				frappe.delete_doc("User", email, force=True)
		frappe.db.commit()
		super().tearDownClass()

	@staticmethod
	def delete_requests():
		frappe.db.delete(DOCTYPE, {"user": ("in", PEOPLE)})

	@staticmethod
	def delete_holds():
		# A hold is never deleted through the controller. The test removes its own rows directly.
		frappe.db.delete(LEGAL_HOLD, {"user": ("in", PEOPLE)})

	def setUp(self):
		frappe.set_user("Administrator")
		self.delete_requests()
		self.delete_holds()
		frappe.db.commit()
		self.held_file_steps = []

	def requests_of(self, user: str) -> list[str]:
		return frappe.get_all(DOCTYPE, filters={"user": user}, pluck="name")

	def send(self, client, method: str, path: str, *, body=None):
		headers = {"Accept": "application/json"}
		kwargs = {"path": path, "method": method, "headers": headers}
		if body is not None:
			headers["Content-Type"] = "application/json"
			kwargs["data"] = json.dumps(body)
		# Committed on purpose: the request uses another connection.
		frappe.db.commit()
		try:
			with patch.object(
				PersonalDataDownloadRequest, "generate_file_and_send_mail", autospec=True
			) as file_step:
				response = make_request(client.open, args=(), kwargs=kwargs, site=frappe.local.site)
			self.held_file_steps.extend(file_step.call_args_list)
			return response
		finally:
			frappe.db.rollback()

	def run_held_file_steps(self):
		"""Run the held file steps outside any request, as the background worker does."""
		request = getattr(frappe.local, "request", None)
		frappe.local.request = None
		try:
			for step in self.held_file_steps:
				(doc,) = step.args
				doc.reload()
				doc.generate_file_and_send_mail(**step.kwargs)
		finally:
			frappe.local.request = request

	def login(self, user: str):
		client = get_test_client(use_cookies=True)
		response = self.send(client, "POST", "/api/method/login", body={"usr": user, "pwd": self.password})
		self.assertEqual(response.status_code, 200)
		return client

	def anonymous(self):
		return get_test_client(use_cookies=False)

	# --- the reason for the endpoint ---

	def test_standard_rest_create_is_refused_for_a_panel_account(self):
		"""Frappe's own permission: the panel cannot create the record through the REST resource."""
		response = self.send(self.login(OWNER), "POST", f"/api/resource/{DOCTYPE}", body={"user": OWNER})

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.requests_of(OWNER), [])

	# --- the endpoint ---

	def test_request_personal_data_creates_a_request_for_the_session_user(self):
		response = self.send(self.login(OWNER), "POST", API, body={})

		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:500])
		message = response.json["message"]
		self.assertEqual(set(message), {"name"})
		self.assertEqual(self.requests_of(OWNER), [message["name"]])
		self.assertEqual(self.requests_of(OTHER), [])

		self.assertEqual(len(self.held_file_steps), 1)
		self.run_held_file_steps()
		files = frappe.get_all(
			"File",
			filters={"attached_to_doctype": DOCTYPE, "attached_to_name": message["name"]},
			fields=["owner", "is_private", "file_name"],
		)
		self.assertEqual(len(files), 1)
		self.assertEqual((files[0].owner, files[0].is_private), (OWNER, 1))
		self.assertTrue(files[0].file_name.endswith(".json"))

	def test_request_personal_data_guest_denied(self):
		response = self.send(self.anonymous(), "POST", API, body={})

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.requests_of(OWNER), [])

	def test_request_personal_data_foreign_data_denied(self):
		"""A body naming another user is refused. No request is made for anyone."""
		response = self.send(self.login(OTHER), "POST", API, body={"user": OWNER})

		self.assertEqual(response.status_code, 400)
		self.assertEqual(self.requests_of(OWNER), [])
		self.assertEqual(self.requests_of(OTHER), [])

	def test_request_personal_data_refuses_get(self):
		response = self.send(self.login(OWNER), "GET", API)

		self.assertIn(response.status_code, (403, 405))
		self.assertEqual(self.requests_of(OWNER), [])

	def test_owner_reads_only_their_own_request(self):
		"""The `All` role reads only its own record (if_owner). The other user sees nothing."""
		created = self.send(self.login(OWNER), "POST", API, body={})
		self.assertEqual(created.status_code, 200, created.get_data(as_text=True)[:500])
		name = self.requests_of(OWNER)[0]

		response = self.send(self.login(OTHER), "GET", f"/api/resource/{DOCTYPE}/{name}")

		self.assertEqual(response.status_code, 403)

	# --- CC-P323: legal hold endpoints. Only the legal hold manager changes a hold. ---

	def holds_of(self, user: str) -> list:
		return frappe.get_all(LEGAL_HOLD, filters={"user": user}, fields=["name", "status"])

	def place_hold(self, user: str) -> str:
		hold = frappe.get_doc(
			{"doctype": LEGAL_HOLD, "scope": "Person", "user": user, "reason": "cc-p323 trial"}
		).insert()
		frappe.db.commit()
		return hold.name

	def test_place_legal_hold_guest_denied(self):
		body = {"scope": "Person", "user": OWNER, "reason": "cc-p323 trial"}
		response = self.send(self.anonymous(), "POST", PLACE_HOLD, body=body)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.holds_of(OWNER), [])

	def test_place_legal_hold_foreign_data_denied(self):
		"""A signed-in user without the role cannot freeze another person's data."""
		body = {"scope": "Person", "user": OWNER, "reason": "cc-p323 trial"}
		response = self.send(self.login(OTHER), "POST", PLACE_HOLD, body=body)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.holds_of(OWNER), [])

	def test_release_legal_hold_guest_denied(self):
		name = self.place_hold(OWNER)
		body = {"name": name, "release_reason": "cc-p323 trial"}
		response = self.send(self.anonymous(), "POST", RELEASE_HOLD, body=body)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.holds_of(OWNER), [{"name": name, "status": "Active"}])

	def test_release_legal_hold_foreign_data_denied(self):
		"""CC-P323-C: a user without the legal hold manager role gets 403. The hold stays active."""
		name = self.place_hold(OWNER)
		body = {"name": name, "release_reason": "cc-p323 trial"}
		response = self.send(self.login(OTHER), "POST", RELEASE_HOLD, body=body)

		self.assertEqual(response.status_code, 403)
		self.assertEqual(self.holds_of(OWNER), [{"name": name, "status": "Active"}])

	def test_erase_record_guest_denied(self):
		response = self.send(self.anonymous(), "POST", ERASE_RECORD, body={"doctype": "User", "name": OWNER})

		self.assertEqual(response.status_code, 403)
		self.assertTrue(frappe.db.exists("User", OWNER))

	def test_erase_record_foreign_data_denied(self):
		"""A user cannot erase another person's record without the delete permission."""
		response = self.send(self.login(OTHER), "POST", ERASE_RECORD, body={"doctype": "User", "name": OWNER})

		self.assertEqual(response.status_code, 403)
		self.assertTrue(frappe.db.exists("User", OWNER))

	# --- CC-P325: digital consent age and guardian confirmation over HTTP ---

	def test_minor_waits_for_guardian_link_before_requesting_personal_data(self):
		submit_api = "/api/method/platform_core.api.privacy.submit_age_consent"
		status_api = "/api/method/platform_core.api.privacy.get_parental_consent_status"
		confirm_api = "/api/method/platform_core.api.privacy.confirm_parental_consent"
		frappe.db.delete("PLT Age Consent Status", {"user": ("in", PEOPLE)})
		frappe.db.delete("PLT Parental Consent", {"user": ("in", PEOPLE)})
		frappe.db.commit()
		self.addCleanup(self._cleanup_consent_records)

		self.assertEqual(
			self.send(self.anonymous(), "POST", submit_api, body={"age": 15}).status_code,
			403,
		)
		self.assertEqual(self.send(self.anonymous(), "GET", status_api).status_code, 403)

		client = self.login(OWNER)
		refused_dob = self.send(
			client,
			"POST",
			submit_api,
			body={"age": 15, "country": "DE", "birth_date": "2011-05-01"},
		)
		self.assertEqual(refused_dob.status_code, 400)

		captured_links: list[str] = []
		with patch("frappe.sendmail") as sendmail_mock:
			submitted = self.send(
				client,
				"POST",
				submit_api,
				body={"age": 15, "country": "DE", "guardian_email": "fake-guardian@example.test"},
			)
			self.assertEqual(submitted.status_code, 200, submitted.get_data(as_text=True)[:500])
			if sendmail_mock.call_args_list:
				captured_links.append(sendmail_mock.call_args_list[0].kwargs["message"])
		self.assertEqual(submitted.json["message"]["consent_status"], "pending_parental_consent")
		self.assertFalse(submitted.json["message"]["personal_data_processing_allowed"])

		blocked_download = self.send(client, "POST", API, body={})
		self.assertEqual(blocked_download.status_code, 403)
		self.assertEqual(self.requests_of(OWNER), [])

		import re

		self.assertEqual(len(captured_links), 1)
		found_token = re.search(r"token=([A-Za-z0-9_-]+)", captured_links[0])
		self.assertIsNotNone(found_token)
		confirmed = self.send(
			self.anonymous(),
			"GET",
			f"{confirm_api}?token={found_token.group(1)}",
		)
		self.assertEqual(confirmed.status_code, 200, confirmed.get_data(as_text=True)[:500])
		self.assertEqual(confirmed.json["message"]["consent_status"], "approved")

		allowed_download = self.send(client, "POST", API, body={})
		self.assertEqual(allowed_download.status_code, 200, allowed_download.get_data(as_text=True)[:500])
		self.assertEqual(len(self.requests_of(OWNER)), 1)

	def age_statuses(self, user: str) -> list[str]:
		return frappe.get_all(AGE_STATUS, filters={"user": user}, pluck="consent_status")

	def start_guardian_consent(self) -> None:
		"""OWNER becomes a minor whose guardian has not answered yet."""
		self._cleanup_consent_records()
		self.addCleanup(self._cleanup_consent_records)
		body = {"age": 15, "country": "DE", "guardian_email": "fake-guardian@example.test"}
		with patch("frappe.sendmail"):
			response = self.send(self.login(OWNER), "POST", SUBMIT_AGE, body=body)
		self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:500])
		self.assertEqual(self.age_statuses(OWNER), ["pending_parental_consent"])

	def test_submit_age_consent_guest_denied(self):
		self._cleanup_consent_records()
		response = self.send(self.anonymous(), "POST", SUBMIT_AGE, body={"age": 20, "country": "DE"})

		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count(AGE_STATUS, {"user": ("in", (*PEOPLE, "Guest"))}), 0)

	def test_submit_age_consent_foreign_data_denied(self):
		"""A body naming another user is refused. Neither person gets a new status."""
		self.start_guardian_consent()
		body = {"age": 20, "country": "DE", "user": OWNER}
		response = self.send(self.login(OTHER), "POST", SUBMIT_AGE, body=body)

		self.assertEqual(response.status_code, 400)
		self.assertEqual(self.age_statuses(OWNER), ["pending_parental_consent"])
		self.assertEqual(self.age_statuses(OTHER), [])

	def test_get_parental_consent_status_guest_denied(self):
		self.start_guardian_consent()
		response = self.send(self.anonymous(), "GET", CONSENT_STATUS)

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("pending_parental_consent", response.get_data(as_text=True))

	def test_get_parental_consent_status_foreign_data_denied(self):
		"""The status always belongs to the session user. A `user` value is refused."""
		self.start_guardian_consent()
		client = self.login(OTHER)
		refused = self.send(client, "GET", f"{CONSENT_STATUS}?user={OWNER}")
		own = self.send(client, "GET", CONSENT_STATUS)

		self.assertEqual(refused.status_code, 400)
		self.assertNotIn("pending_parental_consent", refused.get_data(as_text=True))
		self.assertEqual(own.status_code, 200)
		self.assertNotEqual(own.json["message"]["consent_status"], "pending_parental_consent")

	def assert_wrong_token_refused(self, client) -> None:
		"""Only the mailed token opens the consent. A made-up token changes nothing."""
		self.start_guardian_consent()
		response = self.send(client, "GET", f"{CONFIRM_CONSENT}?token={secrets.token_urlsafe(32)}")

		self.assertEqual(response.status_code, 404)
		self.assertEqual(self.age_statuses(OWNER), ["pending_parental_consent"])
		self.assertEqual(frappe.db.count(GUARDIAN_CONSENT, {"user": ("in", PEOPLE)}), 0)

	def test_confirm_parental_consent_guest_denied(self):
		self.assert_wrong_token_refused(self.anonymous())

	def test_confirm_parental_consent_foreign_data_denied(self):
		self.assert_wrong_token_refused(self.login(OTHER))

	@staticmethod
	def _cleanup_consent_records():
		frappe.set_user("Administrator")
		frappe.db.delete("PLT Age Consent Status", {"user": ("in", PEOPLE)})
		frappe.db.delete("PLT Parental Consent", {"user": ("in", PEOPLE)})
		frappe.db.commit()
