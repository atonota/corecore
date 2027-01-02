# SPDX-License-Identifier: MIT
"""Account closure, retries, concurrent sessions and owner updates on the tenant site."""

import threading
from unittest.mock import patch

import frappe

from platform_core.identity import anonymization
from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.anonymization_cases import (
	ANONYMIZE,
	DELETED,
	DELETION,
	LINK,
	NAMESAKE,
	SUBJECT,
	AnonymizationTestCase,
	expected_hash,
)


class TestOwnerUpdates(AnonymizationTestCase):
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
		with h.owner_update_worker():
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

	# --- the owner update runs in a job ---------------------------------------------------------------

	def test_the_result_is_not_anonymized_before_the_owner_update_ends(self):
		response = self.call(work=False)
		self.assertEqual(response.status_code, 409, response.data[:500])
		self.assertEqual(response.json.get("exc_type"), "AnonymizationPending")
		self.assertNotIn(DELETED, response.get_data(as_text=True))
		h.refresh()
		self.assertFalse(frappe.db.exists("User", DELETED))
		self.assertEqual(frappe.db.get_value("ToDo", self.todo.name, "owner"), DELETED)
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Renamed")

		h.run_owner_updates(expected_hash())
		self.assertNotEqual(frappe.db.get_value("ToDo", self.todo.name, "owner"), DELETED)
		record = frappe.db.get_value(DELETION, expected_hash(), ["state", "user"], as_dict=True)
		self.assertEqual(record.state, "Anonymized")
		self.assertRegex(record.user, r"^deleted-user-")
		repeated = self.call(work=False)
		self.assertEqual(repeated.status_code, 200, repeated.data[:500])
		self.assertEqual(repeated.json["message"]["user"], record.user)

	def test_a_repeated_request_starts_a_lost_owner_update_again(self):
		self.assertEqual(self.call(work=False).status_code, 409)
		for job in h.pending_owner_updates(expected_hash()):
			job.delete()
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertNotEqual(frappe.db.get_value("ToDo", self.todo.name, "owner"), DELETED)

	def test_a_repeated_request_queues_one_owner_update(self):
		for _attempt in range(2):
			self.assertEqual(self.call(work=False).status_code, 409)
		self.assertEqual(len(h.pending_owner_updates(expected_hash())), 1)

	def test_legacy_inline_rename_and_newer_owner_jobs(self):
		from frappe.core.doctype.user import user

		with patch.object(frappe, "__version__", "16.62.0"):
			self.assertFalse(anonymization._inline_owner_update())
		with patch.object(user, "rewrite_owner_fields"):
			del user.rewrite_owner_fields
			for version in ("16.56.0", "16.61.0"):
				with patch.object(frappe, "__version__", version):
					self.assertTrue(anonymization._inline_owner_update())
			with patch.object(frappe, "__version__", "16.68.0"), self.assertRaises(RuntimeError):
				anonymization._inline_owner_update()

	def test_failed_job_is_not_reported_as_pending(self):
		from frappe.utils.background_jobs import JobStatus

		self.assertEqual(self.call(work=False).status_code, 409)
		(job,) = h.pending_owner_updates(expected_hash())
		job.set_status(JobStatus.FAILED)
		response = self._send(ANONYMIZE, None)
		self.assertEqual(response.status_code, 500, response.data[:300])
		self.assertEqual(response.json.get("exc_type"), "IdentityInternalError")
		self.assertEqual(self.call().status_code, 200)

	def test_a_failed_owner_update_does_not_end_the_anonymization(self):
		self.assertEqual(self.call(work=False).status_code, 409)
		with patch("frappe.core.doctype.user.user.rewrite_owner_fields", side_effect=RuntimeError(DELETED)):
			with self.assertRaisesRegex(RuntimeError, "^Owner update failed$") as failure:
				h.run_owner_updates(expected_hash())
		self.assertTrue(failure.exception.__suppress_context__)
		h.refresh()
		self.assertEqual(frappe.db.get_value(DELETION, expected_hash(), "state"), "Renamed")
		self.assertEqual(self.call().status_code, 200)

	def test_reserved_address_can_only_be_reassigned_after_owner_cleanup(self):
		response = self._send(ANONYMIZE, None)
		self.assertEqual(response.status_code, 409)
		self.assertEqual(response.json["exc_type"], "AnonymizationPending")
		h.refresh()
		with self.assertRaises(anonymization.IdentityConflict):
			h.ensure_user(DELETED)
		frappe.db.rollback()
		client = h.new_client()
		h.make_link("reserved-address-other", NAMESAKE)
		frappe.db.commit()
		h.login_with_keycloak(client, h.userinfo("reserved-address-other", NAMESAKE))
		h.refresh()
		self.assertGreater(h.session_count(NAMESAKE), 0)
		with self.assertRaises(anonymization.IdentityConflict):
			frappe.rename_doc("User", NAMESAKE, DELETED.upper(), force=True)
		frappe.db.rollback()
		self.assertTrue(frappe.db.exists("User", NAMESAKE))
		self.assertFalse(frappe.db.exists("User", DELETED))
		self.assertGreater(h.session_count(NAMESAKE), 0)
		self.assertEqual(h.logged_user(client), NAMESAKE)
		frappe.db.delete(LINK, {"subject": "reserved-address-other"})
		frappe.db.commit()
		h.run_owner_updates(expected_hash())
		h.ensure_user(DELETED)
		row = self._comment(DELETED, "Yeni kisi yazdi")
		frappe.db.commit()
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertEqual(frappe.db.get_value("Comment", row.name, "owner"), DELETED)
		self.assertNotEqual(frappe.db.get_value("ToDo", self.todo.name, "owner"), DELETED)

	def test_retry_after_anonymous_user_disappears_never_targets_a_reused_address(self):
		self.assertEqual(self.call(work=False).status_code, 409)
		h.refresh()
		anonymous = anonymization._anonymous_name(expected_hash())
		frappe.delete_doc("User", anonymous, force=True, ignore_permissions=True)
		frappe.db.commit()
		with self.assertRaises(anonymization.IdentityConflict):
			h.ensure_user(DELETED)
		frappe.db.rollback()
		with patch.object(anonymization, "close_sessions") as close:
			self.assertEqual(self.call().status_code, 200)
		close.assert_not_called()
		h.refresh()
		h.ensure_user(DELETED)
		frappe.db.set_value("User", DELETED, "first_name", "Yeni")
		frappe.db.commit()
		self.assertEqual(self.call().status_code, 200)
		h.refresh()
		self.assertEqual(frappe.db.get_value("User", DELETED, ["first_name", "enabled"]), ("Yeni", 1))
		self.assertFalse(frappe.db.exists("User", anonymous))

	def test_the_anonymous_address_is_accepted_outside_tests(self):
		# Frappe refuses the reserved `.invalid` domain for users, but not while tests run.
		with patch.object(frappe, "in_test", False):
			response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		h.refresh()
		self.assertFalse(frappe.db.exists("User", DELETED))

	def test_legacy_disabled_record_without_user_backfills_from_link(self):
		anonymization.disable_step(h.ISSUER, SUBJECT)
		frappe.db.set_value(DELETION, expected_hash(), "user", None, update_modified=False)
		frappe.db.commit()

		inspection = {row["identity_hash"]: row for row in anonymization.inspect_disabled_deletions()}
		self.assertFalse(inspection[expected_hash()]["stuck"])
		self.assertTrue(inspection[expected_hash()]["has_matching_link"])

		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		self.assertEqual(response.json["message"]["status"], "Anonymized")

	def test_disabled_record_without_identity_link_completes_from_recorded_user(self):
		anonymization.disable_step(h.ISSUER, SUBJECT)
		frappe.db.delete(LINK, {"name": self.link.name})
		frappe.db.commit()

		inspection = {row["identity_hash"]: row for row in anonymization.inspect_disabled_deletions()}
		self.assertFalse(inspection[expected_hash()]["stuck"])
		self.assertTrue(inspection[expected_hash()]["has_user"])

		response = self.call()
		self.assertEqual(response.status_code, 200, response.data[:500])
		self.assertEqual(response.json["message"]["status"], "Anonymized")
