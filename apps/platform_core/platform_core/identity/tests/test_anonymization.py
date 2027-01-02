"""Tests of `platform_core.api.identity.anonymize_user` (PROJE-KAYDI.md O-27).

Expected behaviour comes from docs/sozlesmeler.md section 7, anonymization rules and the third
review decisions E1, E2, E3 and important finding 1 (D-1):
- only an `azp=identity-sync` service token may call it,
- step 1 disables the user, revokes API keys, records the deletion and closes every session page by page;
  step 2 anonymizes. Both steps are safe to repeat,
- the deletion record keeps only the HMAC-SHA256 digest of `(iss, sub)`; the raw `sub` is deleted,
- a deleted identity can never be provisioned, enabled or renamed again,
- only rows bound to the user change. Another person with the same full name keeps their text,
- business records stay; no e-mail goes to the user,
- the same request twice returns the same body; no link gives 404; Administrator gives 409.
"""

import base64
import threading
from unittest.mock import patch

import frappe
from frappe.core.doctype.user.user import rewrite_owner_fields
from frappe.utils.background_jobs import get_queue_args

from platform_core.identity import anonymization
from platform_core.identity.tests import anonymization_cases as cases
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.anonymization_cases import (
	ANONYMIZE,
	CHANGE_EMAIL,
	DELETED,
	DELETION,
	FULL_NAME,
	LINK,
	NAMESAKE,
	PROVISION,
	SET_ENABLED,
	SUBJECT,
	expected_hash,
)


