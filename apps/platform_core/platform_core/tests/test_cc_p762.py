# SPDX-License-Identifier: MIT
"""CC-P762: a closing company can withdraw for 32 days, then it is closed permanently.

identity-sync sends `closed` with the end of the withdrawal period from Press through
`provisioning.set_company_status`. Access stops at once, but the company stays suspended with that
end. Only an explicit withdrawal in the period opens it and removes the end. On day 33 the request is
refused and the company stays closed. Token identities stay out too. All sites are invented.
"""

import ast
from datetime import datetime, timedelta
from typing import ClassVar
from unittest.mock import patch

from platform_core.tests import test_cc_75 as base

company_status = base.company_status
session_policy = base.session_policy
CompanyClosed = base.CompanyClosed
SITE = "ccp762-kapanan-a.example.test"
CLOSED_AT = datetime(2026, 12, 1, 9, 0)
# Press computes the end from its single withdrawal setting (32 days) and sends it.
UNTIL = (CLOSED_AT + timedelta(days=32)).isoformat()
SERVICE_USER = "ccp762-servis@example.test"


class WithdrawalPeriodTest(base._CompanySiteCase):
	STATUSES: ClassVar[dict[str, str]] = {SITE: company_status.ACTIVE}

	def setUp(self):
		super().setUp()
		self.now = CLOSED_AT
		patcher = patch("platform_core.identity.company_status.now_datetime", lambda: self.now)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.closing = self.identity_sync(SITE, "closed", withdraw_until=UNTIL)

	def on_day(self, day: int):
		self.now = CLOSED_AT + timedelta(days=day)

	def withdraw(self) -> dict:
		return self.identity_sync(SITE, "active", withdraw=True)

	def token_request(self, user: str):
		"""A ServiceKey, mobile or API key identity: the token hook named the user, no cookie session."""
		base.frappe.local.site = SITE
		base.frappe.local.session = base.frappe._dict(sid=user, user=user, data=base.frappe._dict())
		session_policy.refuse_token_of_inactive_company()

	def test_b_closing_stops_access_and_keeps_the_company_suspended_with_the_press_end(self):
		self.assertFalse(self.closing["members_can_request_access"])
		self.assertEqual(self.sites.statuses[SITE], company_status.SUSPENDED)
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)
		stored = self.sign_in(SITE, "p762a" + "a" * 27)
		with self.assertRaises(base.frappe.SessionExpired):
			self.request(SITE, "p762a" + "a" * 27, stored)
		# A repeated closing event on day 5 keeps the first end.
		self.on_day(5)
		self.identity_sync(SITE, "closed", withdraw_until=(self.now + timedelta(days=32)).isoformat())
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)
		self.now = CLOSED_AT + timedelta(days=32, seconds=-1)
		self.assertEqual(company_status.service().status(SITE), company_status.SUSPENDED)

	def test_b1_withdrawal_on_day_10_reopens_the_company_and_removes_the_end_first(self):
		self.on_day(10)
		writes = len(self.sites.writes)

		reopened = self.withdraw()

		self.assertEqual(reopened, {"site": SITE, "status": "active", "members_can_request_access": True})
		self.assertEqual(
			self.sites.writes[writes:], [(SITE, "withdraw_until=None"), (SITE, company_status.ACTIVE)]
		)
		stored = self.sign_in(SITE, "p762b" + "b" * 27)
		self.assertEqual(self.request(SITE, "p762b" + "b" * 27, stored)["site"], SITE)
		# The end is gone, so day 40 does not close the reopened company.
		self.on_day(40)
		self.assertEqual(company_status.service().status(SITE), company_status.ACTIVE)

	def test_b7_withdrawal_on_day_33_is_refused_and_the_company_stays_closed(self):
		self.on_day(33)
		writes = list(self.sites.writes)

		for wanted, fields in (("active", {"withdraw": True}), ("active", {}), ("suspended", {})):
			with self.subTest(wanted=wanted, fields=fields), self.assertRaises(CompanyClosed):
				self.identity_sync(SITE, wanted, **fields)

		self.assertEqual(self.sites.writes, writes)
		self.assertEqual(company_status.service().status(SITE), company_status.CLOSED)
		self.assertEqual(self.identity_sync(SITE, "closed")["status"], "closed")
		self.assertFalse(company_status.service().access_open(SITE))

	def test_active_after_a_payment_does_not_cancel_the_closing(self):
		self.on_day(3)
		writes = list(self.sites.writes)
		for withdraw in (None, False):
			with self.subTest(withdraw=withdraw), self.assertRaises(CompanyClosed):
				self.identity_sync(SITE, "active", withdraw=withdraw)
		with self.assertRaises(base.InvalidInput):
			self.identity_sync(SITE, "active", withdraw="true")
		self.assertEqual(self.sites.writes, writes)
		self.assertEqual(self.sites.withdraw_until[SITE], UNTIL)

	def test_wrong_end_is_refused_and_access_stays_closed(self):
		for index, wrong in enumerate(("32", "yarın", CLOSED_AT.isoformat(), "2026-11-30T09:00:00", 32, None)):
			site = f"ccp762-yanlis-{index}.example.test"
			with self.subTest(wrong=wrong):
				with self.assertRaises(base.InvalidInput):
					self.identity_sync(site, "closed", withdraw_until=wrong)
				self.assertEqual(self.sites.statuses[site], company_status.SUSPENDED)
				self.assertNotIn(site, self.sites.withdraw_until)
				self.assertFalse(company_status.service().access_open(site))
		# A broken stored end fails closed.
		self.sites.withdraw_until[SITE] = "bozuk"
		self.assertEqual(company_status.service().status(SITE), company_status.CLOSED)

	def test_tokens_of_a_closing_company_are_refused_but_identity_sync_reopens_it(self):
		for user in (SERVICE_USER, base.MEMBER):
			with self.subTest(user=user), self.assertRaises(base.frappe.AuthenticationError):
				self.token_request(user)
		# identity-sync acts as Administrator with its service token and withdraws the closure.
		self.token_request("Administrator")
		self.on_day(10)
		self.withdraw()
		self.token_request(SERVICE_USER)
		self.assertEqual(base.frappe.local.session.user, SERVICE_USER)

	def test_token_hook_runs_after_every_credential_hook(self):
		tree = ast.parse((base.PACKAGE / "hooks.py").read_text(encoding="utf-8"))
		[hooks] = [
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "auth_hooks"
		]
		index = hooks.index("platform_core.identity.session_policy.refuse_token_of_inactive_company")
		for credential in (
			"platform_core.access.service_keys.authenticate_request",
			"platform_core.identity.service_token.validate",
			"platform_core.ai.agent_token.authenticate_request",
			"platform_core.ai.oauth.authenticate_request",
		):
			self.assertLess(hooks.index(credential), index)
