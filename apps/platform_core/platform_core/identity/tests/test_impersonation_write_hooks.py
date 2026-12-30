# SPDX-License-Identifier: MIT
"""Rename and delete through the real document events, with and without a support session.

Expected rules:
- Frappe calls `before_rename` and `after_rename` handlers with the old name, the new name and the
  merge flag after the method name (`frappe/model/rename_doc.py`). A normal session can rename and
  delete a record.
- A support session (CC-P231) can rename and delete a customer record. Each step gets an audit row.
- A support session never renames, merges or deletes a restricted record type, such as `Role`.
- A support session never merges two records of any type. The merge rewrites links in SQL, also in
  `User Permission`, and no document event sees that change (`rename_dynamic_links`).
- A support session without its server-side binding cannot rename or delete any record.
- The audit row of a rename keeps the old name, also for a write linked to a support session (CW-P42).
- A support session never changes or deletes a log record. It cannot remove the trace of its own work.
- A support session never changes `Custom Role`, which gives roles access to pages and reports.
- A background job that a support session starts follows the same rules as the request. Frappe starts
  a job with the user name only (`_execute_job` in `frappe/utils/background_jobs.py`).
- A job writes nothing after the support session ended, also when it ended while the job was running.

The tests call the endpoints that the panel calls: `frappe.client.rename_doc` and `frappe.client.delete`.
The user is Administrator, so no other permission rule can cause the refusal.
"""

import json
import time
from dataclasses import replace
from unittest.mock import patch

import frappe
from frappe.client import delete, rename_doc
from frappe.tests import IntegrationTestCase

from platform_core.identity import impersonation, support_jobs, support_link, support_session
from platform_core.session_storage import stored_sid

CUSTOMER_TYPE = "Contact"
RESTRICTED_TYPE = "Role"
PREFIX = "Fictional Support Rename"
SUPPORT_SID = "test-support-session-sid"
SUPPORT_RECORD = "test-support-session"
SUPPORT_USER = "support-session@example.test"
OPERATOR_SUBJECT = "00000000-0000-4000-8000-00000000a001"
REFUSED = "cannot be modified during impersonation"
ENDED = "impersonation session has ended"


