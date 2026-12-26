# SPDX-License-Identifier: MIT
"""Authorization tests of the consent endpoints (CC-P216, G-143).

The endpoints are open to guests, because the consent screen asks before sign-in. So "guest denied"
means this: a guest never reaches the record of a signed-in user, and a guest without consent never
reaches a measurement vendor. "Foreign data denied" means this: a signed-in user who sends the id of
another person's record still reaches only the own record.

The site stand-in is `ConsentSite` of `platform_core/tests/test_cc_p216.py`. Every value is made up.
"""

import unittest

from platform_core.tests.test_cc_p216 import DOCTYPE, PURPOSES, REAL_FRAPPE, ConsentSite

OWNER = "cc-p216.sahip@example.test"
OTHER = "cc-p216.baska@example.test"
VENDOR_URL = "https://measure.cc-p216.example.test/collect"
EVENT = {"name": "page_view"}


def _row_of(site: ConsentSite, user: str) -> dict:
	return next(row for row in site.rows(DOCTYPE) if row.get("user") == user)


def _sign_in(site: ConsentSite, user: str) -> None:
	site.frappe.session.user = site.frappe.local.session.user = user


@unittest.skipIf(REAL_FRAPPE, "The bench runs the same flow with the real database.")
class ConsentEndpointAuthorizationTests(unittest.TestCase):
	def owner_site(self, name: str) -> tuple[ConsentSite, dict]:
		site = ConsentSite(name, user=OWNER, vendor_urls=dict.fromkeys(PURPOSES, VENDOR_URL))
		owned = site.call("save_preferences", preferences=dict.fromkeys(PURPOSES, True))
		return site, owned

	def test_save_preferences_guest_denied(self):
		site, owned = self.owner_site("cc-p216-auth-1.localhost")
		_sign_in(site, "Guest")
		answer = site.call(
			"save_preferences", consent_id=owned["consent_id"], preferences={"performance": False}
		)
		self.assertNotEqual(answer["consent_id"], owned["consent_id"])
		self.assertEqual(_row_of(site, OWNER)["performance"], 1)

	def test_save_preferences_foreign_data_denied(self):
		site, owned = self.owner_site("cc-p216-auth-2.localhost")
		_sign_in(site, OTHER)
		answer = site.call(
			"save_preferences", consent_id=owned["consent_id"], preferences={"performance": False}
		)
		self.assertNotEqual(answer["consent_id"], owned["consent_id"])
		self.assertEqual(_row_of(site, OWNER)["performance"], 1)
		self.assertEqual(_row_of(site, OTHER)["performance"], 0)

	def test_get_preferences_guest_denied(self):
		site, owned = self.owner_site("cc-p216-auth-3.localhost")
		_sign_in(site, "Guest")
		answer = site.call("get_preferences", consent_id=owned["consent_id"])
		self.assertFalse(answer["has_record"])
		self.assertEqual(answer["purposes"], dict.fromkeys(PURPOSES, False))

	def test_get_preferences_foreign_data_denied(self):
		site, owned = self.owner_site("cc-p216-auth-4.localhost")
		_sign_in(site, OTHER)
		answer = site.call("get_preferences", consent_id=owned["consent_id"])
		self.assertFalse(answer["has_record"])
		self.assertNotEqual(answer["consent_id"], owned["consent_id"])

	def test_withdraw_consent_guest_denied(self):
		site, owned = self.owner_site("cc-p216-auth-5.localhost")
		_sign_in(site, "Guest")
		site.call("withdraw_consent", consent_id=owned["consent_id"])
		self.assertEqual(_row_of(site, OWNER)["personalization"], 1)
		self.assertFalse(_row_of(site, OWNER).get("withdrawn_at"))

	def test_withdraw_consent_foreign_data_denied(self):
		site, owned = self.owner_site("cc-p216-auth-6.localhost")
		_sign_in(site, OTHER)
		site.call("withdraw_consent", consent_id=owned["consent_id"])
		self.assertEqual(_row_of(site, OWNER)["personalization"], 1)
		self.assertTrue(_row_of(site, OTHER)["withdrawn_at"])

	def test_measure_guest_denied(self):
		site, owned = self.owner_site("cc-p216-auth-7.localhost")
		_sign_in(site, "Guest")
		answer = site.call("measure", consent_id=owned["consent_id"], purpose="performance", event=EVENT)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_consent"})
		self.assertEqual(site.vendor_calls, [])

	def test_measure_foreign_data_denied(self):
		site, owned = self.owner_site("cc-p216-auth-8.localhost")
		_sign_in(site, OTHER)
		answer = site.call("measure", consent_id=owned["consent_id"], purpose="performance", event=EVENT)
		self.assertEqual(answer, {"forwarded": False, "reason": "no_consent"})
		self.assertEqual(site.vendor_calls, [])


if __name__ == "__main__":
	unittest.main()
