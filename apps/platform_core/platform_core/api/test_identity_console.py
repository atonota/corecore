# SPDX-License-Identifier: MIT
"""HTTP access checks for the “Identity” section (decision 0046). The identity service is fake."""

from platform_core.identity.tests import helpers as h
from platform_core.identity.tests.test_identity_console import APP, FOREIGN, ConsoleCase


class TestIdentityConsoleAccess(ConsoleCase):
	def assert_guest_denied(self, response):
		self.assertIn(response.status_code, (401, 403), response.data[:300])
		self.assertNotIn("message", response.json)
		self.assertEqual((self.service.calls, self.keycloak.grants), ([], 0))

	def assert_foreign_record_denied(self, response):
		"""The service refuses the record of the other organization and the reply names nothing of it."""
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertEqual(response.json["exc_type"], "IdentityConsoleForbidden")
		self.assertNotIn("message", response.json)
		self.assertNotIn(b"Secret app", response.data)
		self.assertEqual(len(self.service.calls), 1)

	def assert_foreign_person_denied(self, response):
		"""The person comes from the session. A named person is refused before any call."""
		self.assertEqual(response.status_code, 400, response.data[:300])
		self.assertNotIn("message", response.json)
		self.assertEqual(self.service.calls, [])

	def test_list_organizations_guest_denied(self):
		self.assert_guest_denied(self.get("list_organizations"))

	def test_list_organizations_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_person_denied(self.get("list_organizations", user=h.MEHMET))
		reply = self.get("list_organizations")
		self.assertEqual([row["organization"] for row in reply.json["message"]["organizations"]], ["ORG-A"])
		self.assertNotIn(b"ORG-B", reply.data)

	def test_create_organization_guest_denied(self):
		self.assert_guest_denied(self.post("create_organization", csrf=False, organization_name="Yeni"))

	def test_create_organization_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_person_denied(
			self.post("create_organization", organization_name="Yeni", user=h.MEHMET)
		)

	def test_list_applications_guest_denied(self):
		self.assert_guest_denied(self.get("list_applications", organization="ORG-A"))

	def test_list_applications_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(self.get("list_applications", organization="ORG-B"))

	def test_get_application_guest_denied(self):
		self.assert_guest_denied(self.get("get_application", client_id=APP))

	def test_get_application_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(self.get("get_application", client_id=FOREIGN))

	def test_register_application_guest_denied(self):
		self.assert_guest_denied(
			self.post(
				"register_application",
				csrf=False,
				organization="ORG-A",
				application_name="X",
				environment="test",
			)
		)

	def test_register_application_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(
			self.post("register_application", organization="ORG-B", application_name="X", environment="test")
		)

	def test_add_return_address_guest_denied(self):
		self.assert_guest_denied(
			self.post(
				"add_return_address", csrf=False, client_id=APP, redirect_uri="https://app.example.test/x"
			)
		)

	def test_add_return_address_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(
			self.post("add_return_address", client_id=FOREIGN, redirect_uri="https://evil.example.test/x")
		)

	def test_list_invitations_guest_denied(self):
		self.assert_guest_denied(self.get("list_invitations", client_id=APP))

	def test_list_invitations_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(self.get("list_invitations", client_id=FOREIGN))

	def test_invite_member_guest_denied(self):
		self.assert_guest_denied(
			self.post("invite_member", csrf=False, client_id=APP, email="dev@example.test")
		)

	def test_invite_member_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(
			self.post("invite_member", client_id=FOREIGN, email="evil@example.test")
		)

	def test_get_usage_guest_denied(self):
		self.assert_guest_denied(self.get("get_usage", organization="ORG-A"))

	def test_get_usage_foreign_data_denied(self):
		self.sign_in()
		self.assert_foreign_record_denied(self.get("get_usage", organization="ORG-B"))