class TestImpersonationWriteHooks(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		# A web request does this in its `before_request` hooks. The test process serves no request.
		support_jobs.install()
		self.contact = self.insert(CUSTOMER_TYPE, first_name=f"{PREFIX} Contact")
		self.role = self.insert(RESTRICTED_TYPE, role_name=f"{PREFIX} Role", desk_access=0)
		self.other_role = self.insert(RESTRICTED_TYPE, role_name=f"{PREFIX} Other", desk_access=0)

	def insert(self, doctype, **fields):
		return frappe.get_doc({"doctype": doctype, **fields}).insert().name

	def open_support_session(self, *, bound=True):
		"""Makes the current session a support session, as the consented switch leaves it."""
		session = frappe.session
		old_sid, old_impersonator = session.sid, session.data.get("impersonated_by")
		key = f"{impersonation.BINDING_SID_PREFIX}{SUPPORT_SID}"
		revoked_key = f"{impersonation.REVOKED_SID_PREFIX}{SUPPORT_SID}"
		frappe.cache.delete_value(revoked_key)
		open_key = f"{support_session.OPEN_PREFIX}{SUPPORT_RECORD}"
		consent_key = f"{impersonation.CONSENT_KEY_PREFIX}test-user-consent"

		def close():
			session.sid = old_sid
			session.data["impersonated_by"] = old_impersonator
			frappe.cache.delete_value([key, open_key, consent_key, revoked_key])
			self.close_session()

		self.addCleanup(close)
		self.close_session()
		session.sid = SUPPORT_SID
		session.data["impersonated_by"] = SUPPORT_USER
		if bound:
			now = time.time()
			binding = impersonation.ActiveImpersonationBinding(
				sid=SUPPORT_SID,
				site=frappe.local.site,
				support_session=SUPPORT_RECORD,
				press_consent="test-consent",
				consent_version=1,
				session_key="test-session-key-fake",
				user_consent_id="test-user-consent",
				impersonated_by=SUPPORT_USER,
				target_user=session.user,
				operator_issuer="https://identity.example.test/realms/platform",
				operator_subject=OPERATOR_SUBJECT,
				keycloak_session_id="test-keycloak-session",
				reason="Fictional support request",
				started_at=now,
				ends_at=now + 600,
			)
			frappe.cache.set_value(key, binding.to_dict(), expires_in_sec=600)
			frappe.cache.set_value(open_key, SUPPORT_SID, expires_in_sec=600)
			frappe.db.sql(
				"insert into `tabSessions` (sid, user) values (%s, %s)",
				(stored_sid(SUPPORT_SID), session.user),
			)
			frappe.cache.hset("session", stored_sid(SUPPORT_SID), {"user": session.user})
			impersonation.FrappeImpersonationConsentStore().update(self.sample_consent(), now=now)

	def close_session(self):
		"""Deletes the session as Frappe's `delete_session` does, without its commit."""
		frappe.db.delete("Sessions", {"sid": stored_sid(SUPPORT_SID)})
		frappe.cache.hdel("session", stored_sid(SUPPORT_SID))

	def sample_consent(self):
		return impersonation.ImpersonationConsent(
			consent_id="test-user-consent",
			site=frappe.local.site,
			support_session=SUPPORT_RECORD,
			target_user="Administrator",
			consented_at=time.time() - 1,
			expires_at=time.time() + 600,
			status=impersonation.ACTIVE_STATUS,
		)

	def audit_details(self, event="impersonated_write"):
		rows = frappe.get_all("Activity Log", filters={"content": ["like", f'%"{event}"%']}, pluck="content")
		return [json.loads(row) for row in rows]

	def run_as_worker(self, job, *, press_reply=None, user=None):
		"""Runs a queued job as Frappe's worker does: a session with the user name only, then the hooks."""
		queued = job.kwargs
		frappe.set_user(user or queued["user"])
		frappe.local.cache = {}
		self.addCleanup(setattr, frappe.local, "plt_support_job", False)
		reply = press_reply or {"return_value": {"consent": "test-consent", "expires_in": 600}}
		with (
			patch("rq.get_current_job", return_value=job),
			patch.object(support_session, "_call_press", **reply),
		):
			for hook in frappe.get_hooks("before_job"):
				frappe.call(hook, method=queued["job_name"], kwargs=queued["kwargs"], transaction_type="job")
			method = queued["method"]
			method = frappe.get_attr(method) if isinstance(method, str) else method
			return method(**queued["kwargs"])

	def queue_job(self, method, **kwargs):
		"""Queues a real job and removes it from the queue, so no worker of the test site takes it."""
		job = frappe.enqueue(method, **kwargs)
		self.addCleanup(job.delete)
		return job

	def audited_actions(self, name):
		# Frappe clears the reference fields of `Activity Log` when it deletes the record. The content keeps them.
		rows = frappe.get_all("Activity Log", filters={"operation": "Impersonate Write"}, pluck="content")
		return {
			detail["action"]
			for detail in map(json.loads, rows)
			if detail["reference_doctype"] == CUSTOMER_TYPE
			and detail["reference_name"] == name
			and detail["support_session"] == SUPPORT_RECORD
			and detail["operator_subject"] == OPERATOR_SUBJECT
		}

	def test_normal_session_renames_a_record(self):
		for doctype, name in ((CUSTOMER_TYPE, self.contact), (RESTRICTED_TYPE, self.role)):
			with self.subTest(doctype=doctype):
				renamed = rename_doc(doctype, name, f"{name} Renamed")
				self.assertEqual(renamed, f"{name} Renamed")
				self.assertFalse(frappe.db.exists(doctype, name))
				self.assertTrue(frappe.db.exists(doctype, renamed))

	def test_normal_session_merges_a_record(self):
		rename_doc(RESTRICTED_TYPE, self.role, self.other_role, merge=True)
		self.assertFalse(frappe.db.exists(RESTRICTED_TYPE, self.role))
		self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.other_role))

	def test_normal_session_deletes_a_record(self):
		for doctype, name in ((CUSTOMER_TYPE, self.contact), (RESTRICTED_TYPE, self.role)):
			with self.subTest(doctype=doctype):
				delete(doctype, name)
				self.assertFalse(frappe.db.exists(doctype, name))

	def test_support_session_renames_a_customer_record_with_an_audit_row(self):
		self.open_support_session()
		renamed = rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, renamed))
		self.assertIn("rename", self.audited_actions(renamed))

	def test_support_session_deletes_a_customer_record_with_an_audit_row(self):
		self.open_support_session()
		delete(CUSTOMER_TYPE, self.contact)
		self.assertFalse(frappe.db.exists(CUSTOMER_TYPE, self.contact))
		self.assertIn("delete", self.audited_actions(self.contact))

	def test_support_session_never_renames_or_merges_a_restricted_record(self):
		self.open_support_session()
		for new_name, merge in ((f"{self.role} Renamed", False), (self.other_role, True)):
			with self.subTest(merge=merge):
				with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
					rename_doc(RESTRICTED_TYPE, self.role, new_name, merge=merge)
				self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.role))
				self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.other_role))

	def test_support_session_never_merges_customer_records(self):
		target = self.insert(CUSTOMER_TYPE, first_name=f"{PREFIX} Target")
		permission = self.insert(
			"User Permission", user="Administrator", allow=CUSTOMER_TYPE, for_value=self.contact
		)
		self.open_support_session()
		for merge in (True, 1, "1", "true"):
			with (
				self.subTest(merge=merge),
				self.assertRaisesRegex(frappe.PermissionError, "not permitted during impersonation"),
			):
				rename_doc(CUSTOMER_TYPE, self.contact, target, merge=merge)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))
		self.assertEqual(frappe.db.get_value("User Permission", permission, "for_value"), self.contact)

	def test_support_session_never_deletes_a_restricted_record(self):
		self.open_support_session()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			delete(RESTRICTED_TYPE, self.role)
		self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.role))

	def test_support_session_without_its_binding_cannot_rename(self):
		self.open_support_session(bound=False)
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))

	def test_support_session_without_its_binding_cannot_insert_or_save(self):
		# The refusal comes before the write, so a caller that catches the error keeps nothing.
		self.open_support_session(bound=False)
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			self.insert(CUSTOMER_TYPE, first_name=f"{PREFIX} Late")
		self.assertFalse(frappe.db.exists(CUSTOMER_TYPE, {"first_name": f"{PREFIX} Late"}))
		contact = frappe.get_doc(CUSTOMER_TYPE, self.contact)
		contact.last_name = "Late"
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			contact.save()
		self.assertFalse(frappe.db.get_value(CUSTOMER_TYPE, self.contact, "last_name"))

	def test_support_session_without_its_binding_cannot_delete(self):
		self.open_support_session(bound=False)
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			delete(CUSTOMER_TYPE, self.contact)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))

	def test_audit_row_of_a_rename_keeps_the_old_name(self):
		self.open_support_session()
		renamed = rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")
		details = [row for row in self.audit_details() if row["reference_name"] == renamed]
		self.assertEqual(
			[row.get("previous_name") for row in details if row["action"] == "rename"], [self.contact]
		)

	def test_audit_row_of_a_linked_rename_keeps_the_old_name(self):
		link = support_link.SupportLink(SUPPORT_RECORD, "test-consent", "https://identity.example.test", "x")
		self.addCleanup(setattr, frappe.local, "plt_support_link", None)
		frappe.local.plt_support_link = link
		renamed = rename_doc(CUSTOMER_TYPE, self.contact, f"{self.contact} Renamed")
		details = [
			row for row in self.audit_details("support_linked_write") if row["reference_name"] == renamed
		]
		self.assertEqual(
			[row.get("previous_name") for row in details if row["action"] == "rename"], [self.contact]
		)

	def test_support_session_never_deletes_a_log_record(self):
		logs = {
			"Error Log": self.insert("Error Log", method=f"{PREFIX} Error", error="Fictional error"),
			"Notification Log": self.insert(
				"Notification Log", subject=f"{PREFIX} Note", for_user="Administrator", type="Alert"
			),
		}
		self.open_support_session()
		for doctype, name in logs.items():
			with self.subTest(doctype=doctype):
				with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
					delete(doctype, name)
				self.assertTrue(frappe.db.exists(doctype, name))

	def test_support_session_never_changes_an_existing_log_record(self):
		name = self.insert("Error Log", method=f"{PREFIX} Error", error="Fictional error")
		self.open_support_session()
		log = frappe.get_doc("Error Log", name)
		log.error = ""
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			log.save()
		self.assertEqual(frappe.db.get_value("Error Log", name, "error"), "Fictional error")

	def test_normal_session_deletes_a_log_record(self):
		name = self.insert("Error Log", method=f"{PREFIX} Error", error="Fictional error")
		delete("Error Log", name)
		self.assertFalse(frappe.db.exists("Error Log", name))

	def test_support_session_still_writes_log_records(self):
		self.open_support_session()
		name = self.insert("Error Log", method=f"{PREFIX} Error", error="Fictional error")
		self.assertTrue(frappe.db.exists("Error Log", name))

	def test_support_session_never_changes_a_custom_role(self):
		fields = {"page": frappe.db.get_value("Page", {}, "name"), "roles": [{"role": self.role}]}
		name = self.insert("Custom Role", **fields)
		self.open_support_session()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.insert("Custom Role", **fields)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			custom_role = frappe.get_doc("Custom Role", name)
			custom_role.append("roles", {"role": self.other_role})
			custom_role.save()
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			delete("Custom Role", name)

	def test_background_rename_of_a_support_session_gets_an_audit_row(self):
		self.open_support_session()
		new_name = f"{self.contact} Renamed"
		job = self.queue_job(
			"frappe.model.rename_doc.rename_doc", doctype=CUSTOMER_TYPE, old=self.contact, new=new_name
		)
		self.run_as_worker(job)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, new_name))
		self.assertIn("rename", self.audited_actions(new_name))

	def test_background_job_of_a_support_session_never_writes_a_restricted_record(self):
		self.open_support_session()
		job = self.queue_job("frappe.model.delete_doc.delete_doc", doctype=RESTRICTED_TYPE, name=self.role)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.run_as_worker(job)
		self.assertTrue(frappe.db.exists(RESTRICTED_TYPE, self.role))

	def test_background_job_writes_nothing_after_the_support_session_ended(self):
		revoked = replace(self.sample_consent(), status=impersonation.REVOKED_STATUS, revoked_at=time.time())
		sid_key = f"{impersonation.BINDING_SID_PREFIX}{SUPPORT_SID}"
		endings = {
			"the binding is gone": lambda: frappe.cache.delete_value(sid_key),
			"an administrator closed the session": self.close_session,
			"the revoke is recorded, but the binding is still there": lambda: frappe.cache.set_value(
				f"{impersonation.REVOKED_SID_PREFIX}{SUPPORT_SID}", "Test", expires_in_sec=600
			),
			"the user took the consent back": lambda: impersonation.FrappeImpersonationConsentStore().update(
				revoked, now=time.time()
			),
		}
		for reason, end in endings.items():
			with self.subTest(reason=reason):
				self.open_support_session()
				job = self.queue_job(
					"frappe.model.delete_doc.delete_doc", doctype=CUSTOMER_TYPE, name=self.contact
				)
				self.assertEqual(job.meta[support_jobs.META_KEY], SUPPORT_RECORD)
				end()
				with self.assertRaisesRegex(frappe.PermissionError, ENDED):
					self.run_as_worker(job)
				self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))

	def test_background_job_writes_nothing_when_press_does_not_confirm_the_consent(self):
		replies = (
			{"side_effect": frappe.PermissionError},
			{"side_effect": support_session._ConsentRevokedError},
			{"return_value": {"consent": "another-consent", "expires_in": 600}},
			{"return_value": {"consent": "test-consent", "expires_in": 0}},
		)
		self.open_support_session()
		sid = frappe.session.sid
		for reply in replies:
			with self.subTest(reply=reply):
				frappe.session.sid, frappe.session.data["impersonated_by"] = sid, SUPPORT_USER
				job = self.queue_job(
					"frappe.model.delete_doc.delete_doc", doctype=CUSTOMER_TYPE, name=self.contact
				)
				with self.assertRaisesRegex(frappe.PermissionError, ENDED):
					self.run_as_worker(job, press_reply=reply)

	def test_a_running_job_stops_when_the_support_session_ends(self):
		self.open_support_session()
		job = self.queue_job("frappe.ping")
		self.run_as_worker(job)
		contact = frappe.get_doc(CUSTOMER_TYPE, self.contact)
		contact.last_name = "First"
		contact.save()
		# Another process ends the session, so this process keeps its own copy of the cache.
		frappe.cache.delete(frappe.cache.make_key(f"{impersonation.BINDING_SID_PREFIX}{SUPPORT_SID}"))
		contact.last_name = "Second"
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			contact.save()
		self.assertEqual(frappe.db.get_value(CUSTOMER_TYPE, self.contact, "last_name"), "First")

	def test_a_running_job_stops_when_an_administrator_closes_the_session(self):
		# Frappe's own sign-out deletes the session, but not the binding of this app.
		self.open_support_session()
		self.run_as_worker(self.queue_job("frappe.ping"))
		self.close_session()
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			delete(CUSTOMER_TYPE, self.contact)
		self.assertTrue(frappe.db.exists(CUSTOMER_TYPE, self.contact))

	def test_a_job_that_runs_as_another_user_writes_nothing(self):
		# Frappe repeats a job after a deadlock as another user than the one who gave the consent.
		self.open_support_session()
		job = self.queue_job(
			"frappe.model.delete_doc.delete_doc",
			doctype=CUSTOMER_TYPE,
			name=self.contact,
			ignore_permissions=True,
		)
		self.addCleanup(frappe.set_user, "Administrator")
		with self.assertRaisesRegex(frappe.PermissionError, ENDED):
			self.run_as_worker(job, user="Guest")

	def test_a_running_job_stops_when_the_consent_time_passes(self):
		self.open_support_session()
		self.run_as_worker(self.queue_job("frappe.ping"))
		with (
			patch("time.time", return_value=time.time() + 601),
			self.assertRaisesRegex(frappe.PermissionError, ENDED),
		):
			delete(CUSTOMER_TYPE, self.contact)

	def test_a_queued_job_does_not_carry_the_session_id(self):
		self.open_support_session()
		job = self.queue_job("frappe.ping")
		self.assertTrue(job.meta)
		self.assertNotIn(SUPPORT_SID, repr(job.meta) + repr(job.kwargs))

	def test_a_job_queued_after_commit_keeps_the_support_session(self):
		self.open_support_session()
		with patch("rq.queue.Queue.enqueue_call") as enqueue_call:
			frappe.enqueue("frappe.ping", enqueue_after_commit=True)
			frappe.session.sid, frappe.session.data["impersonated_by"] = "Administrator", None
			enqueue_call.assert_not_called()
			frappe.db.after_commit.run()
		self.assertIn(support_jobs.META_KEY, enqueue_call.call_args.kwargs["meta"])

	def test_background_job_writes_nothing_after_the_consent_time_passed(self):
		self.open_support_session()
		job = self.queue_job("frappe.model.delete_doc.delete_doc", doctype=CUSTOMER_TYPE, name=self.contact)
		with (
			patch("time.time", return_value=time.time() + 601),
			self.assertRaisesRegex(frappe.PermissionError, ENDED),
		):
			self.run_as_worker(job)

	def test_a_job_that_a_job_starts_keeps_the_support_session(self):
		self.open_support_session()
		first = self.queue_job("frappe.ping")
		self.run_as_worker(first)
		second = self.queue_job("frappe.model.delete_doc.delete_doc", doctype=RESTRICTED_TYPE, name=self.role)
		with self.assertRaisesRegex(frappe.PermissionError, REFUSED):
			self.run_as_worker(second)

	def test_background_job_of_a_normal_session_is_unchanged(self):
		job = self.queue_job("frappe.model.delete_doc.delete_doc", doctype=RESTRICTED_TYPE, name=self.role)
		self.assertFalse(job.meta)
		self.run_as_worker(job)
		self.assertFalse(frappe.db.exists(RESTRICTED_TYPE, self.role))
