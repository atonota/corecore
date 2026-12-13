# SPDX-License-Identifier: AGPL-3.0
"""Checks for the outgoing mail defaults of G-47. The module does not import Frappe (O-69)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from press_tr.outbound_email.configuration import release_group_defaults

# DevOps writes these on the server. They never come from the repository.
SERVER_SIDE_KEYS = {"mail_server", "mail_login", "mail_password", "auto_email_id", "email_sender_name"}


class ReleaseGroupDefaultsTest(unittest.TestCase):
	def test_relay_is_reached_with_starttls_on_port_587(self):
		defaults = release_group_defaults()
		self.assertEqual(
			(defaults["mail_port"], defaults["use_tls"], defaults["use_ssl"]),
			(587, 1, 0),
		)

	def test_sender_address_and_sender_name_come_from_the_account(self):
		defaults = release_group_defaults()
		self.assertEqual(defaults["always_use_account_email_id_as_sender"], 1)
		self.assertEqual(defaults["always_use_account_name_as_sender_name"], 1)
		self.assertEqual(defaults["email_retry_limit"], 3)

	def test_defaults_carry_no_address_and_no_credential(self):
		defaults = release_group_defaults()
		self.assertFalse(SERVER_SIDE_KEYS & defaults.keys())
		self.assertTrue(all(type(setting) is int for setting in defaults.values()))


if __name__ == "__main__":
	unittest.main()
