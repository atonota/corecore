# SPDX-License-Identifier: MIT
"""CC-P346: idpass is the single source of truth for organisation membership.

Keycloak runs under idpass and is not a separate membership source. Frappe's
`PLT Organization Membership` record is derived from idpass solely by `identity-sync`:

- CC-P346-A: a user leaves the organisation in idpass. `identity-sync` closes the Frappe
  `PLT Organization Membership` record and revokes the user's corporate roles (`User` role
  profiles/roles and the derived `enterprise-sso-required` role) in the same transaction.
- CC-P346-B: an administrator tries to create, edit, rename or delete a Frappe
  `PLT Organization Membership` record by hand. Every manual modification is refused.
- CC-P346-C: the two sources diverge. `atonota-login compare-memberships` reports the
  differences and produces an approval-required remediation proposal that derives Frappe
  from idpass via `identity-sync`.

Each test runs on an isolated `cc-p346.localhost` trial site with a fake idpass Keycloak.
No live Keycloak is contacted.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

# Discovery from the tests folder imports this file as a top-level module; the helpers still resolve.
APP_ROOT = str(Path(__file__).resolve().parents[2])
if APP_ROOT not in sys.path:
	sys.path.insert(0, APP_ROOT)

from platform_core.tests.cc_p346_sync_clients import (
	DirectSyncTenantClient,
	NoOpPressClient,
	_load_atonota_login_cli,
)
from platform_core.tests.cc_p346_trial_site import (
	ADMIN_EMAIL,
	ATONOTA_LOGIN_ROOT,
	CORPORATE_PROFILE,
	CORPORATE_ROLES,
	DIFFERENCES_EXIT_CODE,
	ENTERPRISE_ROLE,
	ERROR_EXIT_CODE,
	IDENTITY_SYNC_ROOT,
	ISSUER,
	LINK_DOCTYPE,
	MEMBER_EMAIL,
	MEMBER_SUB,
	MEMBERSHIP_DOCTYPE,
	ONLY_IDPASS_SUB,
	ORG_ALIAS,
	ORG_ID,
	PACKAGE,
	POLICY_DOCTYPE,
	REAL_FRAPPE,
	REPO_ROOT,
	STAYING_EMAIL,
	STAYING_SUB,
	TENANT_NAME,
	TRIAL_SITE,
	UNUSED_BOOTSTRAP_FIELD,
	AttrDict,
	CCP346TrialSite,
	FakeIdpassKeycloak,
	FakePermissionError,
	FakeValidationError,
	TrialFrappeDocument,
	_has_real_frappe,
	_matches_filters,
)


class CCP346ProductTest(unittest.TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		oidc_verify_src = REPO_ROOT / "libs" / "oidc_verify" / "src"
		for extra_path in (PACKAGE.parent, IDENTITY_SYNC_ROOT, ATONOTA_LOGIN_ROOT, oidc_verify_src):
			if str(extra_path) not in sys.path:
				sys.path.insert(0, str(extra_path))
		cls.cli = _load_atonota_login_cli()

	def setUp(self) -> None:
		super().setUp()
		self.trial = CCP346TrialSite()
		self.idpass = FakeIdpassKeycloak()
		self._bind_product_modules()
		self.trial._get_doc(
			{"doctype": POLICY_DOCTYPE, "organization": ORG_ID, "enterprise_sso_required": 1}
		).insert(ignore_permissions=True)

	def _bind_product_modules(self) -> None:
		frappe_mod = self.trial.frappe
		frappe_utils = types.ModuleType("frappe.utils")
		frappe_utils.cint = lambda number: int(number or 0)
		frappe_utils.cstr = lambda text: "" if text is None else str(text)
		frappe_utils.get_datetime = lambda moment: moment
		frappe_utils.get_system_timezone = lambda: "Europe/Istanbul"
		frappe_utils.now_datetime = lambda: "2026-12-26T12:00:00"
		frappe_utils.time_diff_in_seconds = lambda _later, _earlier: 0
		frappe_utils.validate_email_address = lambda address: address if "@" in str(address) else ""
		frappe_mod.utils = frappe_utils

		doc_mod = types.ModuleType("frappe.model.document")

		class BaseDocument:
			def has_permission(self, permtype="read", *, debug=False, user=None):
				return True

		doc_mod.Document = BaseDocument
		rename_mod = types.ModuleType("frappe.model.rename_doc")
		rename_mod.rename_doc = lambda *_args, **_kw: None
		rate_mod = types.ModuleType("frappe.rate_limiter")
		rate_mod.rate_limit = lambda **_kw: lambda fn: fn
		sessions_mod = types.ModuleType("frappe.sessions")
		sessions_mod.clear_sessions = lambda user=None, **_kw: self.trial.cleared_sessions.append(str(user))
		sessions_mod.delete_session = lambda *_a, **_kw: None
		auth_mod = types.ModuleType("frappe.auth")
		auth_mod.clear_cookies = lambda: None
		shell_api_mod = types.ModuleType("platform_core.shell.api")
		shell_api_mod.forget_user_bootstrap = lambda _user: None
		shell_http_mod = types.ModuleType("platform_core.shell.http")
		shell_http_mod.require_session = lambda: None
		site_settings_mod = types.ModuleType("platform_core.identity.site_settings")
		site_settings_mod.issuer = lambda: ISSUER
		kc_session_mod = types.ModuleType("platform_core.identity.keycloak_session")
		kc_session_mod.ensure_active = lambda *_a, **_kw: True
		kc_session_mod.forget = lambda *_a, **_kw: None
		api_pkg = types.ModuleType("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]

		stand_ins = {
			"frappe": frappe_mod,
			"frappe.utils": frappe_utils,
			"frappe.auth": auth_mod,
			"frappe.model": types.ModuleType("frappe.model"),
			"frappe.model.document": doc_mod,
			"frappe.model.rename_doc": rename_mod,
			"frappe.rate_limiter": rate_mod,
			"frappe.sessions": sessions_mod,
			"platform_core.api": api_pkg,
			"platform_core.shell.api": shell_api_mod,
			"platform_core.shell.http": shell_http_mod,
			"platform_core.identity.site_settings": site_settings_mod,
			"platform_core.identity.keycloak_session": kc_session_mod,
		}
		saved_sys_modules = dict(sys.modules)
		saved_module_dicts = {
			loaded_mod: dict(loaded_mod.__dict__)
			for mod_name, loaded_mod in saved_sys_modules.items()
			if loaded_mod is not None
			and (
				mod_name in {"platform_core", "frappe"} or mod_name.startswith(("platform_core.", "frappe."))
			)
		}

		def restore() -> None:
			for current_name in list(sys.modules):
				if current_name not in saved_sys_modules:
					sys.modules.pop(current_name, None)
			sys.modules.update(saved_sys_modules)
			for loaded_mod, original_dict in saved_module_dicts.items():
				loaded_mod.__dict__.clear()
				loaded_mod.__dict__.update(original_dict)

		self.addCleanup(restore)

		isolated_prefixes = (
			"frappe.",
			"platform_core.identity.",
			"platform_core.api.",
			"platform_core.shell.",
		)
		isolated_exact = {
			"frappe",
			"platform_core.identity",
			"platform_core.api",
			"platform_core.shell",
			"platform_core.subscription",
		}
		for current_name in list(sys.modules):
			if current_name in isolated_exact or current_name.startswith(isolated_prefixes):
				sys.modules.pop(current_name, None)
		root_pkg = sys.modules.get("platform_core")
		if root_pkg is not None:
			for child_attr in ("identity", "api", "shell", "subscription"):
				root_pkg.__dict__.pop(child_attr, None)

		sys.modules.update(stand_ins)

		sign_in_stub = types.ModuleType("platform_core.identity.sign_in")

		class SignInRefusedError(Exception):
			def __init__(self, message: str) -> None:
				super().__init__(message)
				self.message = message

		def create_link(issuer: str, subject: str, user_name: str):
			return frappe_mod.get_doc(
				{"doctype": LINK_DOCTYPE, "issuer": issuer, "subject": subject, "user": user_name}
			).insert(ignore_permissions=True)

		sign_in_stub.SignInRefusedError = SignInRefusedError
		sign_in_stub.create_link = create_link
		sign_in_stub.guard_guest_request = lambda: None

		anonymization_stub = types.ModuleType("platform_core.identity.anonymization")
		anonymization_stub._with_retry = lambda step, payload: step(payload)

		def refuse_if_deleted(issuer: str, subject: str, *, candidate_user: str | None = None):
			link_name = frappe_mod.db.exists(LINK_DOCTYPE, {"issuer": issuer, "subject": subject})
			if not link_name:
				return None
			return frappe_mod.get_doc(LINK_DOCTYPE, link_name)

		anonymization_stub.refuse_if_deleted = refuse_if_deleted

		subscription_stub = types.ModuleType("platform_core.subscription")
		subscription_stub.membership_limit = lambda: None

		reconciliation_stub = types.ModuleType("platform_core.identity.reconciliation")
		reconciliation_stub.list_linked_identities = lambda *_a: {}

		extra_stubs = {
			"platform_core.identity.sign_in": sign_in_stub,
			"platform_core.identity.anonymization": anonymization_stub,
			"platform_core.subscription": subscription_stub,
			"platform_core.identity.company_switch": types.ModuleType(
				"platform_core.identity.company_switch"
			),
			"platform_core.identity.reconciliation": reconciliation_stub,
			"platform_core.identity.user_admin": types.ModuleType("platform_core.identity.user_admin"),
		}
		sys.modules.update(extra_stubs)

		self.trial.site_membership = importlib.import_module("platform_core.identity.site_membership")
		self.trial.enterprise_membership = importlib.import_module(
			"platform_core.identity.enterprise_membership"
		)
		self.trial.enterprise_sync = importlib.import_module("platform_core.identity.enterprise_sync")
		self.trial.provisioning = importlib.import_module("platform_core.identity.provisioning")
		self.trial.identity_endpoints = importlib.import_module("platform_core.api.identity")
		controller_mod = importlib.import_module(
			"platform_core.identity.doctype.plt_organization_membership.plt_organization_membership"
		)
		self.trial.membership_controller = controller_mod.PLTOrganizationMembership

	def _build_sync_processor(self, *, role_profiles: list[str] | None = None):
		from identity_sync.mapping import Tenant
		from identity_sync.pipeline import Processor
		from identity_sync.store import Store

		store = Store(":memory:")
		self.addCleanup(store.close)
		return Processor(
			issuer=ISSUER,
			realm="platform",
			tenants=(Tenant(name=TENANT_NAME, base_url=f"http://{TRIAL_SITE}", organization=ORG_ALIAS),),
			keycloak=self.idpass,
			press=NoOpPressClient(),
			tenant_client=DirectSyncTenantClient(self.trial, default_role_profiles=role_profiles),
			store=store,
			digest_key=b"cc-p346-test-digest-key-32-bytes!",
		)

	def _membership_event(self, event_id: str, event_type: str, subject: str):
		from identity_sync.events import Event

		return Event(
			id=event_id,
			kind="admin",
			type=event_type,
			realm="platform",
			time=1_798_000_000_000,
			user_id=subject,
			organization_id=ORG_ID,
		)

	def _run_compare_cli(self, document: dict, *extra_args: str) -> tuple[int, str, str]:
		from atonota_login import keycloak_apply

		temp_dir = tempfile.TemporaryDirectory()
		self.addCleanup(temp_dir.cleanup)
		memberships_path = Path(temp_dir.name) / "memberships.json"
		memberships_path.write_text(json.dumps(document), encoding="utf-8")

		env = {
			"KC_PUBLIC_URL": "http://identity.localhost:5280",
			"KC_BOOTSTRAP_ADMIN_USERNAME": "admin",
			"KC_BOOTSTRAP_ADMIN_PASSWORD": UNUSED_BOOTSTRAP_FIELD,
		}
		loopback = [(2, 1, 6, "", ("127.0.0.1", 0))]
		stdout_buf, stderr_buf = io.StringIO(), io.StringIO()
		with (
			mock.patch.dict("os.environ", env),
			mock.patch("socket.getaddrinfo", return_value=loopback),
			mock.patch.object(keycloak_apply, "admin_caller", return_value=self.idpass),
			contextlib.redirect_stdout(stdout_buf),
			contextlib.redirect_stderr(stderr_buf),
		):
			exit_code = self.cli.main(
				[
					"compare-memberships",
					"--from-env",
					"--memberships",
					str(memberships_path),
					"--organization",
					ORG_ID,
					*extra_args,
				]
			)
		return exit_code, stdout_buf.getvalue(), stderr_buf.getvalue()

	def test_cc_p346_a_leaving_idpass_organization_closes_frappe_record_and_revokes_corporate_roles(
		self,
	) -> None:
		processor = self._build_sync_processor(role_profiles=[CORPORATE_PROFILE])
		self.idpass.register_member(MEMBER_SUB, MEMBER_EMAIL, in_organization=True)

		joined = processor.handle(
			self._membership_event("ev-join-346", "ORGANIZATION_MEMBERSHIP_CREATE", MEMBER_SUB)
		)
		self.assertEqual(joined.status, "processed")

		active_name = self.trial.site_membership.active_membership(MEMBER_EMAIL, ORG_ID)
		self.assertIsNotNone(active_name)
		self.assertTrue(self.trial.site_membership.may_open_session(MEMBER_EMAIL))
		self.assertEqual(set(self.trial.frappe.get_roles(MEMBER_EMAIL)), set(CORPORATE_ROLES))
		self.assertEqual(
			self.trial.enterprise_membership.required_realm_roles(MEMBER_EMAIL), [ENTERPRISE_ROLE]
		)

		# Now the user leaves the organisation in idpass.
		self.idpass.leave_organization(MEMBER_SUB, ORG_ID)
		left = processor.handle(
			self._membership_event("ev-leave-346", "ORGANIZATION_MEMBERSHIP_DELETE", MEMBER_SUB)
		)
		self.assertEqual(left.status, "processed")

		# Frappe membership record is closed and corporate roles are revoked together.
		self.assertIsNone(self.trial.site_membership.active_membership(MEMBER_EMAIL, ORG_ID))
		self.assertFalse(self.trial.site_membership.may_open_session(MEMBER_EMAIL))
		stored_membership = self.trial.tables[MEMBERSHIP_DOCTYPE][str(active_name)]
		self.assertEqual(stored_membership["status"], "ended")
		self.assertEqual(self.trial.frappe.get_roles(MEMBER_EMAIL), [])
		self.assertEqual(self.trial.tables["User"][MEMBER_EMAIL]["role_profiles"], [])
		self.assertEqual(self.trial.tables["User"][MEMBER_EMAIL]["enabled"], 0)
		self.assertEqual(self.trial.enterprise_membership.required_realm_roles(MEMBER_EMAIL), [])
		self.assertIn(MEMBER_EMAIL, self.trial.cleared_sessions)

	def test_cc_p346_a_failed_role_revocation_rolls_back_membership_closure_in_same_transaction(
		self,
	) -> None:
		processor = self._build_sync_processor(role_profiles=[CORPORATE_PROFILE])
		self.idpass.register_member(MEMBER_SUB, MEMBER_EMAIL, in_organization=True)
		processor.handle(
			self._membership_event("ev-join-atomic", "ORGANIZATION_MEMBERSHIP_CREATE", MEMBER_SUB)
		)
		active_name = self.trial.site_membership.active_membership(MEMBER_EMAIL, ORG_ID)
		self.assertIsNotNone(active_name)

		self.trial.fail_next_user_save = True
		sync_service = self.trial.enterprise_membership.membership_sync_service()
		with self.assertRaises(RuntimeError):
			sync_service.close_membership_and_roles(MEMBER_EMAIL, organization=ORG_ID)

		# Neither the membership status nor the corporate roles changed because the savepoint rolled back.
		self.assertEqual(self.trial.tables[MEMBERSHIP_DOCTYPE][str(active_name)]["status"], "active")
		self.assertEqual(set(self.trial.frappe.get_roles(MEMBER_EMAIL)), set(CORPORATE_ROLES))

	def test_cc_p346_b_manual_modification_by_administrator_is_rejected(self) -> None:
		processor = self._build_sync_processor(role_profiles=[CORPORATE_PROFILE])
		self.idpass.register_member(MEMBER_SUB, MEMBER_EMAIL, in_organization=True)
		processor.handle(
			self._membership_event("ev-join-guard", "ORGANIZATION_MEMBERSHIP_CREATE", MEMBER_SUB)
		)
		membership_name = str(self.trial.site_membership.active_membership(MEMBER_EMAIL, ORG_ID))
		self.assertTrue(membership_name)

		for actor in (ADMIN_EMAIL, "Administrator"):
			with self.subTest(actor=actor):
				self.trial.frappe.set_user(actor)
				self.assertFalse(self.trial.frappe.has_permission(MEMBERSHIP_DOCTYPE, "create"))
				self.assertFalse(self.trial.frappe.has_permission(MEMBERSHIP_DOCTYPE, "write"))
				self.assertFalse(self.trial.frappe.has_permission(MEMBERSHIP_DOCTYPE, "delete"))

				# Manual creation is refused, even with ignore_permissions=True.
				with self.assertRaises(FakePermissionError):
					self.trial.frappe.get_doc(
						{
							"doctype": MEMBERSHIP_DOCTYPE,
							"organization": ORG_ID,
							"user": STAYING_EMAIL,
							"status": "active",
						}
					).insert(ignore_permissions=True)

				# Manual status change is refused, even with ignore_permissions=True.
				existing_doc = self.trial.frappe.get_doc(MEMBERSHIP_DOCTYPE, membership_name)
				existing_doc.status = "ended"
				with self.assertRaises(FakePermissionError):
					existing_doc.save(ignore_permissions=True)

				# Manual deletion is refused, even with ignore_permissions=True.
				with self.assertRaises(FakePermissionError):
					self.trial.frappe.delete_doc(MEMBERSHIP_DOCTYPE, membership_name, ignore_permissions=True)

				# Manual rename is refused.
				with self.assertRaises(FakePermissionError):
					self.trial.membership_controller.before_rename(existing_doc)

		self.assertEqual(self.trial.tables[MEMBERSHIP_DOCTYPE][membership_name]["status"], "active")
		self.assertIsNone(self.trial.site_membership.active_membership(STAYING_EMAIL, ORG_ID))

	def test_cc_p346_c_diverged_sources_report_differences_and_approved_remediation_proposal(
		self,
	) -> None:
		processor = self._build_sync_processor(role_profiles=[CORPORATE_PROFILE])
		self.idpass.register_member(STAYING_SUB, STAYING_EMAIL, in_organization=True)
		self.idpass.register_member(MEMBER_SUB, MEMBER_EMAIL, in_organization=True)
		processor.handle(
			self._membership_event("ev-join-staying", "ORGANIZATION_MEMBERSHIP_CREATE", STAYING_SUB)
		)
		processor.handle(
			self._membership_event("ev-join-leaving", "ORGANIZATION_MEMBERSHIP_CREATE", MEMBER_SUB)
		)
		left_membership = str(self.trial.site_membership.active_membership(MEMBER_EMAIL, ORG_ID))

		# Create divergence between idpass and Frappe:
		# 1. MEMBER_SUB left in idpass without Frappe receiving the event yet.
		# 2. ONLY_IDPASS_SUB joined in idpass without Frappe having an active record yet.
		self.idpass.leave_organization(MEMBER_SUB, ORG_ID)
		self.idpass.register_member(ONLY_IDPASS_SUB, "cc-p346.only-idpass@example.test", in_organization=True)

		self.trial.frappe.set_user(ADMIN_EMAIL)
		exported = self.trial.enterprise_sync.active_memberships()

		exit_code, text_output, stderr_output = self._run_compare_cli(exported)
		self.assertEqual(exit_code, DIFFERENCES_EXIT_CODE, stderr_output)
		self.assertEqual(self.idpass.writes(), [])
		self.assertIn(
			f"organization {ORG_ID}: not in Keycloak: {MEMBER_SUB} (membership {left_membership})",
			text_output,
		)
		self.assertIn(f"organization {ORG_ID}: not in Frappe: {ONLY_IDPASS_SUB}", text_output)
		self.assertIn("proposal", text_output)
		self.assertIn("identity-sync", text_output)
		self.assertIn("proposal digest:", text_output)
		self.assertNotIn(STAYING_SUB, text_output)
		self.assertNotIn("@example.test", text_output)

		json_code, json_output, json_err = self._run_compare_cli(exported, "--json")
		self.assertEqual(json_code, DIFFERENCES_EXIT_CODE, json_err)
		parsed_report = json.loads(json_output)
		remediation = parsed_report["remediation"]
		self.assertEqual(remediation["source_of_truth"], "idpass")
		self.assertEqual(remediation["writer"], "identity-sync")
		self.assertTrue(remediation["requires_approval"])
		self.assertEqual(remediation["status"], "pending_approval")
		digest = remediation["proposal_digest"]
		self.assertRegex(digest, r"^[0-9a-f]{64}$")
		operations = [(entry["operation"], entry["subject"]) for entry in remediation["actions"]]
		self.assertEqual(
			operations,
			[
				("end_frappe_membership_and_revoke_roles", MEMBER_SUB),
				("provision_frappe_membership", ONLY_IDPASS_SUB),
			],
		)

		# Approving with the matching digest produces an approved remediation proposal.
		approved_code, approved_json, approved_err = self._run_compare_cli(
			exported,
			"--json",
			"--approval-id",
			"approval-cc-p346-01",
			"--proposal-digest",
			digest,
		)
		self.assertEqual(approved_code, DIFFERENCES_EXIT_CODE, approved_err)
		approved_remediation = json.loads(approved_json)["remediation"]
		self.assertEqual(approved_remediation["status"], "approved")
		self.assertEqual(approved_remediation["approval_id"], "approval-cc-p346-01")
		self.assertEqual(self.idpass.writes(), [])

		# A stale/mismatched digest is refused before approval is stamped.
		stale_code, stale_out, stale_err = self._run_compare_cli(
			exported,
			"--json",
			"--approval-id",
			"approval-cc-p346-02",
			"--proposal-digest",
			"0" * 64,
		)
		self.assertEqual(stale_code, ERROR_EXIT_CODE)
		self.assertEqual(stale_out, "")
		self.assertIn("proposal_changed", stale_err)


if __name__ == "__main__":
	unittest.main()
