# SPDX-License-Identifier: AGPL-3.0
"""CC-P337: only a System Manager may start the ECB rate update over HTTP."""

import re
from uuid import uuid4

ROUTE = "/api/method/press_tr.ecb_rates.refresh_rates"


class EcbRatesAccessTests:
	def test_refresh_rates_guest_denied(self):
		self.assertEqual(self.exchange("POST", ROUTE)[0], 403)

	def test_refresh_rates_foreign_data_denied(self):
		# A signed-in Press customer is not a System Manager. Press fetches no rate for them.
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-Frappe-CSRF-Token": csrf}
		self.assertEqual(self.exchange("POST", ROUTE, headers)[0], 403)
