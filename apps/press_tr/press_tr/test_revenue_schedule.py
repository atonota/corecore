# SPDX-License-Identifier: AGPL-3.0
"""CC-P350: only a System Manager may build and export the revenue table over HTTP."""

import re
from uuid import uuid4

ROUTE = "/api/method/press_tr.revenue_schedule.export_revenue_schedule"


class RevenueScheduleAccessTests:
	def test_export_revenue_schedule_guest_denied(self):
		self.assertEqual(self.exchange("POST", ROUTE)[0], 403)

	def test_export_revenue_schedule_foreign_data_denied(self):
		# A signed-in Press customer is not a System Manager. No revenue line is written or shown.
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-Frappe-CSRF-Token": csrf}
		self.assertEqual(self.exchange("POST", ROUTE, headers)[0], 403)
