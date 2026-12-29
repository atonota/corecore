# SPDX-License-Identifier: MIT
"""Guest and foreign-data refusals for `platform_core.api.signature_verification` (CC-P320, G-143)."""

import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_p320 import (
	GUEST,
	OUTSIDER,
	PADES_FILE_ID,
	PRIVATE_FOREIGN_FILE_ID,
	READER,
	CCP320TrialSite,
	StandInPermissionError,
)


class TestSignatureVerificationEndpoint(unittest.TestCase):
	def setUp(self):
		self.site = CCP320TrialSite(verifier_setting="fake")
		self.addCleanup(self.site.close)

	def test_verify_file_signature_guest_denied(self):
		with self.assertRaises(StandInPermissionError) as refused:
			self.site.verify(GUEST, PADES_FILE_ID)
		self.assertEqual(refused.exception.http_status_code, 403)
		self.assertEqual(self.site.files[PADES_FILE_ID].read_calls, 0)

	def test_verify_file_signature_foreign_data_denied(self):
		with self.assertRaises(StandInPermissionError) as foreign_file_refused:
			self.site.verify(READER, PRIVATE_FOREIGN_FILE_ID)
		self.assertEqual(foreign_file_refused.exception.http_status_code, 403)
		self.assertEqual(self.site.files[PRIVATE_FOREIGN_FILE_ID].read_calls, 0)

		with self.assertRaises(StandInPermissionError) as outsider_refused:
			self.site.verify(OUTSIDER, PADES_FILE_ID)
		self.assertEqual(outsider_refused.exception.http_status_code, 403)
		self.assertEqual(self.site.files[PADES_FILE_ID].read_calls, 0)


if __name__ == "__main__":
	unittest.main()
