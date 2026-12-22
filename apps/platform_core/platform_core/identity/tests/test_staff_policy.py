# SPDX-License-Identifier: MIT
"""SA-3: the operations site admits only prelinked staff and syncs verified roles."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

SOURCE = Path(__file__).parents[1] / "staff.py"
ISSUER = "https://login.example.test/realms/platform"
# Unix seconds of a verified ID token. Keycloak always signs iat; oidc_verify requires it.
ISSUED_AT = 1_800_000_000


def refuse(message, exception=PermissionError):
	raise exception(message)


class StaffPolicyTest(TestCase):
	def setUp(self):
		self.framework = Mock()
		self.framework._ = lambda text, **kwargs: text
		self.framework.PermissionError = PermissionError
		self.framework.throw.side_effect = refuse
		self.framework.conf = {
			"platform_staff_login": True,
			"platform_staff_helpdesk_revision": "1" * 40,
			"platform_staff_accounts": {"support@example.test": {"issuer": ISSUER, "subject": "support-sub"}},
		}
		self.link_subject = "support-sub"
		# AJA-5483: issue time of the newest token this link has accepted; 0 for a new field.
		self.stored_iat = 0
		self.framework.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			SimpleNamespace(
				name="fixture-link",
				user="support@example.test",
				issuer=ISSUER,
				subject=self.link_subject,
				last_token_iat=self.stored_iat,
			)
			if doctype == "PLT Identity Link"
			else (1, "System User")
		)
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: doctype in {"DocType", "Role"}
		self.framework.get_installed_apps.return_value = ["frappe", "platform_core", "helpdesk"]
		self.claims = {
			"iss": ISSUER,
			"sub": "support-sub",
			"iat": ISSUED_AT,
			"groups": ["/platform-operator"],
			"realm_access": {"roles": ["ops-support"]},
		}
		self.user = Mock(
			name="support@example.test",
			full_name="Example Support",
			roles=[],
			role_profiles=[],
			role_profile_name=None,
			flags=SimpleNamespace(ignore_permissions=False),
		)
		self.framework.get_doc.return_value = self.user
		spec = importlib.util.spec_from_file_location("staff_policy_under_test", SOURCE)
		self.policy = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {"frappe": self.framework}):
			spec.loader.exec_module(self.policy)

	def test_staff_login_setting_accepts_text_and_refuses_unknown_values(self):
		# AJA-3485: site config can store the switch as text. "1" must open the staff policy.
		for setting in [True, 1, "1", "true", "True", " 1 "]:
			with self.subTest(setting=setting):
				self.framework.conf = {"platform_staff_login": setting}
				self.assertTrue(self.policy.login_enabled())
		for setting in [None, False, 0, "0", "false", ""]:
			with self.subTest(setting=setting):
				self.framework.conf = {} if setting is None else {"platform_staff_login": setting}
				self.assertFalse(self.policy.login_enabled())
		for setting in ["yes", "2", 2, [], {}, 1.5]:
			with self.subTest(setting=setting):
				self.framework.conf = {"platform_staff_login": setting}
				with self.assertRaises(PermissionError):
					self.policy.login_enabled()

	def test_sign_in_reads_the_switch_only_through_the_shared_reader(self):
		# AJA-3485: all three sign-in checks use one reader, so none can read "1" differently.
		source = (SOURCE.parent / "sign_in.py").read_text(encoding="utf-8")
		self.assertNotIn('conf.get("platform_staff_login")', source)
		self.assertEqual(source.count("_staff_login_enabled():"), 3)

	def test_prelinked_person_with_verified_group_is_resolved(self):
		self.assertEqual(self.policy.resolve_staff_user(ISSUER, self.claims), "support@example.test")

	def test_group_lookalike_and_service_identity_are_denied(self):
		for changes in [
			{"groups": ["/platform-operator-fake"]},
			{"groups": []},
			{"preferred_username": "service-account-worker"},
			{"sub": "unregistered"},
		]:
			with self.subTest(changes=changes):
				with self.assertRaises(PermissionError):
					self.policy.synchronize_staff("support@example.test", self.claims | changes)

	def test_identity_link_must_match_letter_by_letter(self):
		# AJA-3485: a database that ignores letter case can return another person's link.
		self.link_subject = "SUPPORT-SUB"
		with self.assertRaises(PermissionError):
			self.policy.resolve_staff_user(ISSUER, self.claims)
		with self.assertRaises(PermissionError):
			self.policy.synchronize_staff("support@example.test", self.claims)
		self.framework.get_doc.assert_not_called()

	def test_missing_identity_link_cannot_be_created_by_email(self):
		self.framework.db.get_value.side_effect = None
		self.framework.db.get_value.return_value = None
		with self.assertRaises(PermissionError):
			self.policy.resolve_staff_user(
				ISSUER, self.claims | {"email": "support@example.test", "email_verified": True}
			)
		self.framework.get_doc.assert_not_called()

	def test_first_support_login_creates_one_agent(self):
		self.policy.synchronize_staff("support@example.test", self.claims)
		creates = [
			call.args[0]
			for call in self.framework.get_doc.call_args_list
			if call.args and isinstance(call.args[0], dict)
		]
		self.assertEqual(
			creates,
			[
				{
					"doctype": "HD Agent",
					"user": "support@example.test",
					"agent_name": "Example Support",
					"is_active": 1,
				}
			],
		)
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
			"support@example.test" if doctype == "HD Agent" else True
		)
		self.framework.get_doc.reset_mock()
		self.policy.synchronize_staff("support@example.test", self.claims)
		self.assertFalse(
			any(isinstance(call.args[0], dict) for call in self.framework.get_doc.call_args_list if call.args)
		)

	def test_roles_are_reconciled_without_system_manager(self):
		self.user.roles = [SimpleNamespace(role="Accounts Manager"), SimpleNamespace(role="Unrelated Role")]
		self.policy.synchronize_staff("support@example.test", self.claims)
		self.user.remove.assert_called_once_with(self.user.roles[0])
		self.user.append.assert_not_called()
		self.assertNotIn("System Manager", self.policy.MANAGED_ROLES)
		self.assertFalse(self.user.flags.ignore_permissions)

	def test_missing_helpdesk_pin_denies_before_writes(self):
		self.framework.conf.pop("platform_staff_helpdesk_revision")
		with self.assertRaises(PermissionError):
			self.policy.resolve_staff_user(ISSUER, self.claims)
		self.framework.get_doc.assert_not_called()

	def test_removed_support_role_deactivates_agent(self):
		self.user.roles = [SimpleNamespace(role="Agent")]
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
			"support@example.test" if doctype == "HD Agent" else True
		)
		agent = Mock(is_active=1, flags=SimpleNamespace(ignore_permissions=False))
		self.framework.get_doc.side_effect = lambda doctype, *args, **kwargs: (
			agent if doctype == "HD Agent" else self.user
		)
		claims = self.claims | {"realm_access": {"roles": ["ops-billing"]}}
		self.policy.synchronize_staff("support@example.test", claims)
		self.assertEqual(agent.is_active, 0)
		self.user.remove.assert_called_once_with(self.user.roles[0])

	def test_last_support_role_removal_is_persisted_before_refusal(self):
		self.user.roles = [SimpleNamespace(role="Agent")]
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
			"support@example.test" if doctype == "HD Agent" else True
		)
		agent = Mock(is_active=1, flags=SimpleNamespace(ignore_permissions=False))
		self.framework.get_doc.side_effect = lambda doctype, *args, **kwargs: (
			agent if doctype == "HD Agent" else self.user
		)
		claims = self.claims | {"groups": [], "realm_access": {"roles": []}}
		with self.assertRaises(PermissionError):
			self.policy.synchronize_staff("support@example.test", claims)
		self.assertEqual(agent.is_active, 0)
		self.user.remove.assert_called_once()
		self.framework.db.commit.assert_called_once()

	def test_missing_group_or_role_claim_still_persists_revocation(self):
		# Keycloak can omit an empty claim. An absent claim must revoke exactly like an empty list.
		for missing in ["groups", "realm_access"]:
			with self.subTest(missing=missing):
				self.user.roles = [SimpleNamespace(role="Agent"), SimpleNamespace(role="Accounts Manager")]
				self.user.remove.reset_mock()
				self.framework.db.commit.reset_mock()
				self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
					"support@example.test" if doctype == "HD Agent" else True
				)
				agent = Mock(is_active=1, flags=SimpleNamespace(ignore_permissions=False))
				self.framework.get_doc.side_effect = lambda doctype, *args, agent=agent, **kwargs: (
					agent if doctype == "HD Agent" else self.user
				)
				claims = {key: self.claims[key] for key in self.claims if key != missing}
				with self.assertRaises(PermissionError):
					self.policy.synchronize_staff("support@example.test", claims)
				self.assertEqual(agent.is_active, 0)
				self.assertEqual(self.user.remove.call_count, 2)
				self.framework.db.commit.assert_called_once()

	def test_malformed_group_or_role_claim_is_denied_before_writes(self):
		for changes in [{"groups": "/platform-operator"}, {"groups": [1]}, {"realm_access": []}]:
			with self.subTest(changes=changes):
				with self.assertRaises(PermissionError):
					self.policy.synchronize_staff("support@example.test", self.claims | changes)
		self.framework.get_doc.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_role_profiles_are_refused_before_saving(self):
		self.user.role_profiles = [SimpleNamespace(role_profile="Old Billing")]
		with self.assertRaises(PermissionError):
			self.policy.synchronize_staff("support@example.test", self.claims)
		self.user.save.assert_not_called()

	def test_revocation_only_removes_lost_roles_without_granting(self):
		# AJA-3446: a forced re-authentication still revokes what the verified token dropped.
		self.user.roles = [SimpleNamespace(role="Agent"), SimpleNamespace(role="Accounts Manager")]
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
			"support@example.test" if doctype == "HD Agent" else True
		)
		agent = Mock(is_active=1, flags=SimpleNamespace(ignore_permissions=False))
		self.framework.get_doc.side_effect = lambda doctype, *args, **kwargs: (
			agent if doctype == "HD Agent" else self.user
		)
		claims = self.claims | {"realm_access": {"roles": ["ops-billing"]}}
		self.policy.revoke_staff("support@example.test", claims)
		self.assertEqual(agent.is_active, 0)
		self.assertEqual(self.user.remove.call_count, 2)
		# "Sales User" waits for a fresh sign-in.
		self.user.append.assert_not_called()
		self.framework.db.commit.assert_called_once()

	def test_revocation_never_creates_an_agent(self):
		self.policy.revoke_staff("support@example.test", self.claims)
		self.user.append.assert_not_called()
		self.assertFalse(
			any(isinstance(call.args[0], dict) for call in self.framework.get_doc.call_args_list if call.args)
		)

	def test_revocation_after_group_loss_commits_then_denies(self):
		self.user.roles = [SimpleNamespace(role="Agent")]
		self.framework.db.exists.side_effect = lambda doctype, *args, **kwargs: (
			"support@example.test" if doctype == "HD Agent" else True
		)
		agent = Mock(is_active=1, flags=SimpleNamespace(ignore_permissions=False))
		self.framework.get_doc.side_effect = lambda doctype, *args, **kwargs: (
			agent if doctype == "HD Agent" else self.user
		)
		with self.assertRaises(PermissionError):
			self.policy.revoke_staff("support@example.test", self.claims | {"groups": []})
		self.assertEqual(agent.is_active, 0)
		self.user.remove.assert_called_once()
		self.framework.db.commit.assert_called_once()

	def test_stale_token_cannot_restore_removed_role(self):
		# AJA-5483: two sign-ins race. The newer token removed ops-support and was stored first.
		# The older token still carries the role and must not bring it back.
		self.stored_iat = ISSUED_AT
		claims = self.claims | {"iat": ISSUED_AT - 1}
		for reconcile in [self.policy.synchronize_staff, self.policy.revoke_staff]:
			with self.subTest(reconcile=reconcile.__name__):
				with self.assertRaises(PermissionError):
					reconcile("support@example.test", claims)
		self.framework.get_doc.assert_not_called()
		self.user.append.assert_not_called()
		self.framework.db.set_value.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_stale_check_reads_the_locked_identity_link(self):
		self.policy.synchronize_staff("support@example.test", self.claims)
		locked = [
			call
			for call in self.framework.db.get_value.call_args_list
			if call.args[0] == "PLT Identity Link" and call.kwargs.get("for_update")
		]
		self.assertEqual(len(locked), 1)
		self.assertIn("last_token_iat", locked[0].args[2])

	def test_newer_token_records_its_issue_time(self):
		self.stored_iat = ISSUED_AT - 60
		self.policy.synchronize_staff("support@example.test", self.claims)
		self.framework.db.set_value.assert_called_once_with(
			"PLT Identity Link", "fixture-link", "last_token_iat", ISSUED_AT, update_modified=False
		)

	def test_token_from_the_same_second_is_accepted(self):
		# iat has one-second resolution. Two callbacks of one person can carry the same value.
		self.stored_iat = ISSUED_AT
		self.policy.synchronize_staff("support@example.test", self.claims)
		self.framework.db.set_value.assert_called_once()

	def test_revocation_stores_issue_time_before_its_commit(self):
		order = []
		self.framework.db.set_value.side_effect = lambda *args, **kwargs: order.append("set_value")
		self.framework.db.commit.side_effect = lambda: order.append("commit")
		self.user.roles = [SimpleNamespace(role="Accounts Manager")]
		with self.assertRaises(PermissionError):
			self.policy.synchronize_staff("support@example.test", self.claims | {"groups": []})
		self.assertEqual(order, ["set_value", "commit"])
		order.clear()
		self.policy.revoke_staff("support@example.test", self.claims)
		self.assertEqual(order, ["set_value", "commit"])

	def test_missing_or_malformed_issue_time_is_denied_before_writes(self):
		for issued_at in [None, str(ISSUED_AT), float(ISSUED_AT), True, 0, -1]:
			with self.subTest(issued_at=issued_at):
				claims = dict(self.claims)
				claims.pop("iat")
				if issued_at is not None:
					claims["iat"] = issued_at
				with self.assertRaises(PermissionError):
					self.policy.synchronize_staff("support@example.test", claims)
		self.framework.get_doc.assert_not_called()
		self.framework.db.set_value.assert_not_called()

	def test_identity_link_doctype_stores_last_token_issue_time(self):
		import json

		folder = SOURCE.parent / "doctype/plt_identity_link"
		definition = json.loads((folder / "plt_identity_link.json").read_text(encoding="utf-8"))
		fields = {field["fieldname"]: field for field in definition["fields"]}
		field = fields["last_token_iat"]
		self.assertEqual(field["fieldtype"], "Long Int")
		self.assertTrue(field["read_only"])
		self.assertTrue(field["description"])
		self.assertIn("last_token_iat", definition["field_order"])
		self.assertIn("last_token_iat: DF.Int", (folder / "plt_identity_link.py").read_text(encoding="utf-8"))
