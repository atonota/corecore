"""Exercise the identity endpoints over Frappe RPC.

The reconciliation and identity-sync endpoints follow contract section 7. The user management
endpoints of the panel (G-98) have their behavior tests in `identity/tests/test_user_admin.py`.
"""

from unittest.mock import patch

import frappe
from frappe.tests.test_api import FrappeAPITestCase
from frappe.utils import get_test_client

from platform_core.identity.tests import helpers as h
from platform_core.identity.tests import test_user_admin as ua

ENDPOINT = "/api/method/platform_core.api.identity.list_identities"
DISABLED_USER = "reconciliation.disabled@example.test"
# CC-69: the normalized address that the company address endpoint tests reserve.
COMPANY_ADDRESS = "cc69-ret-adresi"


class TestListIdentities(FrappeAPITestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		settings = h.SiteSettings()
		settings.__enter__()
		cls.addClassCleanup(settings.__exit__, None, None, None)
		h.clear_links(DISABLED_USER)
		cls.addClassCleanup(h.clear_links, DISABLED_USER)
		h.ensure_user(h.AYSE)
		h.ensure_user(DISABLED_USER)
		frappe.db.set_value("User", DISABLED_USER, "enabled", 0)
		h.make_link("reconciliation-z", h.AYSE)
		h.make_link("reconciliation-a", DISABLED_USER)
		cls.key = h.key()
		patcher = h.jwks_patch(cls.key)
		patcher.start()
		cls.addClassCleanup(patcher.stop)

	def call(self, *, params=None, claims=None, client=None, with_token=True):
		token = self.key.sign(h.access_payload(**(claims or {}))) if with_token else None
		headers = {"Authorization": f"Bearer {token}"} if token else {}
		return h.request((client or h.new_client()).get, ENDPOINT, query_string=params, headers=headers)

	def page(self, **params):
		response = self.call(params=params)
		self.assertEqual(response.status_code, 200, response.data[:400])
		return response.json["message"]

	def test_orders_and_paginates_with_only_the_contract_fields(self):
		first = {"issuer": h.ISSUER, "subject": "reconciliation-a", "enabled": False}
		second = {"issuer": h.ISSUER, "subject": "reconciliation-z", "enabled": True}
		self.assertEqual(self.page(), {"identities": [first, second], "has_next_page": False})
		self.assertEqual(self.page(page_length=1), {"identities": [first], "has_next_page": True})
		self.assertEqual(self.page(start=1, page_length=1), {"identities": [second], "has_next_page": False})
		self.assertEqual(self.page(start=2), {"identities": [], "has_next_page": False})

	def test_refuses_invalid_query_parameters(self):
		for params in (
			{"start": -1},
			{"start": "1.5"},
			{"page_length": 0},
			{"page_length": 501},
			{"user": h.AYSE},
		):
			with self.subTest(params=params):
				response = self.call(params=params)
				self.assertEqual(response.status_code, 400, response.data[:300])
				self.assertEqual(response.json["exc_type"], "InvalidInput")

	def test_list_identities_requires_frappe_read_permission(self):
		check = frappe.has_permission

		def deny_identity_links(doctype, *args, **kwargs):
			return False if doctype == "PLT Identity Link" else check(doctype, *args, **kwargs)

		with patch.object(frappe, "has_permission", side_effect=deny_identity_links):
			response = self.call()
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn("message", response.json)

	def test_list_identities_guest_denied(self):
		response = self.call(with_token=False)
		self.assertEqual(response.status_code, 403, response.data[:300])
		self.assertNotIn("message", response.json)

	def test_list_identities_foreign_data_denied(self):
		admin = h.new_client()
		admin.set_cookie("sid", self.sid, domain=frappe.local.site)
		with h.SiteSettings({"identity_service_azp": ["identity-sync", "another-service"]}):
			for response, status in (
				(self.call(with_token=False, client=admin), 403),
				(self.call(claims={"azp": "mobile"}), 401),
				(self.call(claims={"azp": "another-service"}), 403),
				(self.call(claims={"aud": "other-tenant"}), 401),
				(self.call(client=admin), 401),
			):
				self.assertEqual(response.status_code, status, response.data[:300])
				self.assertNotIn("message", response.json)

	def _assert_mutation_denied(self, method, *, claims=None, body=None):
		headers = {}
		if claims:
			headers["Authorization"] = f"Bearer {self.key.sign(h.access_payload(**claims))}"
		response = h.request(
			h.new_client().post,
			f"/api/method/platform_core.api.identity.{method}",
			json=body or {"issuer": h.ISSUER, "subject": "reconciliation-z"},
			headers=headers,
		)
		self.assertEqual(response.status_code, 401 if claims else 403)
		self.assertNotIn("message", response.json)

	def test_provision_guest_denied(self):
		self._assert_mutation_denied("provision")

	def test_provision_foreign_data_denied(self):
		self._assert_mutation_denied("provision", claims={"aud": "other-tenant"})

	def test_set_enabled_guest_denied(self):
		self._assert_mutation_denied("set_enabled")

	def test_set_enabled_foreign_data_denied(self):
		self._assert_mutation_denied("set_enabled", claims={"aud": "other-tenant"})

	def test_change_email_guest_denied(self):
		self._assert_mutation_denied("change_email")

	def test_change_email_foreign_data_denied(self):
		self._assert_mutation_denied("change_email", claims={"aud": "other-tenant"})

	def test_set_company_status_guest_denied(self):
		self._assert_mutation_denied("set_company_status", body={"status": "active"})

	def test_set_company_status_foreign_data_denied(self):
		# CC-75: a token of another tenant cannot reopen or close this company.
		self._assert_mutation_denied(
			"set_company_status", claims={"aud": "other-tenant"}, body={"status": "active"}
		)

	def test_anonymize_user_guest_denied(self):
		self._assert_mutation_denied("anonymize_user")

	def test_anonymize_user_foreign_data_denied(self):
		self._assert_mutation_denied("anonymize_user", claims={"aud": "other-tenant"})


class TestUserAdminEndpoints(ua.TenantUsersCase):
	"""G-98: the three endpoints of the panel refuse a guest and data outside the tenant (AJA-890).

	The company address endpoint (CC-69) is here too. It needs the same signed-in people.
	"""

	def guest(self):
		return get_test_client(use_cookies=True)

	def read(self, client, user: str):
		return self.send(client, ua.API + "get_user_role_profiles", method="GET", query={"user": user})

	def test_set_user_role_profiles_guest_denied(self):
		response = self.assign(self.guest(), ua.MEMBER, [ua.PROFILE])

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)
		self.assertNotIn(ua.PLAIN_ROLE, frappe.get_roles(ua.MEMBER))

	def test_set_user_role_profiles_foreign_data_denied(self):
		"""A user of another tenant is not changed. A plain user changes nobody, not even itself."""
		for client, user in ((self.login(), ua.STRANGER), (self.login(ua.MEMBER), ua.MEMBER)):
			with self.subTest(user=user):
				response = self.assign(client, user, [ua.PROFILE])

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)
				self.assertNotIn(ua.PLAIN_ROLE, frappe.get_roles(user))

	def test_get_user_role_profiles_guest_denied(self):
		self.assertEqual(self.assign(self.login(), ua.MEMBER, [ua.PROFILE]).status_code, 200)

		response = self.read(self.guest(), ua.MEMBER)

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)

	def test_get_user_role_profiles_foreign_data_denied(self):
		"""A user of another tenant is not read. A plain user reads nobody, not even itself."""
		for client, user in ((self.login(), ua.STRANGER), (self.login(ua.MEMBER), ua.MEMBER)):
			with self.subTest(user=user):
				response = self.read(client, user)

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)

	def test_invite_user_guest_denied(self):
		fake = self.serve(ua.FakeIdentitySync())

		response = self.invite(self.guest(), dry_run=True)

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)
		self.assertEqual(fake.calls, [])

	def test_invite_user_foreign_data_denied(self):
		"""Nobody invites into another organization. A plain user invites nobody."""
		fake = self.serve(ua.FakeIdentitySync())

		other_organization = self.invite(self.login(), dry_run=True, organization_id="org-other")
		plain_user = self.invite(self.login(ua.MEMBER), dry_run=True)

		self.assertEqual(other_organization.status_code, 400)
		self.assertEqual(plain_user.status_code, 403)
		self.assertNotIn("message", plain_user.json)
		self.assertEqual(fake.calls, [])

	# --- CC-69: the company address endpoint. Only the System Manager reserves an address. ---

	def reserve(self, client, application: str, address: str = COMPANY_ADDRESS):
		return self.send(
			client, ua.API + "reserve_company_address", {"application": application, "address": address}
		)

	def forget_company_address(self):
		frappe.db.delete("PLT Company Address", {"name": COMPANY_ADDRESS})
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def test_reserve_company_address_guest_denied(self):
		self.addCleanup(self.forget_company_address)

		response = self.reserve(self.guest(), "cc69-misafir")

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)
		self.assertFalse(frappe.db.exists("PLT Company Address", COMPANY_ADDRESS))

	def test_reserve_company_address_foreign_data_denied(self):
		"""Only the System Manager reserves. A held address never moves to another application."""
		self.addCleanup(self.forget_company_address)
		for user in (ua.HOLDER, ua.MEMBER):
			with self.subTest(user=user):
				response = self.reserve(self.login(user), "cc69-yabanci")

				self.assertEqual(response.status_code, 403)
				self.assertNotIn("message", response.json)
				self.assertFalse(frappe.db.exists("PLT Company Address", COMPANY_ADDRESS))

		system_manager = self.login(ua.SYSTEM_MANAGER_USER)
		first = self.reserve(system_manager, "cc69-ilk", "CC69 Ret Adresi")
		replay = self.reserve(system_manager, "cc69-ilk")
		other = self.reserve(system_manager, "cc69-ikinci", "cc69_ret_adresi")

		self.assertEqual(first.status_code, 200, first.data[:300])
		self.assertEqual(
			first.json["message"], {"address": COMPANY_ADDRESS, "application": "cc69-ilk", "replayed": False}
		)
		self.assertEqual(replay.status_code, 200, replay.data[:300])
		self.assertTrue(replay.json["message"]["replayed"])
		self.assertEqual(other.status_code, 409, other.data[:300])
		self.assertEqual(other.json.get("exc_type"), "CompanyAddressTaken")
		self.assertNotIn("message", other.json)
		self.assertEqual(
			frappe.db.get_value("PLT Company Address", COMPANY_ADDRESS, "application"), "cc69-ilk"
		)

	def test_unauthorized_caller_with_an_unknown_field_gets_403(self):
		"""AJA-2941: the role check comes before the field check. An extra field does not turn 403 into 400."""
		fake = self.serve(ua.FakeIdentitySync())
		client = self.login(ua.MEMBER)
		requests = {
			"set_user_role_profiles": lambda: self.send(
				client,
				ua.API + "set_user_role_profiles",
				{"user": ua.MEMBER, "role_profiles": [ua.PROFILE], "extra": "x"},
			),
			"get_user_role_profiles": lambda: self.send(
				client,
				ua.API + "get_user_role_profiles",
				method="GET",
				query={"user": ua.MEMBER, "extra": "x"},
			),
			"invite_user": lambda: self.invite(client, dry_run=True, extra="x"),
		}
		for endpoint, request in requests.items():
			with self.subTest(endpoint=endpoint):
				response = request()

				self.assertEqual(response.status_code, 403, response.data[:500])
				self.assertNotIn("message", response.json)
		self.assertNotIn(ua.PLAIN_ROLE, frappe.get_roles(ua.MEMBER))
		self.assertEqual(fake.calls, [])


