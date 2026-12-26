# SPDX-License-Identifier: AGPL-3.0
import re
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.tenant_erasure.erase_closed_tenant?closure=closure-a"


class TenantErasureAccessTests:
	def test_erase_closed_tenant_guest_denied(self):
		self.assertEqual(self.exchange("POST", ROUTE)[0], 403)

	def test_erase_closed_tenant_foreign_data_denied(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		status, _headers, page = self.exchange("GET", "/account-deletion", session)
		self.assertEqual(status, 200)
		csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page).group(1).decode()
		headers = {**session, "X-Frappe-CSRF-Token": csrf}
		self.assertEqual(self.exchange("POST", ROUTE, headers)[0], 403)
