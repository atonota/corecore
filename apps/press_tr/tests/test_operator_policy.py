# SPDX-License-Identifier: AGPL-3.0
"""SA-1/SA-2 acceptance: individual actors, closed service roles and financial writes."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

SOURCE = Path(__file__).parents[1] / "press_tr/press_identity/operators.py"
# Fake request values; they must never reach the audit record.
API_FIXTURE = "fixture-secret"
LOGIN_FIXTURE = "fixture-password"
# Unix seconds of a verified ID token. Keycloak always signs iat; oidc_verify requires it.
ISSUED_AT = 1_800_000_000


def refuse(message, exception=PermissionError):
	raise exception(message)


class OperatorPolicyTest(TestCase):
	def setUp(self):
		self.framework = Mock()
		self.framework._ = lambda text, **kwargs: text
		self.framework.PermissionError = PermissionError
		self.framework.throw.side_effect = refuse
		self.framework.conf = {
			"press_operator_accounts": {
				"billing@example.test": {
					"issuer": "https://login.example.test/realms/platform",
					"subject": "billing-sub",
				}
			},
			"press_service_users": ["bridge@example.test"],
		}
		self.framework.session.user = "billing@example.test"
		self.framework.get_roles.return_value = ["Press Ops Billing"]
		# AJA-5483: issue time of the newest token this link has accepted; 0 for a new field.
		self.stored_iat = 0
		self.framework.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			(1, "System User")
			if doctype == "User"
			else SimpleNamespace(
				name="fixture-link",
				user="billing@example.test",
				issuer="https://login.example.test/realms/platform",
				subject="billing-sub",
				last_token_iat=self.stored_iat,
			)
		)
		self.framework.db.exists.return_value = False
		self.framework.request.method = "POST"
		self.framework.local = SimpleNamespace()
		self.framework.form_dict = {"api_secret": API_FIXTURE, "password": LOGIN_FIXTURE}
		self.framework.get_request_header.return_value = API_FIXTURE
		spec = importlib.util.spec_from_file_location("operator_policy_under_test", SOURCE)
		self.policy = importlib.util.module_from_spec(spec)
		with patch.dict(sys.modules, {"frappe": self.framework}):
			spec.loader.exec_module(self.policy)

	def test_human_request_records_only_authenticated_actor(self):
		self.policy.guard_request()
		record = self.framework.logger.return_value.info.call_args.args[0]
		self.assertEqual(record["actor"], "billing@example.test")
		self.assertNotIn(API_FIXTURE, str(record))
		self.assertNotIn(LOGIN_FIXTURE, str(record))
		self.assertNotIn("Authorization", str(record))

	def test_impersonated_request_records_both_people(self):
		# AJA-3485: an Administrator can act as the operator. The record keeps both people apart.
		self.framework.session.data = {"impersonated_by": "admin@example.test"}
		self.policy.guard_request()
		record = self.framework.logger.return_value.info.call_args.args[0]
		self.assertEqual(record["actor"], "billing@example.test")
		self.assertEqual(record["impersonated_by"], "admin@example.test")

	def test_own_session_has_no_impersonator_field(self):
		self.framework.session.data = {}
		self.policy.guard_request()
		record = self.framework.logger.return_value.info.call_args.args[0]
		self.assertNotIn("impersonated_by", record)

	def test_service_account_cannot_hold_any_human_role(self):
		for role in ["Press Ops Billing", "Press Support Agent", "System Manager", "Press User"]:
			with self.subTest(role=role):
				self.framework.session.user = "bridge@example.test"
				self.framework.get_roles.return_value = [role]
				with self.assertRaises(PermissionError):
					self.policy.guard_request()

	def test_unregistered_support_is_denied(self):
		self.framework.session.user = "outsider@example.test"
		self.framework.get_roles.return_value = ["Press Support Agent"]
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_every_support_call_is_audited_without_payload(self):
		self.framework.get_roles.return_value = ["Press Support Agent"]
		self.policy.guard_request()
		self.assertTrue(self.framework.logger.return_value.info.call_args.args[0]["privileged_support"])

	def test_service_role_validation_applies_when_saving_user(self):
		user = SimpleNamespace(
			name="bridge@example.test",
			roles=[SimpleNamespace(role="Press Ops Billing")],
			user_type="System User",
		)
		with self.assertRaises(PermissionError):
			self.policy.validate_user_roles(user)

	def case_only_link(self):
		# A database that ignores letter case can return a link that differs from the setting.
		self.framework.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			(1, "System User")
			if doctype == "User"
			else SimpleNamespace(
				name="fixture-link",
				user="billing@example.test",
				issuer="https://login.example.test/realms/platform",
				subject="BILLING-SUB",
			)
		)

	def test_request_requires_exact_identity_link(self):
		# AJA-3485: the stored issuer and subject must equal the setting letter by letter.
		self.case_only_link()
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_sign_in_requires_exact_identity_link(self):
		self.case_only_link()
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"groups": ["/platform-operator"],
			"realm_access": {"roles": ["ops-billing"]},
		}
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			with self.assertRaises(PermissionError):
				self.policy.bind_operator(claims)
		self.framework.get_doc.assert_not_called()

	def operator_document(self, roles, verified=None):
		flags = SimpleNamespace() if verified is None else SimpleNamespace(press_verified_roles=verified)
		return SimpleNamespace(
			name="billing@example.test",
			roles=[SimpleNamespace(role=role) for role in roles],
			user_type="System User",
			flags=flags,
		)

	def test_local_save_cannot_add_managed_role(self):
		# AJA-3485: managed roles come only from the verified Keycloak token, not from a desk edit.
		self.framework.get_all.return_value = ["Press Support Agent"]
		document = self.operator_document(["Press Support Agent", "Press Ops Billing"])
		with self.assertRaises(PermissionError):
			self.policy.validate_user_roles(document)
		self.framework.get_all.return_value = []
		with self.assertRaises(PermissionError):
			self.policy.validate_user_roles(self.operator_document(["Press Ops Billing"]))

	def test_local_save_can_keep_or_remove_managed_roles(self):
		self.framework.get_all.return_value = ["Press Support Agent", "Press Ops Billing"]
		self.policy.validate_user_roles(self.operator_document(["Press Support Agent", "Press Ops Billing"]))
		self.policy.validate_user_roles(self.operator_document(["Press Support Agent"]))

	def test_verified_sign_in_can_add_only_its_roles(self):
		self.framework.get_all.return_value = []
		verified = frozenset({"Press Ops Billing"})
		self.policy.validate_user_roles(self.operator_document(["Press Ops Billing"], verified))
		with self.assertRaises(PermissionError):
			self.policy.validate_user_roles(
				self.operator_document(["Press Ops Billing", "Press Ops Admin"], verified)
			)

	def test_sign_in_marks_the_verified_roles_before_saving(self):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"groups": ["/platform-operator"],
			"realm_access": {"roles": ["ops-billing"]},
		}
		doc = Mock(
			enabled=1,
			user_type="System User",
			roles=[],
			role_profiles=[],
			role_profile_name=None,
			flags=SimpleNamespace(ignore_permissions=False),
		)
		self.framework.get_doc.return_value = doc
		account_module = Mock()
		seen = []
		account_module.save_authorized_document.side_effect = lambda saved: seen.append(
			saved.flags.press_verified_roles
		)
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": account_module}):
			self.policy.bind_operator(claims)
		self.assertEqual(seen, [frozenset({"Press Ops Billing"})])
		self.assertIsNone(doc.flags.press_verified_roles)

	def test_human_account_cannot_hold_service_role(self):
		# AJA-3485: Press Service belongs only to the listed service users.
		for user, roles in [
			("billing@example.test", ["Press Ops Billing", "Press Service"]),
			("customer@example.test", ["Press User", "Press Service"]),
		]:
			with self.subTest(user=user):
				self.framework.session.user = user
				self.framework.get_roles.return_value = roles
				with self.assertRaises(PermissionError):
					self.policy.guard_request()
				document = SimpleNamespace(
					name=user, roles=[SimpleNamespace(role=role) for role in roles], user_type="System User"
				)
				with self.assertRaises(PermissionError):
					self.policy.validate_user_roles(document)
		self.framework.session.user = "bridge@example.test"
		self.framework.get_roles.return_value = ["Press Service", "All"]
		self.policy.guard_request()

	def test_service_account_keeps_frappe_automatic_desk_role(self):
		# AJA-3485: Frappe 16 get_roles adds "Desk User" for every System User (frappe/permissions.py,
		# version-16). Press Service has desk access, so a real service user always carries it.
		self.framework.session.user = "bridge@example.test"
		self.framework.get_roles.return_value = ["Press Service", "All", "Guest", "Desk User"]
		self.policy.guard_request()
		bridge = SimpleNamespace(
			name="bridge@example.test",
			roles=[SimpleNamespace(role="Press Service"), SimpleNamespace(role="Desk User")],
			user_type="System User",
		)
		self.policy.validate_user_roles(bridge)
		self.framework.get_roles.return_value = ["Press Service", "All", "Guest", "Desk User", "Press User"]
		with self.assertRaises(PermissionError):
			self.policy.guard_request()
		bridge = SimpleNamespace(
			name="bridge@example.test", roles=[SimpleNamespace(role="Press Service")], user_type="System User"
		)
		self.policy.validate_user_roles(bridge)

	def test_billing_permission_matrix_is_bounded(self):
		permissions = self.policy.BILLING_PERMISSIONS
		self.assertEqual(
			set(permissions), {"Invoice", "Balance Transaction", "Payment Due Extension", "Team"}
		)
		for doctype in ["Invoice", "Balance Transaction"]:
			self.assertTrue({"read", "write", "create", "submit"} <= set(permissions[doctype]))
		self.assertNotIn("delete", permissions["Team"])

	def test_operator_with_website_user_type_is_denied(self):
		self.framework.db.get_value.side_effect = None
		self.framework.db.get_value.return_value = (1, "Website User")
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_registered_operator_requires_matching_identity_link(self):
		self.framework.db.get_value.side_effect = lambda doctype, *args, **kwargs: (
			(1, "System User") if doctype == "User" else None
		)
		with self.assertRaises(PermissionError):
			self.policy.guard_request()

	def test_claim_role_requires_exact_group(self):
		claims = {"groups": ["/platform-operator-other"], "realm_access": {"roles": ["ops-support"]}}
		self.assertEqual(self.policy.verified_roles(claims), set())

	def test_bound_operator_uses_issuer_subject_and_never_email(self):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"email": "somebody-else@example.test",
			"groups": ["/platform-operator"],
			"realm_access": {"roles": ["ops-billing"]},
		}
		doc = Mock(
			enabled=1,
			user_type="System User",
			roles=[],
			role_profiles=[],
			role_profile_name=None,
			flags=SimpleNamespace(ignore_permissions=False),
		)
		self.framework.get_doc.return_value = doc
		account_module = Mock()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": account_module}):
			link = self.policy.bind_operator(claims)
		self.assertEqual(link.user, "billing@example.test")
		self.framework.get_doc.assert_called_with("User", "billing@example.test", for_update=True)
		doc.append.assert_called_once_with("roles", {"role": "Press Ops Billing"})

	def test_sign_in_record_marks_support_operator(self):
		# AJA-3485: operator_sign_in must agree with operator_request on the support role.
		for realm_roles, expected in [(["ops-support"], True), (["ops-billing"], False)]:
			with self.subTest(realm_roles=realm_roles):
				claims = {
					"iss": "https://login.example.test/realms/platform",
					"sub": "billing-sub",
					"iat": ISSUED_AT,
					"groups": ["/platform-operator"],
					"realm_access": {"roles": realm_roles},
				}
				self.framework.get_doc.return_value = Mock(
					enabled=1,
					user_type="System User",
					roles=[],
					role_profiles=[],
					role_profile_name=None,
					flags=SimpleNamespace(ignore_permissions=False),
				)
				with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
					self.policy.bind_operator(claims)
				record = self.framework.logger.return_value.info.call_args.args[0]
				self.assertEqual(record["event"], "operator_sign_in")
				self.assertIs(record["privileged_support"], expected)

	def test_removed_operator_role_cannot_fall_back_to_customer_login(self):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"groups": [],
			"realm_access": {"roles": []},
		}
		with self.assertRaises(PermissionError):
			self.policy.bind_operator(claims)

	def test_normal_customer_keeps_existing_login_flow(self):
		self.assertIsNone(
			self.policy.bind_operator(
				{"iss": "https://login.example.test/realms/platform", "sub": "customer-sub"}
			)
		)

	def test_installed_hooks_cover_every_financial_write_path(self):
		import runpy

		hooks = runpy.run_path(str(SOURCE.parents[1] / "hooks.py"))
		self.assertIn("press_tr.press_identity.operators.guard_request", hooks["auth_hooks"])
		self.assertIn("press_tr.press_identity.financial_policy.guard_request", hooks["auth_hooks"])
		# The financial guard relies on the operator guard having run first in the same request.
		self.assertLess(
			hooks["auth_hooks"].index("press_tr.press_identity.operators.guard_request"),
			hooks["auth_hooks"].index("press_tr.press_identity.financial_policy.guard_request"),
		)
		# No identity hook refuses financial saves. Press's internal billing must keep writing.
		# The G-10 exchange rate hook on Invoice validate only fills the rate (AJA-3453).
		for doctype in ["Invoice", "Balance Transaction"]:
			handlers = json.dumps(hooks["doc_events"].get(doctype, {}))
			self.assertNotIn("press_tr.press_identity", handlers)
		self.assertIn("press_tr.press_identity.operators.install_permissions", hooks["after_install"])
		self.assertIn("press_tr.press_identity.operators.install_permissions", hooks["after_migrate"])

	def test_last_role_removal_clears_grants_before_refusal(self):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"groups": [],
			"realm_access": {"roles": []},
		}
		doc = Mock(
			enabled=1,
			user_type="System User",
			roles=[SimpleNamespace(role="Press Support Agent")],
			role_profiles=[],
			role_profile_name=None,
			flags=SimpleNamespace(ignore_permissions=False),
		)
		self.framework.get_doc.return_value = doc
		account_module = Mock()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": account_module}):
			with self.assertRaises(PermissionError):
				self.policy.bind_operator(claims)
		doc.remove.assert_called_once_with(doc.roles[0])
		account_module.save_authorized_document.assert_called_once_with(doc)
		self.framework.db.commit.assert_called_once()

	def test_role_profile_cannot_restore_billing_role(self):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"iat": ISSUED_AT,
			"groups": ["/platform-operator"],
			"realm_access": {"roles": ["ops-support"]},
		}
		doc = Mock(
			enabled=1,
			user_type="System User",
			roles=[],
			role_profiles=[SimpleNamespace(role_profile="Old Billing")],
			role_profile_name=None,
		)
		self.framework.get_doc.return_value = doc
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			with self.assertRaises(PermissionError):
				self.policy.bind_operator(claims)

	def test_upgrade_removes_extra_billing_rights_without_editing_customer_rows(self):
		permissions = Mock()
		self.framework.db.exists.return_value = True
		self.framework.get_all.return_value = ["fixture-permission"]
		row = Mock(permlevel=0, if_owner=0)
		self.framework.get_doc.return_value = row
		with patch.dict(sys.modules, {"frappe.permissions": permissions}):
			self.policy.install_permissions()
		row.set.assert_any_call("delete", 0)
		row.set.assert_any_call("write", 0)
		# AJA-3485: an older install can leave mask or impersonate on. The upgrade clears both.
		row.set.assert_any_call("mask", 0)
		row.set.assert_any_call("impersonate", 0)
		for call in self.framework.get_all.call_args_list:
			self.assertEqual(call.kwargs["filters"]["role"], "Press Ops Billing")

	def signed_claims(self, issued_at, realm_roles=("ops-billing",), groups=("/platform-operator",)):
		claims = {
			"iss": "https://login.example.test/realms/platform",
			"sub": "billing-sub",
			"groups": list(groups),
			"realm_access": {"roles": list(realm_roles)},
		}
		if issued_at is not None:
			claims["iat"] = issued_at
		return claims

	def operator_user(self, roles=()):
		doc = Mock(
			enabled=1,
			user_type="System User",
			roles=[SimpleNamespace(role=role) for role in roles],
			role_profiles=[],
			role_profile_name=None,
			flags=SimpleNamespace(ignore_permissions=False),
		)
		self.framework.get_doc.return_value = doc
		return doc

	def test_stale_token_cannot_restore_removed_role(self):
		# AJA-5483: two sign-ins race. The newer token removed ops-billing and was stored first.
		# The older token still carries the role and must not bring it back.
		self.stored_iat = ISSUED_AT
		self.operator_user()
		account_module = Mock()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": account_module}):
			with self.assertRaises(PermissionError):
				self.policy.bind_operator(self.signed_claims(ISSUED_AT - 1))
		self.framework.get_doc.assert_not_called()
		account_module.save_authorized_document.assert_not_called()
		self.framework.db.set_value.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_stale_check_reads_the_locked_identity_link(self):
		# The stored issue time is read under the same row lock that serializes the two sign-ins.
		self.operator_user()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			self.policy.bind_operator(self.signed_claims(ISSUED_AT))
		reads = [
			call for call in self.framework.db.get_value.call_args_list if call.args[0] == "PTR Identity Link"
		]
		self.assertTrue(reads)
		self.assertIn("last_token_iat", reads[0].args[2])
		self.assertIs(reads[0].kwargs.get("for_update"), True)

	def test_newer_token_records_its_issue_time(self):
		self.stored_iat = ISSUED_AT - 60
		doc = self.operator_user()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			self.policy.bind_operator(self.signed_claims(ISSUED_AT))
		doc.append.assert_called_once_with("roles", {"role": "Press Ops Billing"})
		self.framework.db.set_value.assert_called_once_with(
			"PTR Identity Link", "fixture-link", "last_token_iat", ISSUED_AT, update_modified=False
		)

	def test_token_from_the_same_second_is_accepted(self):
		# iat has one-second resolution. Two callbacks of one person can carry the same value.
		self.stored_iat = ISSUED_AT
		self.operator_user()
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			link = self.policy.bind_operator(self.signed_claims(ISSUED_AT))
		self.assertEqual(link.user, "billing@example.test")

	def test_revocation_stores_issue_time_before_its_commit(self):
		# The last role removal commits before refusing. The issue time must be in that commit,
		# otherwise an older token could still restore the role afterwards.
		order = []
		self.framework.db.set_value.side_effect = lambda *args, **kwargs: order.append("set_value")
		self.framework.db.commit.side_effect = lambda: order.append("commit")
		self.operator_user(["Press Ops Billing"])
		with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
			with self.assertRaises(PermissionError):
				self.policy.bind_operator(self.signed_claims(ISSUED_AT, realm_roles=(), groups=()))
		self.assertEqual(order, ["set_value", "commit"])
		self.framework.db.set_value.assert_called_once_with(
			"PTR Identity Link", "fixture-link", "last_token_iat", ISSUED_AT, update_modified=False
		)

	def test_missing_or_malformed_issue_time_is_denied_before_writes(self):
		for issued_at in [None, str(ISSUED_AT), float(ISSUED_AT), True, 0, -1]:
			with self.subTest(issued_at=issued_at):
				self.framework.get_doc.reset_mock()
				self.operator_user()
				with patch.dict(sys.modules, {"press_tr.press_identity.accounts": Mock()}):
					with self.assertRaises(PermissionError):
						self.policy.bind_operator(self.signed_claims(issued_at))
				self.framework.get_doc.assert_not_called()
				self.framework.db.set_value.assert_not_called()

	def test_identity_link_doctype_stores_last_token_issue_time(self):
		definition = json.loads(
			(SOURCE.parent / "doctype/ptr_identity_link/ptr_identity_link.json").read_text(encoding="utf-8")
		)
		fields = {field["fieldname"]: field for field in definition["fields"]}
		field = fields["last_token_iat"]
		self.assertEqual(field["fieldtype"], "Long Int")
		self.assertTrue(field["read_only"])
		self.assertTrue(field["description"])
		self.assertIn("last_token_iat", definition["field_order"])
