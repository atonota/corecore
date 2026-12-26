# SPDX-License-Identifier: MIT
"""Person names at the public invitation endpoint on an isolated in-memory site."""

from unittest.mock import Mock, patch

from platform_core.tests.test_cc_33 import SECOND_ADMIN, LastTenantAdminCase, identity_api, user_admin


class TestPersonName(LastTenantAdminCase):
	def setUp(self):
		super().setUp()
		self.site.session.user = SECOND_ADMIN
		framework = user_admin.frappe
		framework.conf = {"keycloak_organization_id": "cc-p264"}
		framework.local = Mock(site="cc-p264", lang="tr")
		framework.db.get_value = Mock(return_value=None)
		framework.logger = Mock()
		self.sync = self.enterContext(patch.object(user_admin, "_call"))
		self.sync.return_value = {"previews": [], "preview_digest": "a" * 64}

	def invite(self, **fields):
		body = {"email": "person@example.test", "dry_run": True, **fields}
		identity_api.frappe.form_dict = body
		return identity_api.invite_user(**body)["display_name"]

	def test_single_name(self):
		self.assertEqual(self.invite(first_name="Sukarno"), "Sukarno")
		self.assertNotIn("last_name", self.sync.call_args.args[0])

	def test_japanese_family_first(self):
		self.assertEqual(self.invite(first_name="Taro", last_name="Yamada", language="ja-JP"), "Yamada Taro")

	def test_session_language_is_bound_to_preview(self):
		user_admin.frappe.local.lang = "ja"
		self.assertEqual(self.invite(first_name="Taro", last_name="Yamada"), "Yamada Taro")
		self.assertEqual(self.sync.call_args.args[0]["language"], "ja")

	def test_two_family_names(self):
		self.assertEqual(
			self.invite(first_name="Gabriel", last_name="García", second_last_name="Márquez", language="es"),
			"Gabriel García Márquez",
		)

	def test_order_overrides_language_on_run(self):
		self.assertEqual(
			self.invite(
				first_name="Taro",
				last_name="Yamada",
				title="Dr.",
				language="ja",
				name_order="given_first",
				pronunciation="たろう",
				dry_run=False,
				preview_digest="a" * 64,
			),
			"Dr. Taro Yamada",
		)
		self.assertEqual(self.sync.call_args.args[0]["pronunciation"], "たろう")

	def test_invalid_order_is_rejected_before_sync(self):
		with self.assertRaises(user_admin.InvalidInput):
			self.invite(first_name="Deniz", name_order="unknown")
		self.sync.assert_not_called()
