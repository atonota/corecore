# SPDX-License-Identifier: MIT
"""The bootstrap names the site's environment, so a trial site never calls itself live."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from platform_core.shell.bootstrap import compact_bootstrap, get_bootstrap
from platform_core.shell.cache import bump_permission_version


class TestBootstrapEnvironment(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		bump_permission_version()

	def environment(self, configured) -> str:
		with patch.dict(frappe.local.conf, {"site_environment": configured}):
			return get_bootstrap(frappe.session.user)["environment"]

	def test_no_setting_and_the_names_of_the_live_environment_are_live(self):
		for configured in (None, "", " ", "live", "Live", "prod", "PROD", "production"):
			with self.subTest(configured=configured):
				self.assertEqual(self.environment(configured), "live")

	def test_every_other_name_is_a_trial_site(self):
		for configured in ("alpha", "beta", "rc", "test"):
			with self.subTest(configured=configured):
				self.assertEqual(self.environment(configured), "test")

	def test_a_changed_setting_is_not_hidden_by_the_cache(self):
		self.assertEqual(self.environment(None), "live")
		self.assertEqual(self.environment("alpha"), "test")

	def test_short_response_keeps_the_environment(self):
		with patch.dict(frappe.local.conf, {"site_environment": "alpha"}):
			payload = get_bootstrap(frappe.session.user)
		self.assertEqual(compact_bootstrap(payload)["environment"], "test")
