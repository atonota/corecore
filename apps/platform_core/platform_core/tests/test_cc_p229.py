# SPDX-License-Identifier: MIT
"""CC-P229: durable immutable tenant support session record bound to operator identity and consent.

Expected behaviour from task CC-P229 (SA-27):

- Press stamps the support operator's verified Keycloak `iss` and `sub` onto the `Support Access`
  consent record and binds the operator's active Keycloak session ID to the single-use ticket.
- Opening a consented tenant support session writes a durable `PLT Support Session` record on the
  tenant site carrying the consent version, operator `iss` and `sub`, Keycloak session ID, record
  scope, start time and end time.
- `PLT Support Session` is registered in the immutable append-only audit types list
  (`CORE_AUDIT_DOCTYPES` and `ai_write_closed_doctypes`).
- CC-P229-A: an operator opens a consented support session on an isolated `cc-p229` trial site;
  the persisted `PLT Support Session` record shows the operator (`iss`, `sub`, Keycloak session ID)
  and the approved record scope.
- CC-P229-B: the customer revokes consent (and, in a separate trial site, consent expires); the
  `PLT Support Session` record records the end timestamp (`ended_at`).
- CC-P229-C: an administrator attempts to modify, rename, delete or forge the `PLT Support Session`
  record; every modification attempt is rejected on the server and the stored record is unchanged.
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import unittest
from datetime import datetime, timedelta

from platform_core.tests.cc_p229_press_harness import _PressConsentHarnesses
from platform_core.tests.cc_p229_tenant_site import _TenantTrialSite
from platform_core.tests.cc_p229_trial_doubles import (
	APPROVED_SCOPE_RECORD,
	CUSTOMER_OWNER,
	KEYCLOAK_SESSION_ID,
	OPERATOR_ISSUER,
	OPERATOR_SUBJECT,
	OPERATOR_USER,
	PACKAGE,
	PRESS_PACKAGE,
	PRESS_SUPPORT_CUSTOM_JSON,
	REPO_ROOT,
	SUPPORT_LOCAL_USER,
	SUPPORT_SESSION_DOCTYPE,
	SUPPORT_SESSION_JSON,
	TENANT_ADMIN_USER,
	_AttrDict,
	_build_module,
	_HttpReply,
	_TrialCache,
)


class TestCCP229SupportSessionRecord(unittest.TestCase):
	"""End-to-end verification of CC-P229 in isolated cc-p229 trial sites."""

	def _open_approved_ticket(self, site_name: str, start_clock: datetime) -> tuple[_PressConsentHarnesses, str, str]:
		press_site = _PressConsentHarnesses(site_name=site_name, initial_clock=start_clock)
		created, _request_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-op-1",
			lambda api_mod, _svc: api_mod.request_access(
				site=site_name,
				reason="CC-P229 fiktif yedekleme kaydi incelemesi",
			),
		)
		consent_name = created["name"]
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-1",
			lambda api_mod, _svc: api_mod.approve_access(name=consent_name, allowed_for="3"),
		)
		opened, _ticket_headers = press_site.install_and_call(
			OPERATOR_USER,
			"press-cookie-sid-op-1",
			lambda api_mod, _svc: api_mod.open_tenant_session(name=consent_name),
		)
		return press_site, consent_name, opened["ticket"]

	def test_cc_p229_a_operator_opens_consented_session_and_persists_operator_and_scope(self) -> None:
		"""CC-P229-A: opening a consented support session writes operator iss/sub, Keycloak sid and scope."""
		start_clock = datetime(2026, 12, 26, 9, 0, 0)
		site_name = "cc-p229-a.example.test"
		press_site, consent_name, ticket = self._open_approved_ticket(site_name, start_clock)

		consent_doc = press_site.consents[consent_name]
		self.assertEqual(consent_doc.get("custom_ptr_operator_issuer"), OPERATOR_ISSUER)
		self.assertEqual(consent_doc.get("custom_ptr_operator_subject"), OPERATOR_SUBJECT)
		self.assertEqual(consent_doc.get("custom_ptr_consent_version"), 1)

		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		opened_reply = tenant_site.run(
			lambda _frappe, _support_mod: importlib.import_module(
				"platform_core.api.auth"
			).start_support_session(ticket)
		)
		self.assertEqual(opened_reply["user"], SUPPORT_LOCAL_USER)
		self.assertEqual(opened_reply["expires_in"], 3 * 3600)

		saved_rows = list(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values())
		self.assertEqual(len(saved_rows), 1)
		saved = saved_rows[0]
		self.assertEqual(saved["consent"], consent_name)
		self.assertEqual(saved["consent_version"], 1)
		self.assertEqual(saved["operator_issuer"], OPERATOR_ISSUER)
		self.assertEqual(saved["operator_subject"], OPERATOR_SUBJECT)
		self.assertEqual(saved["keycloak_session_id"], KEYCLOAK_SESSION_ID)
		self.assertEqual(saved["scope"], "ToDo/CC-P229-GOREV-1")
		self.assertEqual(saved["started_at"], start_clock)
		self.assertEqual(saved["expires_at"], start_clock + timedelta(hours=3))
		self.assertIsNone(saved.get("ended_at"))
		serialized = json.dumps(saved, default=str)
		self.assertNotIn(ticket, serialized)
		self.assertNotIn("tenant-cookie-sid-1", serialized)

	def test_cc_p229_b_customer_revocation_and_expiry_write_end_time(self) -> None:
		"""CC-P229-B: customer revocation and consent expiry stamp ended_at on the support session record."""
		start_clock = datetime(2026, 12, 26, 10, 0, 0)
		revocation_site_name = "cc-p229-b-iptal.example.test"
		press_site, consent_name, ticket = self._open_approved_ticket(revocation_site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=revocation_site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		tenant_site.run(lambda _frappe, support_mod: support_mod.start(ticket))

		tenant_site.advance(120)
		tenant_site.run(
			lambda _frappe, support_mod: support_mod.check_request(),
			user=SUPPORT_LOCAL_USER,
			sid="tenant-cookie-sid-1",
			path="/api/resource/ToDo/CC-P229-GOREV-1",
			method="GET",
		)
		active_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertIsNone(active_row.get("ended_at"))

		tenant_site.advance(180)
		press_site.install_and_call(
			CUSTOMER_OWNER,
			"press-cookie-sid-owner-1",
			lambda api_mod, _svc: api_mod.revoke_access(name=consent_name),
		)
		expected_revoked_end = tenant_site.current_datetime()
		with self.assertRaises(PermissionError):
			tenant_site.run(
				lambda _frappe, support_mod: support_mod.check_request(),
				user=SUPPORT_LOCAL_USER,
				sid="tenant-cookie-sid-1",
				path="/api/resource/ToDo/CC-P229-GOREV-1",
				method="GET",
			)
		revoked_row = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertEqual(revoked_row["ended_at"], expected_revoked_end)
		self.assertEqual(tenant_site.deleted_sessions, [("tenant-cookie-sid-1", "Support consent revoked")])

		# Separate isolated cc-p229 trial site for consent expiry.
		expiry_site_name = "cc-p229-b-sure.example.test"
		expiry_press, _expiry_consent, expiry_ticket = self._open_approved_ticket(expiry_site_name, start_clock)
		expiry_tenant = _TenantTrialSite(
			site_name=expiry_site_name,
			press_harness=expiry_press,
			initial_epoch=start_clock.timestamp(),
		)
		expiry_tenant.run(lambda _frappe, support_mod: support_mod.start(expiry_ticket))
		expiry_tenant.advance(3 * 3600)
		# Simulate Redis credential eviction at TTL while deadline/record history keys survive.
		expiry_tenant.cache.delete_value("plt_support_session:sid:tenant-cookie-sid-1")
		expected_expired_end = expiry_tenant.current_datetime()
		with self.assertRaises(PermissionError):
			expiry_tenant.run(
				lambda _frappe, support_mod: support_mod.check_request(),
				user=SUPPORT_LOCAL_USER,
				sid="tenant-cookie-sid-1",
				path="/api/resource/ToDo/CC-P229-GOREV-1",
				method="GET",
			)
		expired_row = next(iter(expiry_tenant.tables[SUPPORT_SESSION_DOCTYPE].values()))
		self.assertEqual(expired_row["ended_at"], expected_expired_end)
		self.assertEqual(expiry_tenant.deleted_sessions, [("tenant-cookie-sid-1", "Support consent expired")])

	def test_cc_p229_c_administrator_cannot_modify_rename_delete_or_forge_record(self) -> None:
		"""CC-P229-C: PLT Support Session is an immutable audit type; admin edits and deletes are refused."""
		start_clock = datetime(2026, 12, 26, 11, 0, 0)
		site_name = "cc-p229-c.example.test"
		press_site, _consent_name, ticket = self._open_approved_ticket(site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		tenant_site.run(lambda _frappe, support_mod: support_mod.start(ticket))
		record_name, before_tamper = next(iter(tenant_site.tables[SUPPORT_SESSION_DOCTYPE].items()))
		frozen_before = copy.deepcopy(before_tamper)

		def attempt_tamper(frappe_mod, _support_mod) -> None:
			from platform_core import version_check
			from platform_core.api import collection
			from platform_core.audit_history import CORE_AUDIT_DOCTYPES, AuditHistory

			self.assertIn(SUPPORT_SESSION_DOCTYPE, CORE_AUDIT_DOCTYPES)
			self.assertTrue(AuditHistory.for_runtime(frappe_mod).is_audit_doctype(SUPPORT_SESSION_DOCTYPE))

			frappe_mod.form_dict.update(
				doctype=SUPPORT_SESSION_DOCTYPE,
				name=record_name,
				values={"scope": "ToDo/BASKA-KAYIT"},
				version=str(before_tamper["modified"]),
			)
			with self.assertRaises(PermissionError):
				collection.save_record()

			with self.assertRaises(PermissionError):
				version_check.update_with_version(
					SUPPORT_SESSION_DOCTYPE,
					record_name,
					version=str(before_tamper["modified"]),
					values={"scope": "ToDo/BASKA-KAYIT"},
				)

			loaded = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			loaded.scope = "ToDo/BASKA-KAYIT"
			with self.assertRaises(PermissionError):
				loaded.save()

			loaded_for_rename = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			with self.assertRaises(PermissionError):
				loaded_for_rename.before_rename("old", "new")

			loaded_for_delete = frappe_mod.get_doc(SUPPORT_SESSION_DOCTYPE, record_name)
			with self.assertRaises(PermissionError):
				loaded_for_delete.delete()

			forged = frappe_mod.get_doc(
				{
					"doctype": SUPPORT_SESSION_DOCTYPE,
					"consent": "SA-SAHTE-1",
					"consent_version": 1,
					"operator_issuer": OPERATOR_ISSUER,
					"operator_subject": OPERATOR_SUBJECT,
					"keycloak_session_id": KEYCLOAK_SESSION_ID,
					"scope": "ToDo/CC-P229-GOREV-1",
					"started_at": start_clock,
					"expires_at": start_clock + timedelta(hours=1),
				}
			)
			with self.assertRaises(PermissionError):
				forged.insert()

		for admin_actor in ("Administrator", TENANT_ADMIN_USER):
			with self.subTest(admin_actor=admin_actor):
				tenant_site.run(attempt_tamper, user=admin_actor, sid="admin-sid-1")

		self.assertEqual(list(tenant_site.tables[SUPPORT_SESSION_DOCTYPE]), [record_name])
		self.assertEqual(tenant_site.tables[SUPPORT_SESSION_DOCTYPE][record_name], frozen_before)

	def test_doctype_definition_hooks_and_press_custom_fields_exist(self) -> None:
		"""Verify on-disk DocType schema, AI write closure, and Press Support Access operator fields."""
		self.assertTrue(SUPPORT_SESSION_JSON.is_file(), "PLT Support Session DocType JSON is missing")
		definition = json.loads(SUPPORT_SESSION_JSON.read_text(encoding="utf-8"))
		self.assertEqual(definition["name"], SUPPORT_SESSION_DOCTYPE)
		self.assertEqual(definition["module"], "Identity")
		fields = {entry["fieldname"]: entry for entry in definition["fields"]}
		for required_field in (
			"consent",
			"consent_version",
			"operator_issuer",
			"operator_subject",
			"keycloak_session_id",
			"scope",
			"started_at",
			"expires_at",
			"ended_at",
		):
			self.assertIn(required_field, fields)
			self.assertEqual(fields[required_field].get("read_only"), 1)
			self.assertTrue(fields[required_field].get("description", "").strip())

		for perm in definition.get("permissions", ()):
			self.assertEqual(perm.get("create", 0), 0)
			self.assertEqual(perm.get("write", 0), 0)
			self.assertEqual(perm.get("delete", 0), 0)

		hooks_tree = ast.parse((PACKAGE / "hooks.py").read_text(encoding="utf-8"))
		closed_doctypes: list[str] = []
		for stmt in hooks_tree.body:
			if isinstance(stmt, ast.Assign) and [ast.unparse(t) for t in stmt.targets] == ["ai_write_closed_doctypes"]:
				closed_doctypes = ast.literal_eval(stmt.value)
		self.assertIn(SUPPORT_SESSION_DOCTYPE, closed_doctypes)

		press_custom = json.loads(PRESS_SUPPORT_CUSTOM_JSON.read_text(encoding="utf-8"))
		press_fields = {entry["fieldname"]: entry for entry in press_custom["custom_fields"]}
		self.assertIn("custom_ptr_operator_issuer", press_fields)
		self.assertIn("custom_ptr_operator_subject", press_fields)
		self.assertEqual(press_fields["custom_ptr_operator_issuer"]["read_only"], 1)
		self.assertEqual(press_fields["custom_ptr_operator_subject"]["read_only"], 1)

	def test_support_session_service_accepts_constructor_injected_collaborators(self) -> None:
		"""SupportSessionService takes its press caller, store and clocks via its constructor."""
		start_clock = datetime(2026, 12, 26, 12, 0, 0)
		site_name = "cc-p229-oop.example.test"
		press_site, consent_name, _unused_ticket = self._open_approved_ticket(site_name, start_clock)
		tenant_site = _TenantTrialSite(
			site_name=site_name,
			press_harness=press_site,
			initial_epoch=start_clock.timestamp(),
		)
		recorded_openings: list[object] = []
		recorded_endings: list[tuple[str | None, datetime]] = []

		class InMemorySessionStore:
			def record_start(self, opening) -> str:
				recorded_openings.append(opening)
				return "mem-sup-0001"

			def record_end(self, record_name: str | None, ended_at: datetime) -> None:
				recorded_endings.append((record_name, ended_at))

		def exercise(_frappe_mod, support_mod) -> None:
			fake_ticket = "t" * 43
			fake_session_key = "k" * 43

			def fake_press(method_name: str, payload: dict) -> dict:
				if method_name.endswith("redeem_tenant_session"):
					return {
						"consent": consent_name,
						"consent_version": 1,
						"operator_issuer": OPERATOR_ISSUER,
						"operator_subject": OPERATOR_SUBJECT,
						"keycloak_session_id": KEYCLOAK_SESSION_ID,
						"site": site_name,
						"expires_in": 900,
						"session_key": fake_session_key,
					}
				raise support_mod._ConsentRevokedError

			service = support_mod.SupportSessionService(
				press_caller=fake_press,
				session_store=InMemorySessionStore(),  # type: ignore[arg-type]
				clock=lambda: tenant_site.epoch,
				moment_clock=lambda epoch: datetime.fromtimestamp(epoch),
			)
			started = service.start(fake_ticket)
			self.assertEqual(started, {"user": SUPPORT_LOCAL_USER, "expires_in": 900})
			self.assertEqual(len(recorded_openings), 1)
			tenant_site.advance(60)
			with self.assertRaises(PermissionError):
				service.check_request()
			self.assertEqual(recorded_endings, [("mem-sup-0001", tenant_site.current_datetime())])

		tenant_site.run(exercise)


if __name__ == "__main__":
	unittest.main()
