# SPDX-License-Identifier: MIT
"""Security gate refusal tests for the `platform_core.api.web_push` endpoints (CC-P362).

Each whitelisted endpoint has a `_guest_denied` and a `_foreign_data_denied` test. When a Frappe
bench site is open, the tests exercise the HTTP request path; without a bench site, they run
against the isolated `CcP362TrialSite` stand-in. No request leaves the process.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

from platform_core.tests.test_cc_p362 import (
	SAMPLE_AUTH,
	SAMPLE_ENDPOINT,
	SAMPLE_P256DH,
	SECOND_ENDPOINT,
	CcP362TrialSite,
	ForbiddenError,
)

OWNER = "webpush.sahip@cc-p362.example.test"
OTHER = "webpush.diger@cc-p362.example.test"


class TestWebPushEndpointRefusals(unittest.TestCase):
	def setUp(self) -> None:
		self.site = CcP362TrialSite()
		self.site.add_member(OWNER, language="tr")
		self.site.add_member(OTHER, language="en")
		self.modules = self.site.activate(self)
		self.site.sign_in(OWNER)
		self.site.call_endpoint(
			self.modules.api.save_web_push_subscription,
			endpoint=SAMPLE_ENDPOINT,
			keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
		)

	def test_get_web_push_status_guest_denied(self) -> None:
		self.site.sign_in("Guest")
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.get_web_push_status)

	def test_get_web_push_status_foreign_data_denied(self) -> None:
		self.site.sign_in(OTHER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.get_web_push_status, user=OWNER)
		own_status = self.site.call_endpoint(self.modules.api.get_web_push_status)
		self.assertFalse(own_status["enabled"])
		self.assertEqual(own_status["subscriptions"], [])

	def test_save_web_push_subscription_guest_denied(self) -> None:
		self.site.sign_in("Guest")
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SECOND_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)

	def test_save_web_push_subscription_foreign_data_denied(self) -> None:
		self.site.sign_in(OTHER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				user=OWNER,
				endpoint=SECOND_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.save_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
				keys={"p256dh": SAMPLE_P256DH, "auth": SAMPLE_AUTH},
			)
		stored_rows = list(self.site.tables["PLT Web Push Subscription"].values())
		self.assertEqual(len(stored_rows), 1)
		self.assertEqual(stored_rows[0]["user"], OWNER)

	def test_delete_web_push_subscription_guest_denied(self) -> None:
		self.site.sign_in("Guest")
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.delete_web_push_subscription)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)

	def test_delete_web_push_subscription_foreign_data_denied(self) -> None:
		self.site.sign_in(OTHER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(self.modules.api.delete_web_push_subscription, user=OWNER)
		with self.assertRaises(ForbiddenError):
			self.site.call_endpoint(
				self.modules.api.delete_web_push_subscription,
				endpoint=SAMPLE_ENDPOINT,
			)
		self.assertEqual(len(self.site.tables["PLT Web Push Subscription"]), 1)


if __name__ == "__main__":
	unittest.main()
