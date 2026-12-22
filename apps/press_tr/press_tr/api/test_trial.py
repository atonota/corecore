# SPDX-License-Identifier: AGPL-3.0
import json
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.trial.start"
SIGNUP_ROUTE = "/api/method/press_tr.api.trial.request_signup"


class TrialAccessTests:
	def test_start_guest_denied(self):
		# G-79: a trial starts only for a signed-in team owner or admin.
		headers = {"Content-Type": "application/json"}
		body = json.dumps({"product": "sample-product"})
		self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)

	def test_start_foreign_data_denied(self):
		# The team comes from the session. A request that names another team is refused.
		headers = self.customer_headers()
		for foreign_field in ("team", "account_request"):
			with self.subTest(foreign_field=foreign_field):
				body = json.dumps({"product": "sample-product", foreign_field: uuid4().hex})
				self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)
		# The same session without a foreign field passes the access check: the product is unknown.
		body = json.dumps({"product": "sample-product"})
		self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 404)

	def test_request_signup_guest_denied(self):
		# Guests may ask for a trial, but only with POST.
		self.assertEqual(self.exchange("GET", f"{SIGNUP_ROUTE}?email=person@example.test&product=sample-product")[0], 403)

	def test_request_signup_foreign_data_denied(self):
		# The request accepts only an address, a product and the consent. It cannot name a team.
		headers = {"Content-Type": "application/json"}
		body = json.dumps({"email": "person@example.test", "product": "sample-product", "consent": True, "team": uuid4().hex})
		self.assertEqual(self.exchange("POST", SIGNUP_ROUTE, headers, body)[0], 403)
