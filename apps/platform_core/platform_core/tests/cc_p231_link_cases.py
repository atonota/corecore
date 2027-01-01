# SPDX-License-Identifier: MIT
"""CC-P231 cases for the support link and consent revocation after the impersonation switch."""

from __future__ import annotations

import importlib
import json
from datetime import datetime
from types import SimpleNamespace

from platform_core.tests.cc_p231_press_harness import (
	OPERATOR_SUBJECT,
	SECOND_MEMBER_USER,
	SUPPORT_SESSION_DOCTYPE,
	TARGET_MEMBER_USER,
)
from platform_core.tests.cc_p231_tenant_site import (
	_TenantImpersonationTrialSite,
)


class SessionLinkCases:
	"""Support link, revoke and race cases. Mixed into `TestCCP231ConsentImpersonation`."""

	def _customer_write(self, tenant, consent_name: str) -> str:
		"""Send a customer write that names the support request. Return the linked session record."""

		def write(frappe_mod, _support_mod, _impersonation_mod) -> str:
			frappe_mod.local.request.headers["X-Support-Session"] = consent_name
			importlib.import_module("platform_core.identity.support_link").check_request()
			return frappe_mod.local.plt_support_link.record_name

		customer_sid = tenant.open_user_session(SECOND_MEMBER_USER)
		return tenant.run(write, sid=customer_sid, path="/api/resource/ToDo", method="POST")

	def _assert_closed_by(self, site_name: str, close) -> None:
		"""Switch for real, close the operator session with ``close`` and expect no link afterwards."""
		tenant, consent_name, record_name, _member, impersonated_sid = self._switched_tenant(site_name)
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		close(tenant, impersonated_sid)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def _session_policy(self, tenant):
		"""Load the real session policy. Only the company checks that need a bench are replaced."""
		policy = importlib.import_module("platform_core.identity.session_policy")
		policy.time = SimpleNamespace(time=lambda: tenant.epoch)
		policy.verify_current_request = lambda **_kwargs: None
		policy.network_policy = SimpleNamespace(enforce=lambda *_args: None)
		policy.company_status = SimpleNamespace(
			service=lambda: SimpleNamespace(access_open=lambda _site: True)
		)
		policy.site_membership = SimpleNamespace(
			EXEMPT_USERS=frozenset(), membership_ended=lambda *_args: False
		)
		policy.bound_to_site = lambda *_args: True
		policy.effective_idle_seconds = lambda: 3600
		return policy

	def test_a_logout_after_the_switch_ends_the_link(self) -> None:
		def logout(tenant, sid):
			def call(frappe_mod, _support_mod, _impersonation_mod):
				self._session_policy(tenant).on_logout()
				frappe_mod.sessions.delete_session(sid, reason="Logout")

			tenant.run(call, sid=sid, path="/api/method/logout", method="POST", run_auth_hooks=True)

		self._assert_closed_by("cw-p42-d.example.test", logout)

	def test_an_idle_timeout_after_the_switch_ends_the_link(self) -> None:
		def idle(tenant, sid):
			opened = tenant.current_datetime()
			tenant.advance(3601)

			def call(frappe_mod, _support_mod, _impersonation_mod):
				frappe_mod.local.session.data["creation"] = opened
				self._session_policy(tenant).before_request()

			with self.assertRaises(Exception) as ended:
				tenant.run(call, sid=sid, path="/api/resource/ToDo")
			self.assertEqual(type(ended.exception).__name__, "SessionExpiredError")
			self.assertEqual(tenant.deleted_sessions[-1], (sid, "Idle timeout"))

		self._assert_closed_by("cw-p42-e.example.test", idle)

	def test_a_session_without_a_stored_row_is_closed_for_the_link(self) -> None:
		"""An ended membership clears the session rows, and the cache keys stay until they expire."""
		tenant, consent_name, _record, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-f.example.test"
		)
		tenant.active_sessions.pop(impersonated_sid)
		self.assertNotEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def test_a_closed_support_session_that_never_switched_ends_the_link(self) -> None:
		tenant, consent_name, record_name, support_sid = self._opened_tenant("cw-p42-g.example.test")
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		tenant.active_sessions.pop(support_sid)
		self._assert_write_refused(tenant, consent_name)

	def test_the_link_needs_the_consent_that_opened_the_impersonation(self) -> None:
		tenant, consent_name, _record, _member, _sid = self._switched_tenant("cw-p42-h.example.test")
		consent_key = next(
			key for key in tenant.cache.entries if "plt_support_impersonation:consent:" in key
		)
		tenant.cache.entries[consent_key]["status"] = "Revoked"
		tenant.cache.entries[consent_key]["revoked_at"] = tenant.epoch
		self._assert_write_refused(tenant, consent_name)

	def test_a_customer_document_write_after_the_switch_gets_one_linked_history_row(self) -> None:
		tenant, consent_name, record_name, _member, _sid = self._switched_tenant("cw-p42-i.example.test")

		def write(frappe_mod, _support_mod, _impersonation_mod) -> str:
			frappe_mod.local.request.headers["X-Support-Session"] = consent_name
			importlib.import_module("platform_core.identity.support_link").check_request()
			task = frappe_mod.get_doc({"doctype": "ToDo", "description": "CW-P42 fiktif onay"})
			task.insert()
			return task.name

		customer_sid = tenant.open_user_session(SECOND_MEMBER_USER)
		task_name = tenant.run(write, sid=customer_sid, path="/api/resource/ToDo", method="POST")
		linked = [
			(row, json.loads(row["content"]))
			for row in tenant.tables["Activity Log"].values()
			if "support_linked_write" in str(row.get("content"))
		]
		self.assertEqual(len(linked), 1)
		row, content = linked[0]
		self.assertEqual((row["reference_doctype"], row["reference_name"]), ("ToDo", task_name))
		self.assertEqual((content["support_session"], content["consent"]), (record_name, consent_name))
		self.assertEqual(content["operator_subject"], OPERATOR_SUBJECT)

	def test_revoking_a_support_session_ends_every_consent_the_user_gave_it(self) -> None:
		"""Grant A, impersonate, grant B, then revoke: the session under A must end too."""
		tenant, consent_name, record_name, member_sid, impersonated_sid = self._switched_tenant(
			"cw-p42-j.example.test"
		)
		tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 60},
		)
		reply = tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(len(set(reply["revoked_consents"])), 2)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self._assert_write_refused(tenant, consent_name)

	def test_revoking_finds_a_consent_that_two_grants_at_once_dropped_from_the_list(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant(
			"cw-p42-k.example.test"
		)

		def index_key(name: str) -> str:
			prefix = getattr(importlib.import_module("platform_core.identity.impersonation"), name)
			return f"{prefix}{tenant.site_name}:{TARGET_MEMBER_USER}"

		def first_entries(frappe_mod, _s, _i) -> list[str]:
			return [member.decode() for member in frappe_mod.cache.smembers(index_key("CONSENT_USER_SET_PREFIX"))]

		def as_the_older_release_stored_it(frappe_mod, _s, _i) -> None:
			"""The older release kept a list, and that list lost the second grant."""
			tenant.cache.sets.pop(tenant.cache.make_key(index_key("CONSENT_USER_SET_PREFIX")))
			frappe_mod.cache.set_value(index_key("CONSENT_USER_PREFIX"), first)

		first = tenant.run(first_entries)
		self.assertEqual(len(first), 1)
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 60},
		)
		tenant.run(as_the_older_release_stored_it)
		reply = tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(set(reply["revoked_consents"]), {*first, second["consent_id"]})

	def _race(self, tenant, marker: str, other_request) -> list[object]:
		"""Run ``other_request`` once, just before the first write whose key has ``marker``."""
		replies: list[object] = []

		def interleave(raw_key: str) -> None:
			if marker in raw_key and not replies:
				tenant.cache.before_write = None
				replies.append(other_request())

		tenant.cache.before_write = interleave
		return replies

	@staticmethod
	def _service():
		return importlib.import_module("platform_core.identity.impersonation").default_impersonation_service()

	def _switch(self, tenant, support_sid: str, member: str) -> str:
		request = {"user": member, "reason": "Fiktif eszamanli izin incelemesi"}
		return tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(**request),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict=request,
			run_auth_hooks=True,
		)

	def test_revoke_all_ends_the_session_of_either_of_two_grants_at_once(self) -> None:
		for index, marker in enumerate((":user", ":pair", ":consent")):
			with self.subTest(second_grant_before=marker):
				tenant, consent_name, record_name, support_sid = self._opened_tenant(f"race-a{index}.example.test")
				member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
				replies: list[dict[str, object]] = []

				def two_grants(_f, _s, _i, record=record_name, trial=tenant, key=marker, out=replies) -> None:
					grant = lambda: self._service().grant_consent(support_session=record, expires_in=600)  # noqa: E731
					second = self._race(trial, key, grant)
					out.append(grant())
					out.extend(second)

				tenant.run(two_grants, sid=member_sid, method="POST")
				self.assertEqual(len(replies), 2)
				impersonated_sid = self._switch(tenant, support_sid, TARGET_MEMBER_USER)
				self.assertIn(impersonated_sid, tenant.active_sessions)
				reply = tenant.call_rpc(
					"platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={}
				)
				self.assertEqual(set(reply["revoked_consents"]), {row["consent_id"] for row in replies})
				self.assertNotIn(impersonated_sid, tenant.active_sessions)
				self._assert_write_refused(tenant, consent_name)

	def test_a_grant_during_a_revoke_stays_usable_and_the_next_revoke_finds_it(self) -> None:
		for index, marker in enumerate((":consent", ":user")):
			with self.subTest(grant_before=marker):
				tenant, _consent, record_name, support_sid = self._opened_tenant(f"race-b{index}.example.test")
				member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
				late: list[dict[str, object]] = []

				def revoke_with_a_late_grant(_f, _s, _i, record=record_name, trial=tenant, key=marker, out=late) -> None:
					grant = lambda: self._service().grant_consent(support_session=record, expires_in=600)  # noqa: E731
					grant()
					second = self._race(trial, key, grant)
					self._service().revoke_consent()
					trial.cache.before_write = None
					# A revoke that never writes the user list leaves nothing to interleave with.
					out.extend(second or [grant()])

				tenant.run(revoke_with_a_late_grant, sid=member_sid, method="POST")
				impersonated_sid = self._switch(tenant, support_sid, TARGET_MEMBER_USER)
				reply = tenant.call_rpc(
					"platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={}
				)
				self.assertIn(late[0]["consent_id"], reply["revoked_consents"])
				self.assertNotIn(impersonated_sid, tenant.active_sessions)

	def test_a_revoke_during_the_switch_leaves_no_open_session(self) -> None:
		tenant, _consent, record_name, support_sid = self._opened_tenant("race-c.example.test")
		member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
		granted = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		consent_key = tenant.cache.make_key(f"plt_support_impersonation:consent:{granted['consent_id']}")

		def revoked_by_the_customer() -> bool:
			tenant.cache.entries[consent_key].update(status="Revoked", revoked_at=tenant.epoch)
			return True

		self._race(tenant, "plt_support_impersonation:sid:", revoked_by_the_customer)
		before = set(tenant.active_sessions)
		with self.assertRaises(PermissionError):
			self._switch(tenant, support_sid, TARGET_MEMBER_USER)
		self.assertEqual(set(tenant.active_sessions) - before, set())

		closed = [
			row for row in tenant.tables["Activity Log"].values() if "impersonation_closed_at_start" in str(row.content)
		]
		self.assertEqual(len(closed), 1)

	def _revoke(self, tenant, member_sid: str) -> dict[str, object]:
		return tenant.call_rpc("platform_core.api.auth.revoke_impersonation_consent", sid=member_sid, payload={})

	def test_a_revoke_that_was_not_stored_is_not_reported_as_done(self) -> None:
		tenant, _consent, _record, member_sid, impersonated_sid = self._switched_tenant("race-e.example.test")
		tenant.cache.lost_write = ":consent:"
		with self.assertRaises(PermissionError):
			self._revoke(tenant, member_sid)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		tenant.cache.lost_write = None
		self.assertEqual(len(self._revoke(tenant, member_sid)["revoked_consents"]), 1)

	def test_a_second_revoke_ends_the_session_that_the_first_one_left_open(self) -> None:
		tenant, _consent, _record, member_sid, impersonated_sid = self._switched_tenant("race-f.example.test")
		tenant.cache.failed_read = importlib.import_module(
			"platform_core.identity.impersonation"
		).CONSENT_SIDS_SET_PREFIX
		with self.assertRaises(ConnectionError):
			self._revoke(tenant, member_sid)
		tenant.cache.failed_read = None
		self.assertIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._revoke(tenant, member_sid)["ended_sessions"], 1)
		self.assertNotIn(impersonated_sid, tenant.active_sessions)
		self.assertEqual(self._revoke(tenant, member_sid)["ended_sessions"], 0)

	def _failed_revoke(self, tenant, member_sid: str, error: type[Exception]) -> None:
		"""Revoke with a failing request. Frappe then rolls the database back."""
		with self.assertRaises(error):
			self._revoke(tenant, member_sid)
		tenant.rollback_activity()

	def _recorded_revokes(self, tenant) -> list[str]:
		payloads = [
			json.loads(row.content)
			for row in tenant.tables["Activity Log"].values()
			if "impersonation_consent_revoked" in str(row.content)
		]
		return sorted(payload["consent_id"] for payload in payloads)

	def test_every_revoke_is_recorded_once_even_if_the_first_request_failed(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant("race-g.example.test")
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		tenant.commit_activity()
		tenant.cache.lost_write = f":consent:{second['consent_id']}"
		self._failed_revoke(tenant, member_sid, PermissionError)
		self.assertEqual(len(self._recorded_revokes(tenant)), 1)
		tenant.cache.lost_write = None
		revoked = self._revoke(tenant, member_sid)["revoked_consents"]
		self.assertEqual(len(revoked), 2)
		self._revoke(tenant, member_sid)
		self.assertEqual(self._recorded_revokes(tenant), sorted(revoked))

	def test_a_revoke_is_recorded_after_its_sessions_could_not_be_listed(self) -> None:
		tenant, _consent, _record, member_sid, _impersonated_sid = self._switched_tenant("race-h.example.test")
		tenant.commit_activity()
		tenant.cache.failed_read = ":sids_set:"
		self._failed_revoke(tenant, member_sid, ConnectionError)
		self.assertEqual(self._recorded_revokes(tenant), [])
		tenant.cache.failed_read = None
		self.assertEqual(self._recorded_revokes(tenant), [])
		revoked = self._revoke(tenant, member_sid)["revoked_consents"]
		self.assertEqual(self._recorded_revokes(tenant), revoked)

	def test_revoke_all_does_not_skip_a_consent_it_could_not_read(self) -> None:
		tenant, _consent, record_name, member_sid, _impersonated_sid = self._switched_tenant("race-i.example.test")
		second = tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": 600},
		)
		tenant.cache.unreadable_value = f":consent:{second['consent_id']}"
		with self.assertRaises(ConnectionError):
			self._revoke(tenant, member_sid)
		tenant.cache.unreadable_value = None
		self.assertIn(second["consent_id"], self._revoke(tenant, member_sid)["revoked_consents"])

	def test_the_index_of_a_consent_lives_as_long_as_the_longest_consent(self) -> None:
		module = importlib.import_module("platform_core.identity.impersonation")
		self.assertGreaterEqual(module.REVOKED_TOMBSTONE_SECONDS, module.MAX_CONSENT_SECONDS)

	def test_revoke_all_does_not_touch_the_consent_of_another_customer(self) -> None:
		tenant, _consent, record_name, support_sid = self._opened_tenant("race-d.example.test")
		member_sids = {
			member: tenant.open_user_session(member) for member in (TARGET_MEMBER_USER, SECOND_MEMBER_USER)
		}
		for member_sid in member_sids.values():
			tenant.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=member_sid,
				payload={"support_session": record_name, "expires_in": 600},
			)
		tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sids[TARGET_MEMBER_USER],
			payload={},
		)
		with self.assertRaises(PermissionError):
			self._switch(tenant, support_sid, TARGET_MEMBER_USER)
		self.assertIn(self._switch(tenant, support_sid, SECOND_MEMBER_USER), tenant.active_sessions)

	def _opened_tenant(self, site_name: str):
		start_clock = datetime(2026, 12, 26, 17, 0, 0)
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)
		support_sid = tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket),
				frappe_mod.session.sid,
			)[1]
		)
		return tenant, consent_name, next(iter(tenant.tables[SUPPORT_SESSION_DOCTYPE])), support_sid

	def _switched_tenant(self, site_name: str, *, consent_seconds: int = 1800):
		"""Open a support session and switch it to a consented impersonation, both for real."""
		tenant, consent_name, record_name, support_sid = self._opened_tenant(site_name)
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)
		member_sid = tenant.open_user_session(TARGET_MEMBER_USER)
		tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name, "expires_in": consent_seconds},
		)
		request = {"user": TARGET_MEMBER_USER, "reason": "CW-P42 fiktif kayit incelemesi"}
		impersonated_sid = tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(**request),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict=request,
			run_auth_hooks=True,
		)
		self.assertNotEqual(impersonated_sid, support_sid)
		return tenant, consent_name, record_name, member_sid, impersonated_sid

	def _assert_write_refused(self, tenant, consent_name: str) -> None:
		with self.assertRaises(PermissionError):
			self._customer_write(tenant, consent_name)

	def _open_keys(self, tenant) -> list[str]:
		return [key for key in tenant.cache.entries if "plt_support_open:record:" in key]

	def test_a_customer_write_stays_linked_after_the_switch_until_the_consent_is_revoked(self) -> None:
		"""CW-P42: the switch to impersonation keeps the support session open for the customer."""
		tenant, consent_name, record_name, member_sid, _sid = self._switched_tenant("cw-p42-a.example.test")
		self.assertEqual(self._customer_write(tenant, consent_name), record_name)

		tenant.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid,
			payload={"support_session": record_name},
		)
		self.assertEqual(self._open_keys(tenant), [])
		self._assert_write_refused(tenant, consent_name)

	def test_a_customer_write_is_refused_after_the_impersonation_expired(self) -> None:
		tenant, consent_name, _record, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-b.example.test", consent_seconds=600
		)
		tenant.advance(601)
		# No request has closed the session yet, so the key is still in the cache.
		self._assert_write_refused(tenant, consent_name)
		with self.assertRaises(PermissionError):
			tenant.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid,
				path="/api/resource/ToDo",
				run_auth_hooks=True,
			)
		self.assertEqual(self._open_keys(tenant), [])

	def test_the_switch_takes_over_only_the_key_of_its_own_support_session(self) -> None:
		"""A newer support session of another record keeps its own key, and ending one leaves the other."""
		tenant, _consent, record_name, _member, impersonated_sid = self._switched_tenant(
			"cw-p42-c.example.test"
		)
		open_key = tenant.cache.make_key("plt_support_open:record:" + record_name)
		self.assertEqual(tenant.cache.entries[open_key], impersonated_sid)
		tenant.cache.set_value("plt_support_open:record:" + record_name, "newer-sid")
		tenant.run(
			lambda _f, _s, impersonation_mod: (
				impersonation_mod.FrappeImpersonationSessionGateway().terminate_impersonated_session(
					impersonated_sid, reason="Closed"
				)
			)
		)
		self.assertEqual(tenant.cache.entries[open_key], "newer-sid")
