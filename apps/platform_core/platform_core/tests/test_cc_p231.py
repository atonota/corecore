# SPDX-License-Identifier: MIT
"""CC-P231: consent-bound user impersonation on a tenant site (SA-28, SA-44).

Expected behaviour from task CC-P231:

- Grant Frappe's `user_impersonate` (`impersonate` on `User`) permission type to the dedicated
  support role (`PLT Support Session`) and ship both as `platform_core` fixtures.
- Route Frappe's `frappe.core.doctype.user.user.impersonate` through `platform_core` so
  impersonation opens only when there is an active Press-verified support session carrying the
  `user_impersonate` scope AND separate explicit consent from the target user.
- Never grant an `Administrator` session and refuse impersonation when the target user holds
  `System Manager` (or `Administrator`).
- Record every write performed during an impersonation session in the append-only audit trail
  together with the `PLT Support Session` identifier and verified operator identity.
- Terminate the impersonation session on the server when consent is revoked (either by the target
  user or on Press) so the next request returns HTTP 401 or 403.

Acceptance scenarios run in isolated `cc-p231` trial sites using fictional data only:

- CC-P231-A: consented impersonation opens; the operator's writes appear in the site's audit trail
  together with the support session and operator identity.
- CC-P231-B: the target user holds `System Manager`; the server refuses impersonation.
- CC-P231-C: consent is revoked; the next request on the impersonation session returns 401 or 403.
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace

from platform_core.tests.cc_p231_link_cases import SessionLinkCases
from platform_core.tests.cc_p231_press_harness import (
	CUSTOMER_OWNER,
	CUSTOM_DOCPERM_FIXTURE_PATH,
	HOOKS_PATH,
	KEYCLOAK_SESSION_ID,
	OPERATOR_ISSUER,
	OPERATOR_PRESS_USER,
	OPERATOR_SUBJECT,
	PACKAGE,
	ROLE_FIXTURE_PATH,
	SECOND_MEMBER_USER,
	SUPPORT_LOCAL_USER,
	SUPPORT_SESSION_DOCTYPE,
	SUPPORT_SESSION_ROLE,
	SYSTEM_MANAGER_USER,
	TARGET_MEMBER_USER,
	TENANT_ADMIN_USER,
	_PressConsentHarness,
)
from platform_core.tests.cc_p231_tenant_site import (
	_TenantImpersonationTrialSite,
)


class TestCCP231ConsentImpersonation(SessionLinkCases, unittest.TestCase):
	"""Acceptance and boundary tests for CC-P231 in isolated `cc-p231` trial sites."""

	def _open_press_ticket(self, site_name: str, start_clock: datetime) -> tuple[_PressConsentHarness, str, str]:
		press_site = _PressConsentHarness(site_name=site_name, initial_clock=start_clock)
		created, _unused_create_svc = press_site.install_and_call(
			OPERATOR_PRESS_USER,
			"press-cookie-sid-op-231",
			lambda api_mod, _svc: api_mod.request_access(
				site=site_name,
				reason="CC-P231 fiktif musteri kayit hatasi incelemesi",
			),
		)
		consent_name = created["name"]
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-231",
			lambda api_mod, _svc: api_mod.approve_access(name=consent_name, allowed_for="3"),
		)
		opened, _unused_open_svc = press_site.install_and_call(
			OPERATOR_PRESS_USER,
			"press-cookie-sid-op-231",
			lambda api_mod, _svc: api_mod.open_tenant_session(name=consent_name),
		)
		return press_site, consent_name, opened["ticket"]

	def test_fixtures_grant_user_impersonate_to_dedicated_support_role(self) -> None:
		"""`user_impersonate` is granted only to `PLT Support Session` as a `platform_core` fixture."""
		self.assertTrue(ROLE_FIXTURE_PATH.is_file(), "fixtures/role.json is missing")
		roles = json.loads(ROLE_FIXTURE_PATH.read_text(encoding="utf-8"))
		by_name = {entry["name"]: entry for entry in roles}
		self.assertIn(SUPPORT_SESSION_ROLE, by_name)
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["doctype"], "Role")
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["role_name"], SUPPORT_SESSION_ROLE)
		self.assertEqual(by_name[SUPPORT_SESSION_ROLE]["disabled"], 0)

		self.assertTrue(CUSTOM_DOCPERM_FIXTURE_PATH.is_file(), "fixtures/custom_docperm.json is missing")
		docperms = json.loads(CUSTOM_DOCPERM_FIXTURE_PATH.read_text(encoding="utf-8"))
		impersonate_rows = [
			row
			for row in docperms
			if row.get("doctype") == "Custom DocPerm"
			and row.get("parent") == "User"
			and row.get("role") == SUPPORT_SESSION_ROLE
		]
		self.assertEqual(len(impersonate_rows), 1)
		perm_row = impersonate_rows[0]
		self.assertEqual(perm_row.get("impersonate"), 1)
		self.assertEqual(perm_row.get("permlevel"), 0)
		self.assertEqual(perm_row.get("if_owner"), 0)
		for disallowed_right in (
			"read",
			"write",
			"create",
			"delete",
			"submit",
			"cancel",
			"amend",
			"report",
			"export",
			"import",
			"share",
			"print",
			"email",
			"select",
		):
			self.assertEqual(perm_row.get(disallowed_right, 0), 0, disallowed_right)

		hooks_tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
		hooks_map = {
			stmt.targets[0].id: ast.literal_eval(stmt.value)
			for stmt in hooks_tree.body
			if isinstance(stmt, ast.Assign)
			and len(stmt.targets) == 1
			and isinstance(stmt.targets[0], ast.Name)
			and stmt.targets[0].id
			in {"fixtures", "override_whitelisted_methods", "website_user_allowed_methods", "doc_events"}
		}
		fixture_dts = {entry["dt"] if isinstance(entry, dict) else entry for entry in hooks_map["fixtures"]}
		self.assertIn("Role", fixture_dts)
		self.assertIn("Custom DocPerm", fixture_dts)
		self.assertEqual(
			hooks_map["override_whitelisted_methods"].get("frappe.core.doctype.user.user.impersonate"),
			"platform_core.api.auth.impersonate",
		)
		self.assertIn(
			"platform_core.api.auth.grant_impersonation_consent",
			hooks_map["website_user_allowed_methods"],
		)
		self.assertIn(
			"platform_core.api.auth.revoke_impersonation_consent",
			hooks_map["website_user_allowed_methods"],
		)

	def test_cc_p231_a_consented_impersonation_records_support_session_and_operator_on_write(self) -> None:
		"""CC-P231-A: consented impersonation opens and operator writes record the support session and operator."""
		start_clock = datetime(2026, 12, 26, 14, 0, 0)
		site_name = "cc-p231-a.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)

		# 1. Support operator redeems the Press ticket to open the active support session.
		def open_support(frappe_mod, _support_mod, _impersonation_mod):
			reply = importlib.import_module("platform_core.api.auth").start_support_session(ticket)
			return reply, frappe_mod.session.sid

		started_reply, support_sid = tenant_site.run(open_support)
		self.assertEqual(started_reply["user"], SUPPORT_LOCAL_USER)
		support_session_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))
		support_record = tenant_site.tables[SUPPORT_SESSION_DOCTYPE][support_session_id]
		self.assertIn("user_impersonate", support_record["scope"])

		# 2. Without the target user's own consent, impersonation is refused.
		with self.assertRaises(PermissionError) as without_consent:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=support_sid,
				payload={"user": TARGET_MEMBER_USER, "reason": "Fiktif fatura taslagi incelemesi"},
			)
		self.assertEqual(getattr(without_consent.exception, "http_status_code", None), 403)
		self.assertEqual(tenant_site.active_sessions[support_sid]["user"], SUPPORT_LOCAL_USER)

		# 3. The target user signs in on their own session and explicitly grants impersonation consent.
		member_sid = tenant_site.open_user_session(TARGET_MEMBER_USER)
		consent_grant = tenant_site.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid,
			payload={"support_session": support_session_id, "expires_in": 1800},
		)
		self.assertEqual(consent_grant["target_user"], TARGET_MEMBER_USER)
		self.assertEqual(consent_grant["support_session"], support_session_id)
		self.assertEqual(consent_grant["status"], "Active")

		# 4. Support operator opens the consented impersonation session via Frappe's impersonate path.
		def start_impersonation(frappe_mod, _support_mod, _impersonation_mod):
			resolved = frappe_mod.override_whitelisted_method("frappe.core.doctype.user.user.impersonate")
			mod_name, _dot, fn_name = resolved.rpartition(".")
			outcome = getattr(importlib.import_module(mod_name), fn_name)(
				user=TARGET_MEMBER_USER,
				reason="Fiktif siparis notu duzeltmesi",
			)
			return outcome, frappe_mod.session.sid, copy.deepcopy(frappe_mod.session)

		impersonate_reply, impersonated_sid, impersonated_session = tenant_site.run(
			start_impersonation,
			sid=support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "Fiktif siparis notu duzeltmesi"},
			run_auth_hooks=True,
		)
		self.assertNotEqual(impersonated_sid, support_sid)
		self.assertEqual(impersonate_reply["user"], TARGET_MEMBER_USER)
		self.assertEqual(impersonate_reply["support_session"], support_session_id)
		self.assertNotEqual(impersonated_session["user"], "Administrator")
		self.assertEqual(impersonated_session["data"]["impersonated_by"], SUPPORT_LOCAL_USER)
		self.assertEqual(impersonated_session["data"]["support_session"], support_session_id)
		self.assertEqual(impersonated_session["data"]["operator_subject"], OPERATOR_SUBJECT)

		# 5. Operator performs an insert and an update during the impersonation session.
		def perform_writes(frappe_mod, _support_mod, _impersonation_mod) -> str:
			todo_doc = frappe_mod.get_doc(
				{
					"doctype": "ToDo",
					"description": "CC-P231 fiktif kayit olusturma",
					"status": "Open",
				}
			)
			todo_doc.insert()
			loaded_todo = frappe_mod.get_doc("ToDo", todo_doc.name)
			loaded_todo.description = "CC-P231 fiktif kayit guncelleme"
			loaded_todo.save()
			return todo_doc.name

		written_todo_name = tenant_site.run(
			perform_writes,
			sid=impersonated_sid,
			path="/api/resource/ToDo",
			method="POST",
			run_auth_hooks=True,
		)

		# 6. Verify the site's audit records show the operator's writes together with the support session.
		todo_write_logs = [
			row
			for row in tenant_site.tables["Activity Log"].values()
			if row.get("reference_doctype") == "ToDo" and row.get("reference_name") == written_todo_name
		]
		self.assertEqual(len(todo_write_logs), 2)
		logged_actions = set()
		for audit_row in todo_write_logs:
			self.assertEqual(audit_row["user"], TARGET_MEMBER_USER)
			self.assertEqual(audit_row["operation"], "Impersonate Write")
			self.assertIn(support_session_id, audit_row["subject"])
			self.assertIn(OPERATOR_SUBJECT, audit_row["subject"])
			detail_payload = json.loads(audit_row["content"])
			self.assertEqual(detail_payload["event"], "impersonated_write")
			self.assertEqual(detail_payload["support_session"], support_session_id)
			self.assertEqual(detail_payload["consent"], consent_name)
			self.assertEqual(detail_payload["operator_issuer"], OPERATOR_ISSUER)
			self.assertEqual(detail_payload["operator_subject"], OPERATOR_SUBJECT)
			self.assertEqual(detail_payload["keycloak_session_id"], KEYCLOAK_SESSION_ID)
			self.assertEqual(detail_payload["impersonated_by"], SUPPORT_LOCAL_USER)
			self.assertEqual(detail_payload["acting_as"], TARGET_MEMBER_USER)
			logged_actions.add(detail_payload["action"])
		self.assertEqual(logged_actions, {"insert", "update"})

		# Also verify the panel's `list_audit_records` endpoint exposes the write with the session ID.
		admin_sid = tenant_site.open_user_session(TENANT_ADMIN_USER)
		audit_page = tenant_site.run(
			lambda _frappe, _sup, _imp: importlib.import_module(
				"platform_core.api.access"
			).list_audit_records(
				record_type="Activity Log",
				user=TARGET_MEMBER_USER,
				reference_doctype="ToDo",
			),
			sid=admin_sid,
			path="/api/method/platform_core.api.access.list_audit_records",
			method="GET",
			form_dict={
				"record_type": "Activity Log",
				"user": TARGET_MEMBER_USER,
				"reference_doctype": "ToDo",
			},
		)
		self.assertEqual(len(audit_page["records"]), 2)
		for listed_row in audit_page["records"]:
			self.assertEqual(listed_row["action"], "Impersonate Write")
			self.assertEqual(listed_row["reference_name"], written_todo_name)
			self.assertIn(support_session_id, listed_row["details"] or "")
			self.assertIn(OPERATOR_SUBJECT, listed_row["details"] or "")

		# Version diff also records impersonated_by and audit_user.
		version_rows = list(tenant_site.tables["Version"].values())
		self.assertEqual(len(version_rows), 1)
		version_diff = json.loads(version_rows[0]["data"])
		self.assertEqual(version_diff["impersonated_by"], SUPPORT_LOCAL_USER)
		self.assertIn(support_session_id, version_diff["audit_user"])

	def test_cc_p231_b_system_manager_target_user_is_refused(self) -> None:
		"""CC-P231-B: when the target user is a System Manager (or Administrator), the server refuses."""
		start_clock = datetime(2026, 12, 26, 15, 0, 0)
		site_name = "cc-p231-b.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: ["user_impersonate"]},
		)

		def open_support(frappe_mod, _support_mod, _impersonation_mod):
			importlib.import_module("platform_core.api.auth").start_support_session(ticket)
			return frappe_mod.session.sid

		support_sid = tenant_site.run(open_support)
		support_session_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))

		# 1. A System Manager cannot even grant impersonation consent for their own account.
		sysmgr_sid = tenant_site.open_user_session(SYSTEM_MANAGER_USER)
		with self.assertRaises(PermissionError) as consent_refused:
			tenant_site.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=sysmgr_sid,
				payload={"support_session": support_session_id, "expires_in": 900},
			)
		self.assertEqual(getattr(consent_refused.exception, "http_status_code", None), 403)

		# 2. Direct impersonation call targeting System Manager or Administrator is refused.
		for privileged_target in (SYSTEM_MANAGER_USER, "Administrator"):
			with self.subTest(target=privileged_target):
				with self.assertRaises(PermissionError) as refused:
					tenant_site.call_rpc(
						"frappe.core.doctype.user.user.impersonate",
						sid=support_sid,
						payload={"user": privileged_target, "reason": "Yetkili hesap denemesi"},
					)
				self.assertEqual(getattr(refused.exception, "http_status_code", None), 403)

		# 3. Even if a regular user consented first and was promoted to System Manager before impersonate,
		#    the server still rechecks roles and refuses impersonation.
		promoted_sid = tenant_site.open_user_session(SECOND_MEMBER_USER)
		tenant_site.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=promoted_sid,
			payload={"support_session": support_session_id, "expires_in": 900},
		)
		tenant_site.users[SECOND_MEMBER_USER]["roles"] = ["Employee", "System Manager"]
		with self.assertRaises(PermissionError) as promoted_refused:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=support_sid,
				payload={"user": SECOND_MEMBER_USER, "reason": "Sonradan yetki alan hesap"},
			)
		self.assertEqual(getattr(promoted_refused.exception, "http_status_code", None), 403)
		self.assertEqual(tenant_site.active_sessions[support_sid]["user"], SUPPORT_LOCAL_USER)

	def test_cc_p231_c_revoking_consent_ends_impersonation_session_on_server(self) -> None:
		"""CC-P231-C: revoking consent ends the impersonation session on the server; next request gets 401 or 403."""
		start_clock = datetime(2026, 12, 26, 16, 0, 0)

		# Case 1: target user revokes their impersonation consent on the tenant site.
		site_target_revoke = "cc-p231-c-hedef.example.test"
		press_1, consent_1, ticket_1 = self._open_press_ticket(site_target_revoke, start_clock)
		tenant_1 = _TenantImpersonationTrialSite(
			site_name=site_target_revoke,
			press_harness=press_1,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_1: ["user_impersonate"]},
		)
		support_sid_1 = tenant_1.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket_1),
				frappe_mod.session.sid,
			)[1]
		)
		sup_record_1 = next(iter(tenant_1.tables[SUPPORT_SESSION_DOCTYPE]))
		member_sid_1 = tenant_1.open_user_session(TARGET_MEMBER_USER)
		tenant_1.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=member_sid_1,
			payload={"support_session": sup_record_1, "expires_in": 1800},
		)
		impersonated_sid_1 = tenant_1.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(
					user=TARGET_MEMBER_USER,
					reason="CC-P231-C hedef kullanici riza iptali",
				),
				frappe_mod.session.sid,
			)[1],
			sid=support_sid_1,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "CC-P231-C hedef kullanici riza iptali"},
			run_auth_hooks=True,
		)
		# Active before revocation.
		active_user_before = tenant_1.run(
			lambda frappe_mod, _s, _i: frappe_mod.session.user,
			sid=impersonated_sid_1,
			path="/api/method/frappe.auth.get_logged_user",
			method="GET",
			run_auth_hooks=True,
		)
		self.assertEqual(active_user_before, TARGET_MEMBER_USER)

		# Target user withdraws consent.
		revoked_reply = tenant_1.call_rpc(
			"platform_core.api.auth.revoke_impersonation_consent",
			sid=member_sid_1,
			payload={"support_session": sup_record_1},
		)
		self.assertEqual(revoked_reply["status"], "Revoked")
		self.assertNotIn(impersonated_sid_1, tenant_1.active_sessions)

		# Next request on the impersonated session cookie returns 401 or 403.
		with self.assertRaises(Exception) as next_req_1:
			tenant_1.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid_1,
				path="/api/method/platform_core.api.auth.get_csrf_token",
				method="GET",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(next_req_1.exception, "http_status_code", None), {401, 403})

		# Even if an in-flight worker still held the session dictionary before cache flush, auth_hooks refuses with 403.
		with self.assertRaises(Exception) as inflight_req_1:
			tenant_1.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=impersonated_sid_1,
				user=TARGET_MEMBER_USER,
				path="/api/resource/ToDo",
				method="POST",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(inflight_req_1.exception, "http_status_code", None), {401, 403})

		# Case 2: customer owner revokes the Press support consent while impersonation is open.
		site_press_revoke = "cc-p231-c-press.example.test"
		second_press, second_consent, second_ticket = self._open_press_ticket(site_press_revoke, start_clock)
		second_tenant = _TenantImpersonationTrialSite(
			site_name=site_press_revoke,
			press_harness=second_press,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={second_consent: ["user_impersonate"]},
		)
		second_support_sid = second_tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(second_ticket),
				frappe_mod.session.sid,
			)[1]
		)
		second_sup_record = next(iter(second_tenant.tables[SUPPORT_SESSION_DOCTYPE]))
		second_member_sid = second_tenant.open_user_session(TARGET_MEMBER_USER)
		second_tenant.call_rpc(
			"platform_core.api.auth.grant_impersonation_consent",
			sid=second_member_sid,
			payload={"support_session": second_sup_record, "expires_in": 1800},
		)
		second_impersonated_sid = second_tenant.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").impersonate(
					user=TARGET_MEMBER_USER,
					reason="CC-P231-C Press destek izni iptali",
				),
				frappe_mod.session.sid,
			)[1],
			sid=second_support_sid,
			path="/api/method/frappe.core.doctype.user.user.impersonate",
			method="POST",
			form_dict={"user": TARGET_MEMBER_USER, "reason": "CC-P231-C Press destek izni iptali"},
			run_auth_hooks=True,
		)

		second_tenant.advance(120)
		second_press.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-231",
			lambda api_mod, _svc: api_mod.revoke_access(name=second_consent),
		)
		expected_end_time = second_tenant.current_datetime()
		with self.assertRaises(Exception) as second_next_req:
			second_tenant.run(
				lambda frappe_mod, _s, _i: frappe_mod.session.user,
				sid=second_impersonated_sid,
				path="/api/resource/ToDo",
				method="GET",
				run_auth_hooks=True,
			)
		self.assertIn(getattr(second_next_req.exception, "http_status_code", None), {401, 403})
		self.assertNotIn(second_impersonated_sid, second_tenant.active_sessions)
		self.assertEqual(
			second_tenant.tables[SUPPORT_SESSION_DOCTYPE][second_sup_record]["ended_at"],
			expected_end_time,
		)

	def test_impersonation_requires_active_support_session_and_impersonation_scope(self) -> None:
		"""Without an active support session AND the `user_impersonate` scope, impersonation is denied."""
		start_clock = datetime(2026, 12, 26, 17, 0, 0)
		site_name = "cc-p231-kapsam.example.test"
		press_site, consent_name, ticket = self._open_press_ticket(site_name, start_clock)
		# Read-only record scope WITHOUT user_impersonate.
		tenant_site = _TenantImpersonationTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
			scopes_by_consent={consent_name: []},
			records_by_consent={consent_name: {"doctype": "ToDo", "name": "CC-P231-OKUMA-1"}},
		)

		# 1. Administrator, System Manager or regular user without an active support session cannot impersonate.
		for non_support_actor in ("Administrator", SYSTEM_MANAGER_USER, TARGET_MEMBER_USER):
			actor_sid = tenant_site.open_user_session(non_support_actor)
			with self.subTest(actor=non_support_actor):
				with self.assertRaises(PermissionError) as refused:
					tenant_site.call_rpc(
						"frappe.core.doctype.user.user.impersonate",
						sid=actor_sid,
						payload={"user": SECOND_MEMBER_USER, "reason": "Oturumsuz temsil denemesi"},
					)
				self.assertEqual(getattr(refused.exception, "http_status_code", None), 403)

		# 2. Active support session with only read-only record scope (no user_impersonate scope) is refused.
		readonly_support_sid = tenant_site.run(
			lambda frappe_mod, _s, _i: (
				importlib.import_module("platform_core.api.auth").start_support_session(ticket),
				frappe_mod.session.sid,
			)[1]
		)
		readonly_sup_id = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]))
		member_sid = tenant_site.open_user_session(TARGET_MEMBER_USER)
		with self.assertRaises(PermissionError) as grant_without_scope:
			tenant_site.call_rpc(
				"platform_core.api.auth.grant_impersonation_consent",
				sid=member_sid,
				payload={"support_session": readonly_sup_id, "expires_in": 900},
			)
		self.assertEqual(getattr(grant_without_scope.exception, "http_status_code", None), 403)

		with self.assertRaises(PermissionError) as impersonate_without_scope:
			tenant_site.call_rpc(
				"frappe.core.doctype.user.user.impersonate",
				sid=readonly_support_sid,
				payload={"user": TARGET_MEMBER_USER, "reason": "Kapsamsiz temsil denemesi"},
			)
		self.assertEqual(getattr(impersonate_without_scope.exception, "http_status_code", None), 403)

	def test_impersonation_service_accepts_constructor_injected_collaborators(self) -> None:
		"""`SupportImpersonationService` runs purely through constructor-injected collaborators."""
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		from platform_core.identity import impersonation

		now = [2_000_000.0]
		audit_events: list[dict[str, object]] = []
		ended_sessions: list[tuple[str, str]] = []

		consent_store = impersonation.InMemoryImpersonationConsentStore()

		class FakeGateway:
			def __init__(self) -> None:
				self.actor = TARGET_MEMBER_USER
				self.sid = "member-sid"
				self.impersonated_by: str | None = None
				self.support_records = {
					"plt-sup-1": impersonation.SupportSessionSnapshot(
						record_name="plt-sup-1",
						site="cc-p231-unit.example.test",
						press_consent="SA-UNIT-1",
						consent_version=1,
						operator_issuer=OPERATOR_ISSUER,
						operator_subject=OPERATOR_SUBJECT,
						keycloak_session_id=KEYCLOAK_SESSION_ID,
						scopes=("user_impersonate",),
						expires_at=now[0] + 3600,
						ended=False,
					)
				}
				self.active_bindings = {
					"sup-sid": impersonation.ActiveSupportBinding(
						sid="sup-sid",
						site="cc-p231-unit.example.test",
						support_user=SUPPORT_LOCAL_USER,
						record_name="plt-sup-1",
						press_consent="SA-UNIT-1",
						consent_version=1,
						session_key="k" * 43,
						operator_issuer=OPERATOR_ISSUER,
						operator_subject=OPERATOR_SUBJECT,
						keycloak_session_id=KEYCLOAK_SESSION_ID,
						scopes=("user_impersonate",),
						ends_at=now[0] + 3600,
					)
				}
				self.impersonation_bindings: dict[str, impersonation.ActiveImpersonationBinding] = {}
				self.roles = {
					SUPPORT_LOCAL_USER: (SUPPORT_SESSION_ROLE,),
					TARGET_MEMBER_USER: ("Employee",),
					SYSTEM_MANAGER_USER: ("System Manager",),
				}

			def current_site(self) -> str:
				return "cc-p231-unit.example.test"

			def current_user(self) -> str:
				return self.actor

			def current_sid(self) -> str:
				return self.sid

			def current_impersonator(self) -> str | None:
				return self.impersonated_by

			def has_authorization_header(self) -> bool:
				return False

			def is_forbidden_impersonated_request(self) -> bool:
				return False

			def configured_support_user(self) -> str:
				return SUPPORT_LOCAL_USER

			def user_enabled(self, user: str) -> bool:
				return user in self.roles

			def roles_of(self, user: str) -> tuple[str, ...]:
				return self.roles.get(user, ())

			def has_impersonate_permission(self, user: str) -> bool:
				return SUPPORT_SESSION_ROLE in self.roles.get(user, ())

			def member_allowed_on_site(self, user: str) -> bool:
				return user in {TARGET_MEMBER_USER, SYSTEM_MANAGER_USER}

			def get_support_session(self, record_name: str):
				return self.support_records.get(record_name)

			def get_active_support_binding(self, sid: str):
				return self.active_bindings.get(sid)

			def save_impersonation_binding(self, binding: impersonation.ActiveImpersonationBinding) -> None:
				self.impersonation_bindings[binding.sid] = binding

			def get_impersonation_binding(self, sid: str):
				return self.impersonation_bindings.get(sid)

			def persist_records(self) -> None:
				pass

			def list_impersonation_sids_for_consent(self, consent_id: str) -> tuple[str, ...]:
				return tuple(
					b.sid for b in self.impersonation_bindings.values() if b.user_consent_id == consent_id
				)

			def switch_to_impersonated_session(
				self,
				*,
				previous_sid: str,
				target_user: str,
				support_user: str,
				support_session: str,
				operator_issuer: str,
				operator_subject: str,
				keycloak_session_id: str,
				reason: str,
			) -> str:
				self.active_bindings.pop(previous_sid, None)
				self.actor = target_user
				self.sid = "imp-sid-1"
				self.impersonated_by = support_user
				return self.sid

			def terminate_impersonated_session(
				self,
				sid: str,
				*,
				reason: str,
				stamp_support_session_end: str | None = None,
				ended_at: float | None = None,
			) -> None:
				self.impersonation_bindings.pop(sid, None)
				ended_sessions.append((sid, reason))

			def deny(self, message: str) -> None:
				raise PermissionError(message)

		gateway = FakeGateway()
		service = impersonation.SupportImpersonationService(
			consent_store=consent_store,
			session_gateway=gateway,
			press_verifier=lambda session_key, site_name: {"consent": "SA-UNIT-1", "expires_in": 1800},
			audit_recorder=lambda payload: audit_events.append(payload),
			clock=lambda: now[0],
		)

		granted = service.grant_consent(support_session="plt-sup-1", expires_in=600)
		self.assertEqual(granted["status"], "Active")

		gateway.actor = SUPPORT_LOCAL_USER
		gateway.sid = "sup-sid"
		with self.assertRaises(PermissionError):
			service.impersonate(user=SYSTEM_MANAGER_USER, reason="Sistem yoneticisi testi")

		opened = service.impersonate(user=TARGET_MEMBER_USER, reason=" Riza ile inceleme ")
		self.assertEqual(opened["user"], TARGET_MEMBER_USER)
		self.assertEqual(gateway.sid, "imp-sid-1")

		service.record_write(SimpleNamespace(doctype="ToDo", name="TODO-UNIT-1"), action="insert")
		write_events = [ev for ev in audit_events if ev.get("event") == "impersonated_write"]
		self.assertEqual(len(write_events), 1)
		self.assertEqual(write_events[0]["support_session"], "plt-sup-1")
		self.assertEqual(write_events[0]["operator_subject"], OPERATOR_SUBJECT)

		gateway.actor = TARGET_MEMBER_USER
		gateway.sid = "member-sid"
		gateway.impersonated_by = None
		service.revoke_consent(support_session="plt-sup-1")
		self.assertEqual(ended_sessions, [("imp-sid-1", "Impersonation consent revoked")])

	def test_turkish_translations_exist_for_all_impersonation_messages(self) -> None:
		"""Every user-visible impersonation string and role label has a Turkish row in `tr.csv`."""
		import csv
		import re

		catalog_path = PACKAGE / "translations" / "tr.csv"
		with catalog_path.open(encoding="utf-8", newline="") as handle:
			rows = {(row[0], row[2]) for row in csv.reader(handle) if len(row) == 3 and row[1]}

		self.assertIn((SUPPORT_SESSION_ROLE, ""), rows)
		impersonation_src = "".join(p.read_text("utf-8") for p in PACKAGE.glob("identity/impersonation*.py"))
		deny_messages = set(re.findall(r'\.deny\(\s*"([^"]+)"\s*\)', impersonation_src))
		direct_messages = set(
			re.findall(
				r'_\(\s*"([^"]+)",\s*context=(?:TRANSLATION_CONTEXT|"platform_core\.identity")\s*\)',
				impersonation_src,
			)
		)
		expected_pairs = {(msg, "platform_core.identity") for msg in (deny_messages | direct_messages)}
		self.assertTrue(expected_pairs)
		self.assertEqual(expected_pairs - rows, set())


if __name__ == "__main__":
	unittest.main()
