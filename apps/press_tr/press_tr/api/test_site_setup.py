# SPDX-License-Identifier: AGPL-3.0
import json
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.site_setup.request_company_site"
PROGRESS_ROUTE = "/api/method/press_tr.api.site_setup.company_site_progress"
METRICS_ROUTE = "/api/method/press_tr.api.site_setup.site_setup_metrics"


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

	def test_company_site_progress_guest_denied(self):
		# CC-70: only a signed-in team owner or admin may see the setup steps.
		route = f"{PROGRESS_ROUTE}?request_id={uuid4()}"
		self.assertEqual(self.exchange("GET", route, {"Content-Type": "application/json"})[0], 403)

	def test_company_site_progress_foreign_data_denied(self):
		# The team comes from the session. A request that names another team or site is refused.
		headers = self.customer_headers()
		for foreign_field in ("team", "site"):
			with self.subTest(foreign_field=foreign_field):
				route = f"{PROGRESS_ROUTE}?request_id={uuid4()}&{foreign_field}={uuid4().hex}"
				self.assertEqual(self.exchange("GET", route, headers)[0], 403)
		# Without a foreign field the access check passes. The number is unknown, so the answer is 404.
		self.assertEqual(self.exchange("GET", f"{PROGRESS_ROUTE}?request_id={uuid4()}", headers)[0], 404)

	def test_site_setup_metrics_guest_denied(self):
		# CC-P195: only the press-metrics service token may read the setup counts.
		self.assertEqual(self.exchange("GET", METRICS_ROUTE)[0], 403)

	def test_site_setup_metrics_foreign_data_denied(self):
		# A token of another Keycloak client and a signed-in customer session get no setup counts.
		identity_sync = {"Authorization": f"Bearer {self.token()}"}
		self.assertEqual(self.exchange("GET", METRICS_ROUTE, identity_sync)[0], 403)
		self.assertEqual(self.exchange("GET", METRICS_ROUTE, self.customer_headers())[0], 403)
		# The endpoint takes no query field, so no caller can ask for one team.
		metrics = {"Authorization": f"Bearer {self.token(authorized_party='press-metrics')}"}
		self.assertEqual(self.exchange("GET", f"{METRICS_ROUTE}?team={uuid4().hex}", metrics)[0], 403)