class TestAnonymizeUser(cases.AnonymizationTestCase):
	# --- result, record and anonymization ----------------------------------------------------------

	def test_user_is_disabled_renamed_and_anonymized(self):
		client = h.new_client()
		h.login_with_keycloak(client, h.userinfo(SUBJECT, DELETED))
		self.assertEqual(h.logged_user(client), DELETED)

		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		answer = response.json["message"]
		self.assertEqual(set(answer), {"user", "enabled", "status", "anonymized", "found"})
		self.assertRegex(answer["user"], r"^deleted-user-[0-9a-f]{16}@deleted\.invalid$")
		self.assertIs(answer["enabled"], False)
		self.assertEqual(answer["status"], "Anonymized")
		self.assertIs(answer["anonymized"], True)
		self.assertIs(answer["found"], True)

		h.refresh()
		anon = answer["user"]
		self.assertFalse(frappe.db.exists("User", DELETED))
		user = frappe.get_doc("User", anon)
		self.assertEqual(user.enabled, 0)
		for field in ("first_name", "last_name", "full_name", "email", "username"):
			text = (user.get(field) or "").lower()
			self.assertNotIn("ornekoglu", text, field)
			self.assertNotIn("silinecek", text, field)
		self.assertEqual(h.session_count(DELETED) + h.session_count(anon), 0)
		self.assertEqual(h.logged_user(client), "Guest")

	def test_deletion_record_keeps_only_the_digest_and_the_raw_sub_is_gone(self):
		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		h.refresh()
		record = frappe.db.get_value(
			DELETION, expected_hash(), ["identity_hash", "state", "user", "deleted_at"], as_dict=True
		)
		self.assertEqual(record.identity_hash, expected_hash())
		self.assertEqual(record.state, "Anonymized")
		self.assertEqual(record.user, response.json["message"]["user"])
		self.assertTrue(record.deleted_at)
		self.assertFalse(frappe.db.exists(LINK, {"subject": SUBJECT}))
		self.assertFalse(frappe.db.exists(LINK, self.link.name))
		for stored in record.values():
			self.assertNotIn(SUBJECT, str(stored))

	def test_only_rows_bound_to_the_user_change(self):
		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		h.refresh()
		self.assertFalse(frappe.db.exists("Contact Email", {"email_id": DELETED}))
		own = frappe.db.get_value(
			"Comment", self.own_comment.name, ["content", "comment_by", "comment_email"], as_dict=True
		)
		self.assertNotIn(DELETED, own.content)
		self.assertNotEqual(own.comment_email, DELETED)
		self.assertNotEqual(own.comment_by, FULL_NAME)
		# The namesake keeps everything (E3).
		other = frappe.db.get_value(
			"Comment", self.namesake_comment.name, ["content", "comment_by", "comment_email"], as_dict=True
		)
		self.assertEqual(other.content, f"{FULL_NAME} yazdi")
		self.assertEqual(other.comment_by, FULL_NAME)
		self.assertEqual(other.comment_email, NAMESAKE)
		self.assertEqual(frappe.db.get_value("User", NAMESAKE, "full_name"), FULL_NAME)
		self.assertTrue(frappe.db.get_value("User", NAMESAKE, "enabled"))
		# Business records stay.
		self.assertTrue(frappe.db.exists("ToDo", self.todo.name))
		self.assertEqual(frappe.db.get_value("ToDo", self.todo.name, "description"), "Ornek is kaydi")
		self.assertNotEqual(frappe.db.get_value("ToDo", self.todo.name, "allocated_to"), DELETED)
		# Frappe moves the owner in a background job. Do here what the worker does.
		(job,) = self._pending_renames()
		rewrite_owner_fields(**get_queue_args(job)["kwargs"])
		self.assertNotEqual(frappe.db.get_value("ToDo", self.todo.name, "owner"), DELETED)

	def test_no_mail_and_no_frappe_deletion_request(self):
		before = frappe.db.count("Personal Data Deletion Request")
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertEqual(frappe.db.count("Personal Data Deletion Request"), before)
		self.assertEqual(frappe.db.count("Email Queue Recipient", {"recipient": DELETED}), 0)

	def test_api_keys_are_revoked_even_if_the_account_comes_back(self):
		# Important finding 1: the key and its stored secret are deleted, not only refused for a disabled account.
		from frappe.utils.password import set_encrypted_password

		secret = frappe.generate_hash(length=15)
		frappe.db.set_value("User", DELETED, "api_key", "kimlikanahtar01")
		set_encrypted_password("User", DELETED, secret, "api_secret")
		frappe.db.commit()
		token = "token kimlikanahtar01:" + secret
		before = h.request(
			h.new_client().get, "/api/method/frappe.auth.get_logged_user", headers={"Authorization": token}
		)
		self.assertEqual(before.status_code, 200, before.data[:200])

		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		anon = response.json["message"]["user"]
		# A mistake re-enables the account. The old key must still fail.
		frappe.db.set_value("User", anon, "enabled", 1)
		frappe.db.commit()
		basic = "Basic " + base64.b64encode(f"kimlikanahtar01:{secret}".encode()).decode()
		for header in (token, basic):
			answer = h.request(
				h.new_client().get,
				"/api/method/frappe.auth.get_logged_user",
				headers={"Authorization": header},
			)
			self.assertIn(answer.status_code, (401, 403), answer.data[:200])
		self.assertFalse(frappe.db.get_value("User", anon, "api_key"))

	# --- E1: a deleted identity stays deleted ------------------------------------------------------

	def test_deleted_identity_cannot_be_provisioned_enabled_or_renamed(self):
		self.assertEqual(self.call().status_code, 200)
		provision = self.call(
			PROVISION,
			{
				"issuer": h.ISSUER,
				"subject": SUBJECT,
				"email": DELETED,
				"email_verified": True,
				"first_name": "Ayse",
				"last_name": "Ornekoglu",
				"enabled": True,
				"role_profiles": [],
			},
		)
		self.assertEqual(provision.status_code, 410, provision.data[:300])
		self.assertEqual(provision.json.get("exc_type"), "IdentityDeleted")
		enable = self.call(SET_ENABLED, {"issuer": h.ISSUER, "subject": SUBJECT, "enabled": True})
		self.assertEqual(enable.status_code, 410, enable.data[:300])
		rename = self.call(CHANGE_EMAIL, {"issuer": h.ISSUER, "subject": SUBJECT, "new_email": DELETED})
		self.assertEqual(rename.status_code, 410, rename.data[:300])
		h.refresh()
		self.assertFalse(frappe.db.exists("User", DELETED))
		self.assertFalse(frappe.db.exists(LINK, {"subject": SUBJECT}))

	def test_identity_closed_by_step_one_is_already_refused(self):
		with patch.object(anonymization, "anonymize_step", side_effect=RuntimeError("cut")):
			self.assertEqual(self.call().status_code, 500)
		h.refresh()
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Disabled")
		enable = self.call(SET_ENABLED, {"issuer": h.ISSUER, "subject": SUBJECT, "enabled": True})
		self.assertEqual(enable.status_code, 410, enable.data[:300])
		self.assertEqual(frappe.db.get_value("User", DELETED, "enabled"), 0)

	def test_signed_in_after_deletion_is_refused(self):
		self.call()
		client = h.new_client()
		response = h.login_with_keycloak(client, h.userinfo(SUBJECT, DELETED))
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(h.logged_user(client), "Guest")

	# --- E2: two steps, repeatable, interrupted, concurrent ------------------------------------------

	def test_same_request_twice_returns_the_same_body(self):
		first = self.call()
		self.assertEqual(first.status_code, 200, first.data[:500])
		second = self.call()
		self.assertEqual(second.status_code, 200, second.data[:500])
		self.assertEqual(first.json["message"], second.json["message"])

	def test_interrupted_after_step_one_is_finished_by_the_retry(self):
		with patch.object(anonymization, "anonymize_step", side_effect=RuntimeError("cut")):
			cut = self.call()
		self.assertEqual(cut.status_code, 500, cut.data[:300])
		h.refresh()
		# Step 1 was committed: the account is closed and the deletion is recorded.
		self.assertEqual(frappe.db.get_value("User", DELETED, "enabled"), 0)
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Disabled")
		self.assertTrue(frappe.db.exists(LINK, self.link.name))
		retry = self.call()
		self.assertEqual(retry.status_code, 200, retry.data[:500])
		self.assertEqual(retry.json["message"]["status"], "Anonymized")

	def test_failure_inside_step_two_leaves_no_half_anonymized_person(self):
		from platform_core.identity import anonymization_scope

		real = anonymization_scope._extra_records

		def broken(*args, **kwargs):
			real(*args, **kwargs)
			raise RuntimeError("cut inside step 2")

		with patch.object(anonymization_scope, "_extra_records", side_effect=broken):
			cut = self.call()
		self.assertEqual(cut.status_code, 500, cut.data[:300])
		h.refresh()
		self.assertEqual(frappe.db.get_value("User", DELETED, "first_name"), "Ayse")
		self.assertTrue(frappe.db.exists("Contact Email", {"email_id": DELETED}))
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Disabled")
		self.assertEqual(self.call().status_code, 200)

	def test_stored_session_ids_close_without_a_second_hash(self):
		client = h.new_client()
		h.login_with_keycloak(client, h.userinfo(SUBJECT, DELETED))
		h.refresh()
		self.assertGreater(h.session_count(DELETED), 0)
		anonymization.close_sessions(DELETED)
		self.assertEqual(h.session_count(DELETED), 0)
		self.assertEqual(h.logged_user(client), "Guest")

	def test_many_sessions_are_closed_page_by_page(self):
		# Frappe returns at most 100 sessions per query (frappe/sessions.py:76).
		clients = [h.new_client() for _number in range(105)]
		for client in clients:
			h.login_with_keycloak(client, h.userinfo(SUBJECT, DELETED))
			h.reset_rate_limits()
		h.refresh()
		self.assertGreaterEqual(h.session_count(DELETED), 101)
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertEqual(h.session_count(DELETED), 0)

	def test_two_concurrent_calls_on_two_connections_finish_once(self):
		# Two database connections, as two workers would have (E2). Both calls return the same body.
		site = frappe.local.site
		results = {}
		start = threading.Barrier(2)

		def worker(name):
			frappe.init(site=site)
			frappe.connect()
			try:
				frappe.set_user("Administrator")
				start.wait(timeout=30)
				results[name] = anonymization.anonymize_user({"issuer": h.ISSUER, "subject": SUBJECT})
				frappe.db.commit()
			except Exception as error:
				results[name] = repr(error)
				frappe.db.rollback()
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(timeout=120)
		self.assertEqual(set(results), {"a", "b"})
		self.assertIsInstance(results["a"], dict, results)
		self.assertEqual(results["a"], results["b"])
		h.refresh()
		self.assertEqual(frappe.db.count("User", {"name": ("like", "deleted-user-%")}), 1)
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Anonymized")

	# --- refusals ---------------------------------------------------------------------------------

	def test_unknown_identity_gets_200_without_writes(self):
		deletions = frappe.db.count(DELETION)
		response = self.call(body=self.body(subject="sub-yok"))
		self.assertEqual(response.status_code, 200, response.data[:300])
		self.assertEqual(response.json["message"], {"anonymized": True, "found": False})
		self.assertIs(response.json["message"]["found"], False)
		self.assertIs(response.json["message"]["anonymized"], True)
		h.refresh()
		self.assertEqual(frappe.db.count(DELETION), deletions)
		self.assertTrue(frappe.db.get_value("User", DELETED, "enabled"))

	def test_administrator_cannot_be_anonymized(self):
		frappe.db.set_value(LINK, self.link.name, "user", "Administrator")
		frappe.db.commit()
		response = self.call()
		self.assertEqual(response.status_code, 409, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "IdentityConflict")
		h.refresh()
		self.assertTrue(frappe.db.get_value("User", "Administrator", "enabled"))
		self.assertFalse(frappe.db.exists(DELETION, expected_hash()))

	def test_missing_deletion_key_fails_closed(self):
		with h.SiteSettings({"kimlik_deletion_hmac_key": ""}):
			response = self.call()
			enable = self.call(SET_ENABLED, {"issuer": h.ISSUER, "subject": SUBJECT, "enabled": False})
		self.assertEqual(response.status_code, 503, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "DeletionKeyMissing")
		self.assertEqual(enable.status_code, 503, enable.data[:300])
		h.refresh()
		self.assertTrue(frappe.db.get_value("User", DELETED, "enabled"))

	def test_missing_subject_gets_400(self):
		response = self.call(body={"issuer": h.ISSUER})
		self.assertEqual(response.status_code, 400, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "InvalidInput")

	def test_other_service_client_is_refused(self):
		response = self.call(azp="press-service")
		self.assertIn(response.status_code, (401, 403), response.data[:300])
		h.refresh()
		self.assertTrue(frappe.db.get_value("User", DELETED, "enabled"))

	def test_call_without_token_is_refused(self):
		response = h.request(h.new_client().post, ANONYMIZE, json=self.body())
		self.assertEqual(response.status_code, 403, response.data[:300])
		h.refresh()
		self.assertTrue(frappe.db.exists("User", DELETED))

	def test_desk_session_of_system_manager_is_refused(self):
		client = h.new_client()
		password = frappe.generate_hash(length=24)
		h.ensure_system_manager("kimlik.yonetici@example.test", password)
		h.refresh()
		login = h.request(
			client.post, "/api/method/login", json={"usr": "kimlik.yonetici@example.test", "pwd": password}
		)
		self.assertEqual(login.status_code, 200, login.data[:200])
		response = h.request(client.post, ANONYMIZE, json=self.body(), headers=h.csrf_headers(client))
		self.assertIn(response.status_code, (401, 403), response.data[:300])
		h.refresh()
		self.assertTrue(frappe.db.exists("User", DELETED))
