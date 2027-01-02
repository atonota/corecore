# SPDX-License-Identifier: AGPL-3.0
"""Identity service authentication, inventory and team synchronization HTTP tests."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from uuid import uuid4

import frappe
import jwt

ISSUER = "http://keycloak.example.test/realms/platform"
ACCOUNT_ROUTE = "/api/method/press.api.account.get"
IDENTITY_INVENTORY_ROUTE = "/api/method/press_tr.api.identity.list_identities"


class IdentityServiceTests:
	def test_service_rejects_wrong_credentials(self):
		for method in ("ensure_team", "remove_team_member"):
			for token, headers in (
				(None, {}),
				(self.token(audience="site-tenant1"), {}),
				(self.token(authorized_party="press-service"), {}),
			):
				with self.subTest(method=method, headers=headers):
					status, _payload = self.call(
						method,
						{"issuer": ISSUER, "subject": "example", "organization_id": "example"},
						token,
						headers,
					)
					self.assertEqual(status, 403)
			for extra in ({"cmd": "ping"}, {"team": "legacy"}):
				with self.subTest(method=method, extra=extra):
					body = {"issuer": ISSUER, "subject": "example", "organization_id": "example", **extra}
					status, _payload = self.call(method, body, self.token())
					self.assertEqual(status, 403)

	def identity_inventory(self, query, token=None, extra_headers=None):
		headers = dict(extra_headers or {})
		if token:
			headers["Authorization"] = f"Bearer {token}"
		path = IDENTITY_INVENTORY_ROUTE + (f"?{urlencode(query)}" if query else "")
		status, response_headers, response = self.exchange("GET", path, headers)
		if status == 200:
			self.assertIn("no-store", response_headers["Cache-Control"])
		return status, json.loads(response) if response.startswith(b"{") else response.decode()

	def collect_identity_pages(self, token, *, start=0):
		rows = []
		while True:
			status, response = self.identity_inventory({"start": start}, token)
			self.assertEqual(status, 200)
			page = response["message"]
			rows.extend(page["identities"])
			if not page["has_next_page"]:
				return rows
			self.assertTrue(page["identities"])
			start += len(page["identities"])

	def test_list_identities_returns_only_current_issuer_and_public_row_fields(self):
		prefix = f"zz-inventory-{uuid4().hex}"
		open_subject, closed_subject = f"{prefix}-1", f"{prefix}-3"
		tombstone_subject = f"{prefix}-2"
		other_issuer_subject = f"{prefix}-2b"
		for subject in (open_subject, closed_subject, tombstone_subject, other_issuer_subject):
			self.sign_in(subject, f"{subject}@example.test", uuid4().hex)

		frappe.init("press.localhost")
		frappe.connect()
		try:
			frappe.db.set_value("User", f"{closed_subject}@example.test", "enabled", 0)
			frappe.db.set_value(
				"PTR Identity Link",
				{"issuer": ISSUER, "subject": tombstone_subject},
				"issuer",
				"urn:press-tr:deleted-identity",
			)
			frappe.db.set_value(
				"PTR Identity Link",
				{"issuer": ISSUER, "subject": other_issuer_subject},
				"issuer",
				ISSUER.upper(),
			)
			frappe.db.commit()
		finally:
			frappe.destroy()

		token = self.token()
		rows = self.collect_identity_pages(token)
		subjects = [row["subject"] for row in rows]
		self.assertEqual(subjects, sorted(subjects))
		self.assertNotIn(tombstone_subject, subjects)
		self.assertNotIn(other_issuer_subject, subjects)
		self.assertTrue(
			all(set(row) == {"issuer", "subject", "enabled", "email", "organization_ids"} for row in rows)
		)
		start = subjects.index(open_subject)
		status, first = self.identity_inventory({"start": start, "page_length": 1}, token)
		self.assertEqual(status, 200)
		self.assertEqual(
			first,
			{
				"message": {
					"identities": [
						{
							"issuer": ISSUER,
							"subject": open_subject,
							"enabled": True,
							"email": f"{open_subject}@example.test",
							"organization_ids": [],
						}
					],
					"has_next_page": True,
				},
			},
		)
		next_rows = self.collect_identity_pages(token, start=start + 1)
		self.assertEqual(
			next(row for row in next_rows if row["subject"] == closed_subject),
			{
				"issuer": ISSUER,
				"subject": closed_subject,
				"enabled": False,
				"email": f"{closed_subject}@example.test",
				"organization_ids": [],
			},
		)
		status, final = self.identity_inventory({"start": len(subjects)}, token)
		self.assertEqual(status, 200)
		self.assertEqual(final, {"message": {"identities": [], "has_next_page": False}})
		status, distant = self.identity_inventory({"start": (1 << 64) - 1}, token)
		self.assertEqual(status, 200)
		self.assertEqual(distant, final)

	def test_list_identities_default_page_is_bounded_at_500(self):
		prefix = f"inventory-cap-{uuid4().hex}"
		fixtures = [f"{prefix}-{index:03d}" for index in range(501)]
		frappe.init("press.localhost")
		frappe.connect()
		try:
			frappe.db.bulk_insert(
				"PTR Identity Link",
				fields=["name", "issuer", "subject", "user"],
				values=[(name, ISSUER, name, f"{name}@example.test") for name in fixtures],
			)
			frappe.db.commit()
			token = self.token()
			status, first = self.identity_inventory({}, token)
			self.assertEqual(status, 200)
			self.assertEqual(len(first["message"]["identities"]), 500)
			self.assertTrue(first["message"]["has_next_page"])
			rows = first["message"]["identities"] + self.collect_identity_pages(token, start=500)
			self.assertEqual(
				[row for row in rows if row["subject"].startswith(prefix)],
				[
					# The fixture links name no existing user, so no e-mail and no team is found.
					{
						"issuer": ISSUER,
						"subject": fixture,
						"enabled": False,
						"email": "",
						"organization_ids": [],
					}
					for fixture in fixtures
				],
			)
		finally:
			frappe.db.delete("PTR Identity Link", {"name": ["in", fixtures]})
			frappe.db.commit()
			frappe.destroy()

	def test_list_identities_rejects_untrusted_callers_and_parameters(self):
		subject = uuid4().hex
		session = self.sign_in(subject, f"{subject}@example.test", uuid4().hex)
		signed_input, signature = self.token().rsplit(".", 1)
		bad_signature = ("A" if signature[0] != "A" else "B") + signature[1:]
		for name, token, headers in (
			("missing", None, {}),
			("malformed", "not-a-token", {}),
			("bad_signature", f"{signed_input}.{bad_signature}", {}),
			("wrong_audience", self.token(audience="site-tenant1"), {}),
			("wrong_client", self.token(authorized_party="press-service"), {}),
			("wrong_issuer", self.token(iss="https://other.example.test"), {}),
			("expired", self.token(exp=int(time.time()) - 120), {}),
			("human_session", self.token(), session),
		):
			with self.subTest(caller=name):
				status, payload = self.identity_inventory({}, token, headers)
				self.assertEqual(status, 403)
				self.assertNotIn("message", payload if isinstance(payload, dict) else {})
		self.assertEqual(self.identity_inventory({"issuer": ISSUER}, self.token())[0], 403)
		self.assertEqual(self.identity_inventory({"cursor": "legacy"}, self.token())[0], 403)
		self.assertEqual(self.identity_inventory({"limit": 2}, self.token())[0], 403)
		self.assertIn(self.call("list_identities", {}, self.token())[0], {401, 403, 405})
		headers = {"Authorization": f"Bearer {self.token()}", "Content-Type": "application/json"}
		status, _headers, _body = self.exchange(
			"GET", IDENTITY_INVENTORY_ROUTE, headers, json.dumps({"start": 1})
		)
		self.assertEqual(status, 403)
		for body in (
			{"start": True},
			{"start": -1},
			{"start": "2.0"},
			{"start": 1 << 64},
			{"page_length": True},
			{"page_length": 0},
			{"page_length": 501},
		):
			with self.subTest(body=body):
				self.assertEqual(self.identity_inventory(body, self.token())[0], 400)

	def test_first_binding_requires_verified_email_and_rejects_conflicts(self):
		subject = uuid4().hex
		body = {
			"issuer": ISSUER,
			"subject": subject,
			"email": f"{subject}@example.test",
			"organization_id": uuid4().hex,
			"email_verified": False,
		}
		token = self.token()
		self.assertEqual(self.call("ensure_team", body, token)[0], 403)
		verified = {**body, "email_verified": True}
		self.assertEqual(self.call("ensure_team", verified, token)[0], 200)
		self.assertEqual(self.call("ensure_team", {**verified, "subject": uuid4().hex}, token)[0], 403)

	def test_system_user_email_is_not_bound(self):
		subject = uuid4().hex
		body = {
			"issuer": ISSUER,
			"subject": subject,
			"email": "desk-user@example.test",
			"organization_id": uuid4().hex,
			"email_verified": True,
		}
		self.assertEqual(self.call("ensure_team", body, self.token())[0], 403)

	def test_rejects_expired_and_unsigned_service_tokens(self):
		body = {"issuer": ISSUER, "subject": "example", "organization_id": "example"}
		expired = self.token(exp=int(time.time()) - 120)
		unsigned = jwt.encode({"iss": ISSUER, "aud": "press", "azp": "identity-sync"}, None, algorithm="none")
		for token in (expired, unsigned):
			self.assertEqual(self.call("remove_team_member", body, token)[0], 403)

	def test_verified_service_request_with_guest_cookie(self):
		subject = uuid4().hex
		payload = {
			"issuer": ISSUER,
			"subject": subject,
			"email": f"{subject}@example.test",
			"organization_id": uuid4().hex,
			"email_verified": True,
		}
		status, _payload = self.call("ensure_team", payload, self.token(), {"Cookie": "sid=Guest"})
		self.assertEqual(status, 200)

	def test_team_and_membership_requests_are_repeatable(self):
		token = self.token()
		owner = uuid4().hex
		members = [uuid4().hex for _iteration in range(2)]
		organization_id = uuid4().hex

		def ensure(subject, **options):
			status, reply = self.call(
				"ensure_team",
				{
					"issuer": ISSUER,
					"subject": subject,
					"email": f"{subject}@example.test",
					"organization_id": organization_id,
					"email_verified": True,
					**options,
				},
				token,
			)
			self.assertEqual(status, 200)
			return reply["message"]

		with ThreadPoolExecutor(max_workers=2) as pool:
			first = pool.submit(ensure, owner, organization_name="Example Organization")
			same = pool.submit(ensure, owner, organization_name="Example Organization")
			team_results = [first.result(), same.result()]
		team = team_results[0]["team"]
		self.assertEqual(team_results[1]["team"], team)
		self.assertEqual(sum(outcome["created"] for outcome in team_results), 1)
		self.assertEqual(ensure(owner), {"team": team, "created": False})
		unmapped = {"issuer": ISSUER, "subject": owner, "organization_id": uuid4().hex}
		status, reply = self.call("remove_team_member", unmapped, token)
		self.assertEqual(status, 200)
		self.assertEqual(reply["message"], {"team": None, "member": False})
		with ThreadPoolExecutor(max_workers=len(members)) as pool:
			futures = [pool.submit(ensure, member) for member in members]
			memberships = [future.result() for future in futures]
		owner_cookie = self.sign_in(owner, f"{owner}@example.test", uuid4().hex)
		status, _headers, payload = self.exchange("GET", ACCOUNT_ROUTE, owner_cookie)
		self.assertEqual(status, 200)
		team_data = json.loads(payload)["message"]["team"]
		self.assertEqual(team_data["team_title"], "Example Organization")
		self.assertFalse(team_data["free_account"])
		stored_members = {user["email"] for user in json.loads(payload)["message"]["team_members"]}
		self.assertEqual(stored_members, {f"{subject}@example.test" for subject in [owner, *members]})
		first_member = self.sign_in(members[0], f"{members[0]}@example.test", uuid4().hex)
		status, _headers, payload = self.exchange("GET", ACCOUNT_ROUTE, first_member)
		self.assertEqual(status, 200)
		self.assertEqual([row["name"] for row in json.loads(payload)["message"]["teams"]], [team])
		for member, membership in zip(members, memberships, strict=True):
			self.assertEqual(ensure(member), membership)
			body = {"issuer": ISSUER, "subject": member, "organization_id": organization_id}
			for _iteration in range(2):
				status, reply = self.call("remove_team_member", body, token)
				self.assertEqual(status, 200)
				self.assertEqual(reply["message"], {"team": team, "member": False})
		member = members[1]
		member_cookie = self.sign_in(member, f"{member}@example.test", uuid4().hex)
		status, _headers, payload = self.exchange("GET", ACCOUNT_ROUTE, member_cookie)
		self.assertEqual(status, 200)
		self.assertNotIn(team, {row["name"] for row in json.loads(payload)["message"]["teams"]})

	def test_remove_team_member_requires_exactly_one_selector(self):
		body = {"issuer": ISSUER, "subject": uuid4().hex}
		token = self.token()
		for selectors in (
			{},
			{"organization_id": ""},
			{"organization_id": "   "},
			{"organization_id": 123},
			{"all_organizations": False},
			{"all_organizations": "true"},
			{"all_organizations": None},
			{"organization_id": "organization", "all_organizations": True},
			{"organization_id": "organization", "all_organizations": False},
			{"organization_id": None, "all_organizations": True},
		):
			with self.subTest(selectors=selectors):
				status, _payload = self.call("remove_team_member", body | selectors, token)
				self.assertEqual(status, 400)

	def test_remove_all_organizations_keeps_the_personal_team(self):
		member = uuid4().hex
		email = f"{member}@example.test"
		self.sign_in(member, email, uuid4().hex)
		token = self.token()
		organization_teams = []

		for _iteration in range(2):
			organization = uuid4().hex
			owner = uuid4().hex
			for subject in (owner, member):
				body = {
					"issuer": ISSUER,
					"subject": subject,
					"email": f"{subject}@example.test",
					"email_verified": True,
					"organization_id": organization,
				}
				status, reply = self.call("ensure_team", body, token)
				self.assertEqual(status, 200)
			organization_teams.append(reply["message"]["team"])

		body = {"issuer": ISSUER, "subject": member, "all_organizations": True}
		for _iteration in range(2):
			status, reply = self.call("remove_team_member", body, token)
			self.assertEqual(status, 200)
			self.assertEqual(reply["message"], {"team": None, "member": False})

		frappe.init("press.localhost")
		frappe.connect()
		try:
			self.assertFalse(frappe.db.get_value("User", email, "enabled"))
			teams = frappe.get_all(
				"Team Member", filters={"user": email, "parenttype": "Team"}, pluck="parent"
			)
			self.assertEqual(len(teams), 1)
			self.assertNotIn(teams[0], organization_teams)
			self.assertFalse(frappe.db.get_value("Team", teams[0], "custom_ptr_keycloak_org_id"))
		finally:
			frappe.destroy()

	def test_disabling_linked_user_revokes_api_key(self):
		from frappe.utils.password import set_encrypted_password

		subject = uuid4().hex
		email = f"{subject}@example.test"
		self.sign_in(subject, email, uuid4().hex)
		key, secret = uuid4().hex, uuid4().hex
		frappe.init("press.localhost")
		frappe.connect()
		try:
			frappe.db.set_value("User", email, "api_key", key)
			set_encrypted_password("User", email, secret, "api_secret")
			frappe.db.commit()
		finally:
			frappe.destroy()

		headers = {"Authorization": f"token {key}:{secret}"}
		self.assertEqual(self.exchange("GET", ACCOUNT_ROUTE, headers)[0], 200)
		body = {"issuer": ISSUER, "subject": subject}
		for _iteration in range(2):
			status, reply = self.call("remove_team_member", body | {"all_organizations": True}, self.token())
			self.assertEqual(status, 200)
			self.assertEqual(reply["message"], {"team": None, "member": False})
		self.assertIn(self.exchange("GET", ACCOUNT_ROUTE, headers)[0], {401, 403})
		frappe.init("press.localhost")
		frappe.connect()
		try:
			self.assertFalse(frappe.db.get_value("User", email, "api_key"))
			self.assertFalse(
				frappe.db.exists("__Auth", {"doctype": "User", "name": email, "fieldname": "api_secret"})
			)
		finally:
			frappe.destroy()

	def test_bulk_remove_disables_owner_and_preserves_team_ownership(self):
		owner, other_owner = uuid4().hex, uuid4().hex
		first_org, second_org = uuid4().hex, uuid4().hex
		token = self.token()
		teams = []
		for subject, organization in (
			(owner, first_org),
			(other_owner, second_org),
			(owner, second_org),
			(other_owner, first_org),
		):
			status, reply = self.call(
				"ensure_team",
				{
					"issuer": ISSUER,
					"subject": subject,
					"email": f"{subject}@example.test",
					"email_verified": True,
					"organization_id": organization,
				},
				token,
			)
			self.assertEqual(status, 200)
			teams.append(reply["message"]["team"])

		body = {"issuer": ISSUER, "subject": owner, "all_organizations": True}
		self.assertEqual(self.call("remove_team_member", body, token)[0], 200)
		self.assertEqual(self.call("remove_team_member", body | {"subject": other_owner}, token)[0], 200)
		email = f"{owner}@example.test"
		frappe.init("press.localhost")
		frappe.connect()
		try:
			self.assertFalse(frappe.db.get_value("User", email, "enabled"))
			self.assertFalse(frappe.db.get_value("User", f"{other_owner}@example.test", "enabled"))
			self.assertEqual(frappe.db.get_value("Team", teams[0], "user"), email)
			self.assertFalse(
				frappe.db.exists(
					"Team Member",
					{
						"parent": ["in", teams],
						"parenttype": "Team",
						"user": email,
					},
				)
			)
		finally:
			frappe.destroy()

	def test_ensure_team_adds_member_when_recorded_owner_is_disabled(self):
		owner, member, organization = uuid4().hex, uuid4().hex, uuid4().hex
		token = self.token()

		def ensure(subject):
			return self.call(
				"ensure_team",
				{
					"issuer": ISSUER,
					"subject": subject,
					"email": f"{subject}@example.test",
					"email_verified": True,
					"organization_id": organization,
				},
				token,
			)

		status, reply = ensure(owner)
		self.assertEqual(status, 200)
		team = reply["message"]["team"]
		body = {"issuer": ISSUER, "subject": owner, "all_organizations": True}
		self.assertEqual(self.call("remove_team_member", body, token)[0], 200)
		for _iteration in range(2):
			status, reply = ensure(member)
			self.assertEqual(status, 200)
			self.assertEqual(reply["message"], {"team": team, "created": False, "owner_disabled": True})
		session = self.sign_in(member, f"{member}@example.test", uuid4().hex)
		status, _headers, payload = self.exchange("GET", ACCOUNT_ROUTE, session)
		self.assertEqual(status, 200)
		self.assertIn(team, {row["name"] for row in json.loads(payload)["message"]["teams"]})
