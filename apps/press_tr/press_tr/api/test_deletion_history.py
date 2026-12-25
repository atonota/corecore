# SPDX-License-Identifier: AGPL-3.0
import re
from uuid import uuid4

RECORD_ROUTE = "/api/method/press_tr.api.deletion_history.record_deletion_outcome?team=company-a"
SYNC_ROUTE = "/api/method/press_tr.api.deletion_history.sync_deletion_history?team=company-a"
HISTORY_ROUTE = "/api/method/press_tr.api.deletion_history.get_deletion_history?team=company-a"


class DeletionHistoryAccessTests:
	def _customer_csrf_headers(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		return {**session, "X-Frappe-CSRF-Token": csrf}

	def test_record_deletion_outcome_guest_denied(self):
		self.assertEqual(self.exchange("POST", RECORD_ROUTE)[0], 403)

	def test_record_deletion_outcome_foreign_data_denied(self):
		headers = self._customer_csrf_headers()
		self.assertEqual(self.exchange("POST", RECORD_ROUTE, headers)[0], 403)

	def test_sync_deletion_history_guest_denied(self):
		self.assertEqual(self.exchange("POST", SYNC_ROUTE)[0], 403)

	def test_sync_deletion_history_foreign_data_denied(self):
		headers = self._customer_csrf_headers()
		self.assertEqual(self.exchange("POST", SYNC_ROUTE, headers)[0], 403)

	def test_get_deletion_history_guest_denied(self):
		self.assertEqual(self.exchange("GET", HISTORY_ROUTE)[0], 403)

	def test_get_deletion_history_foreign_data_denied(self):
		headers = self._customer_csrf_headers()
		self.assertEqual(self.exchange("GET", HISTORY_ROUTE, headers)[0], 403)
