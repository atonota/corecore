# SPDX-License-Identifier: AGPL-3.0
"""CC-P330: the support SLA methods answer only a System Manager. Every other caller gets 403."""

import json
import re
from uuid import uuid4

PREFIX = "/api/method/press_tr.api.support_sla."
RESPONSE_TIME = {
	"team": "cc-p330-team",
	"language": "de",
	"opened_at": "2026-12-04T17:00:00+01:00",
	"answered_at": "2026-12-07T09:30:00+01:00",
}
SERVICE_CREDIT = {"team": "cc-p330-team", "outage_minutes": 300}


class SupportSlaAccessTests:
	def _customer_headers_with_csrf(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		return {**session, "Content-Type": "application/json", "X-Frappe-CSRF-Token": csrf}

	def _post(self, method, body, headers=None):
		return self.exchange("POST", PREFIX + method, headers or {}, json.dumps(body).encode())

	def test_response_time_guest_denied(self):
		self.assertEqual(self._post("response_time", RESPONSE_TIME)[0], 403)

	def test_response_time_foreign_data_denied(self):
		# A signed-in customer cannot read any team's support contract through this method.
		headers = self._customer_headers_with_csrf()
		self.assertEqual(self._post("response_time", RESPONSE_TIME, headers)[0], 403)

	def test_service_credit_guest_denied(self):
		self.assertEqual(self._post("service_credit", SERVICE_CREDIT)[0], 403)

	def test_service_credit_foreign_data_denied(self):
		headers = self._customer_headers_with_csrf()
		self.assertEqual(self._post("service_credit", SERVICE_CREDIT, headers)[0], 403)
