# SPDX-License-Identifier: MIT
"""CC-P762: a closing company can withdraw for 32 days, then it is closed permanently.

identity-sync sends `closed` through `provisioning.set_company_status`. Access stops at once, but the
company stays suspended with its closing time. A reopening request in the period opens it and removes
the time. On day 33 the request is refused and the company stays closed. All sites are invented.
"""

from datetime import datetime, timedelta
from typing import ClassVar
from unittest.mock import patch

from platform_core.tests import test_cc_75 as base

company_status = base.company_status
CompanyClosed = base.CompanyClosed
SITE = "ccp762-kapanan-a.example.test"
CLOSED_AT = datetime(2026, 12, 1, 9, 0)


class WithdrawalPeriodTest(base._CompanySiteCase):
	STATUSES: ClassVar[dict[str, str]] = {SITE: company_status.ACTIVE}

	def setUp(self):
		super().setUp()
		self.now = CLOSED_AT
		# The site config has no period, so the default of 32 days applies.
		patcher = patch("platform_core.identity.company_status.now_datetime", lambda: self.now)
		patcher.start()
		self.addCleanup(patcher.stop)
		self.closing = self.identity_sync(SITE, "closed")

	def on_day(self, day: int):
		self.now = CLOSED_AT + timedelta(days=day)

	def test_b_closing_stops_access_and_keeps_the_company_suspended_with_its_closing_time(self):
		self.assertFalse(self.closing["members_can_request_access"])
		self.assertEqual(self.sites.statuses[SITE], company_status.SUSPENDED)
		self.assertEqual(self.sites.closed_at[SITE], CLOSED_AT.isoformat())
		stored = self.sign_in(SITE, "p762a" + "a" * 27)
		with self.assertRaises(base.frappe.SessionExpired):
			self.request(SITE, "p762a" + "a" * 27, stored)
		# A repeated closing event on day 5 keeps the first closing time.
		self.on_day(5)
		self.identity_sync(SITE, "closed")
		self.assertEqual(self.sites.closed_at[SITE], CLOSED_AT.isoformat())
		self.now = CLOSED_AT + timedelta(days=32, seconds=-1)
		self.assertEqual(company_status.service().status(SITE), company_status.SUSPENDED)

	def test_b1_withdrawal_on_day_10_reopens_the_company_and_removes_the_closing_time(self):
		self.on_day(10)

		reopened = self.identity_sync(SITE, "active")

		self.assertEqual(reopened, {"site": SITE, "status": "active", "members_can_request_access": True})
		self.assertEqual(self.sites.statuses[SITE], company_status.ACTIVE)
		self.assertIsNone(self.sites.closed_at[SITE])
		stored = self.sign_in(SITE, "p762b" + "b" * 27)
		member = self.request(SITE, "p762b" + "b" * 27, stored)
		self.assertEqual(member["site"], SITE)
		# The day 0 closing time is gone, so day 40 does not close the reopened company.
		self.on_day(40)
		self.assertEqual(company_status.service().status(SITE), company_status.ACTIVE)

	def test_b7_withdrawal_on_day_33_is_refused_and_the_company_stays_closed(self):
		self.on_day(33)
		writes = list(self.sites.writes)

		for wanted in ("active", "suspended"):
			with self.subTest(wanted=wanted), self.assertRaises(CompanyClosed):
				self.identity_sync(SITE, wanted)

		self.assertEqual(self.sites.writes, writes)
		self.assertEqual(company_status.service().status(SITE), company_status.CLOSED)
		self.assertEqual(self.identity_sync(SITE, "closed")["status"], "closed")
		self.assertFalse(company_status.service().access_open(SITE))