class TestCompanySwitchEndpoint(ua.TenantUsersCase):
	"""CC-72: the switch refuses a guest and the data of another company."""

	MEMBERSHIP = "PLT Organization Membership"

	def setUp(self):
		super().setUp()
		from platform_core.identity import enterprise_membership

		with enterprise_membership.identity_sync_write():
			self.membership = (
				frappe.get_doc(
					{
						"doctype": self.MEMBERSHIP,
						"organization": ua.ORGANIZATION,
						"user": ua.MEMBER,
						"status": "active",
					}
				)
				.insert()
				.name
			)
		frappe.db.commit()  # nosemgrep: frappe-test-commit
		self.addCleanup(self._remove_memberships)
		bootstrap = patch("platform_core.shell.api.get_bootstrap", return_value={"sidebar": []})
		self.bootstrap = bootstrap.start()
		self.addCleanup(bootstrap.stop)

	def _remove_memberships(self):
		frappe.set_user("Administrator")
		frappe.db.delete(self.MEMBERSHIP, {"user": ua.MEMBER})
		frappe.db.commit()  # nosemgrep: frappe-test-commit

	def switch(self, client, organization: str):
		return self.send(client, ua.API + "switch_company", {"organization": organization})

	def test_switch_company_guest_denied(self):
		response = self.switch(get_test_client(use_cookies=True), ua.ORGANIZATION)

		self.assertEqual(response.status_code, 403)
		self.assertNotIn("message", response.json)
		self.bootstrap.assert_not_called()

	def test_switch_company_foreign_data_denied(self):
		"""An active member never loads another company. A suspended member loads nothing."""
		client = self.login(ua.MEMBER)

		other_company = self.switch(client, "org-other-fake")

		self.assertEqual(other_company.status_code, 403)
		self.assertNotIn("message", other_company.json)

		frappe.db.set_value(self.MEMBERSHIP, self.membership, "status", "suspended")
		suspended = self.switch(client, ua.ORGANIZATION)

		self.assertIn(suspended.status_code, (401, 403))
		self.assertNotIn("message", suspended.json)
		self.bootstrap.assert_not_called()
