import json
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.team.invite"


class TeamAccessTests:
	def test_invite_guest_denied(self):
		# G-79: only a signed-in team owner or admin may ask for an invitation preview.
		headers = {"Content-Type": "application/json"}
		body = json.dumps({"email": "invited@example.test"})
		self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)

	def test_invite_foreign_data_denied(self):
		# The team comes from the session. A request that names another team is refused.
		headers = self.customer_headers()
		for foreign_field in ("team", "organization_id"):
			with self.subTest(foreign_field=foreign_field):
				body = json.dumps({"email": "invited@example.test", foreign_field: uuid4().hex})
				self.assertEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)
		# The same session without a foreign field passes the access check.
		body = json.dumps({"email": "invited@example.test"})
		self.assertNotEqual(self.exchange("POST", ROUTE, headers, body)[0], 403)
