# SPDX-License-Identifier: AGPL-3.0
import json
from uuid import uuid4

ROUTE = "/api/method/press_tr.api.team.invite"
CREATE_INVITATION_ROUTE = "/api/method/press_tr.api.team.create_invitation"
ACCEPT_INVITATION_ROUTE = "/api/method/press_tr.api.team.accept_invitation"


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

	def test_invite_user_limit_returns_429(self):
		# AJA-4097: the limit follows the signed-in user. The request carries no client address.
		from press_tr.api.team import INVITE_LIMIT

		headers = self.customer_headers()
		body = json.dumps({"email": "invited@example.test"})
		statuses = [self.exchange("POST", ROUTE, headers, body)[0] for _attempt in range(INVITE_LIMIT + 1)]
		self.assertEqual(statuses[-1], 429)
		self.assertNotIn(403, statuses)

	def test_create_invitation_guest_denied(self):
		# CC-08: only a signed-in team owner or admin makes an invitation link.
		headers = {"Content-Type": "application/json"}
		body = json.dumps({"email": "invited@example.test"})
		self.assertEqual(self.exchange("POST", CREATE_INVITATION_ROUTE, headers, body)[0], 403)

	def test_create_invitation_foreign_data_denied(self):
		# CC-08: the team comes from the session. A request that names another team is refused.
		headers = self.customer_headers()
		for foreign_field in ("team", "organization_id"):
			with self.subTest(foreign_field=foreign_field):
				body = json.dumps({"email": "invited@example.test", foreign_field: uuid4().hex})
				self.assertEqual(self.exchange("POST", CREATE_INVITATION_ROUTE, headers, body)[0], 403)
		body = json.dumps({"email": "invited@example.test"})
		self.assertNotEqual(self.exchange("POST", CREATE_INVITATION_ROUTE, headers, body)[0], 403)

	def test_accept_invitation_guest_denied(self):
		# CC-08: a person without a session cannot use an invitation link.
		headers = {"Content-Type": "application/json"}
		body = json.dumps({"key": "k" * 43})
		self.assertEqual(self.exchange("POST", ACCEPT_INVITATION_ROUTE, headers, body)[0], 403)

	def test_accept_invitation_foreign_data_denied(self):
		# CC-08: the request cannot name a team or an address. An unknown key adds no member.
		headers = self.customer_headers()
		for foreign_field in ("team", "email"):
			with self.subTest(foreign_field=foreign_field):
				body = json.dumps({"key": "k" * 43, foreign_field: uuid4().hex})
				self.assertEqual(self.exchange("POST", ACCEPT_INVITATION_ROUTE, headers, body)[0], 403)
		body = json.dumps({"key": "k" * 43})
		self.assertEqual(self.exchange("POST", ACCEPT_INVITATION_ROUTE, headers, body)[0], 403)
