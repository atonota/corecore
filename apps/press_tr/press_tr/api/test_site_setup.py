# SPDX-License-Identifier: AGPL-3.0
import json
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.site_setup.request_company_site"


class SiteSetupAccessTests:
	def test_request_company_site_guest_denied(self):
		# CC-04: only a signed-in team owner or admin may open a company site.
		headers = {"Content-Type": "application/json", "Idempotency-Key": str(uuid4())}
		body = json.dumps({"company_name": "Example Company"})
		self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)

	def test_request_company_site_foreign_data_denied(self):
		# The team comes from the session. A request that names another team or site is refused.
		headers = {**self.customer_headers(), "Idempotency-Key": str(uuid4())}
		for foreign_field in ("team", "site"):
			with self.subTest(foreign_field=foreign_field):
				body = json.dumps({"company_name": "Example Company", foreign_field: uuid4().hex})
				self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)
		# The same session without a foreign field passes the access check. The test site has no
		# company site setup, so the endpoint answers 503 and opens no site.
		body = json.dumps({"company_name": "Example Company"})
		self.assertNotEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)
