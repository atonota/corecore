# SPDX-License-Identifier: AGPL-3.0
"""CC-30: a closed organization stops new sign-ins and its open sessions.

The test runs the product path without a bench. Organization A and organization B each have open
sessions. identity-sync sends the closure event for A only. The event enters through the real
``press_tr.api.identity.close_organization`` endpoint. After it, the test sends a request with an
old session (the ``guard_request`` auth hook) and starts a new sign-in
(``require_open_organization``, called by the sign-in callback).

``frappe`` and the other press_tr modules of the endpoint are small stubs. A fake Press site keeps
Teams, team members, Frappe sessions and records in memory. All data is invented.
"""

import ast
import importlib.util
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
ISSUER = "https://identity.example.test/realms/platform"
CLOSURE_DOCTYPE = "PTR Organization Closure"


class PermissionDenied(Exception):
	pass


class Conflict(Exception):
	pass


class Deadlock(Exception):
	pass


class FakePress:
	"""Teams, members, sessions and closure records of one Press site."""

	def __init__(self):
		# team -> owner, organization id, enabled, members
		self.teams = {
			"team-a": {"user": "owner-a@example.test", "org": "org-a", "enabled": 1},
			"team-b": {"user": "owner-b@example.test", "org": "org-b", "enabled": 1},
		}
		self.members = {
			"team-a": ["owner-a@example.test", "member-a@example.test", "shared@example.test"],
			"team-b": ["owner-b@example.test", "shared@example.test"],
		}
		# Frappe session id -> user
		self.sessions = {}
		self.links = {user: f"link-{user}" for team in self.members.values() for user in team}
		# Keycloak session mapping name -> identity link
		self.mappings = {}
		self.records = {}
		self.revoked = []
		self.clock_time = datetime(2026, 12, 25, 10, 0)

	def sign_in(self, user, sid):
		self.sessions[sid] = user
		self.mappings[f"map-{sid}"] = self.links[user]

	# frappe.db

	def get_value(self, doctype, filters, field=None, *args, for_update=False, as_dict=False, **kwargs):
		if doctype == "Team":
			if isinstance(filters, dict):
				org = filters["custom_ptr_keycloak_org_id"]
				return next((name for name, team in self.teams.items() if team["org"] == org), None)
			team = self.teams.get(filters)
			if team is None:
				return None
			return filters if field == "name" else team[field]
		if doctype == "PTR Identity Link":
			return self.links.get(filters["user"])
		if doctype == CLOSURE_DOCTYPE:
			row = next((r for r in self.records.values() if r["team"] == filters["team"]), None)
			return SimpleNamespace(**row) if row else None
		raise AssertionError(doctype)

	def set_value(self, doctype, name, field, new_value=None):
		values = field if isinstance(field, dict) else {field: new_value}
		if doctype == "Team" and self.teams[name].get("busy"):
			# Another transaction holds the row. MariaDB gives up with a lock wait timeout.
			raise Deadlock(name)
		if doctype == "Team":
			self.teams[name].update(values)
		elif doctype == CLOSURE_DOCTYPE:
			self.records[name].update(values)
		else:
			raise AssertionError(doctype)

	def delete(self, doctype, filters):
		"""frappe.db.delete inside the open transaction."""
		if doctype != "Sessions":
			raise AssertionError(doctype)
		operator, sids = filters["sid"]
		if operator != "in":
			raise AssertionError(operator)
		for sid in sids:
			del self.sessions[sid]
			self.revoked.append(sid)

	def commit(self):
		callbacks, self.after_commit = self.after_commit, []
		for callback in callbacks:
			callback()

	def mapping_pages(self, filters):
		names = sorted(name for name, link in self.mappings.items() if link == filters["identity_link"])
		if names:
			yield names

	def delete_doc(self, doctype, name, ignore_permissions=False):
		if doctype != "PTR Keycloak Session" or not ignore_permissions:
			raise AssertionError(doctype)
		del self.mappings[name]

	# frappe.get_all

	def get_all(self, doctype, filters=None, pluck=None, **kwargs):
		if doctype == "Site":
			return []
		if doctype == "Team Member":
			if filters.get("parenttype") != "Team":
				raise AssertionError(filters)
			if "parent" in filters:
				return list(self.members.get(filters["parent"], []))
			return [team for team, users in self.members.items() if filters["user"] in users]
		if doctype == "Team":
			if "user" in filters:
				return [name for name, team in self.teams.items() if team["user"] == filters["user"]]
			names = filters["name"][1]
			return [name for name in names if self.teams[name]["enabled"] == filters["enabled"]]
		if doctype == CLOSURE_DOCTYPE:
			teams = filters["team"][1]
			return [row["team"] for row in self.records.values() if row["team"] in teams]
		if doctype == "PTR Identity Link":
			return [self.links[filters["user"]]]
		raise AssertionError(doctype)

	def get_doc(self, doctype, name=None, for_update=False):
		if isinstance(doctype, dict):
			press = self

			class Record(SimpleNamespace):
				def insert(self, ignore_permissions=False):
					self.name = f"closure-{len(press.records) + 1}"
					press.records[self.name] = {"name": self.name, **vars(self)}
					return self

			return Record(**doctype)
		if doctype == "Team":
			return SimpleNamespace(name=name, custom_ptr_keycloak_org_id=self.teams[name]["org"])
		raise AssertionError(doctype)


class Column:
	def __init__(self, name):
		self.name = name

	def __eq__(self, other):
		return (self.name, other)

	__hash__ = None


class FakeQueryBuilder:
	"""The few frappe.qb calls that read the Sessions table."""

	def __init__(self, press):
		self.press = press

	def DocType(self, name):
		if name != "Sessions":
			raise AssertionError(name)
		return SimpleNamespace(sid=Column("sid"), user=Column("user"))

	def from_(self, table):
		press = self.press

		class Query:
			user = None
			size = None

			def select(self, *columns):
				return self

			def where(self, condition):
				self.user = condition[1]
				return self

			def orderby(self, *columns):
				return self

			def limit(self, size):
				self.size = size
				return self

			def run(self, pluck=False):
				sids = sorted(sid for sid, owner in press.sessions.items() if owner == self.user)
				return sids[: self.size]

		return Query()


def load(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


class OrganizationClosureTest(unittest.TestCase):
	def setUp(self):
		self.press = FakePress()
		self.press.sign_in("owner-a@example.test", "sid-owner-a")
		self.press.sign_in("member-a@example.test", "sid-member-a")
		self.press.sign_in("shared@example.test", "sid-shared")
		self.press.sign_in("owner-b@example.test", "sid-owner-b")
		self.headers = {}

		framework = ModuleType("frappe")
		framework._ = lambda text, context=None: text
		framework.PermissionError = PermissionDenied
		framework.ValidationError = type("ValidationError", (Exception,), {})
		framework.QueryDeadlockError = Deadlock
		framework.QueryTimeoutError = type("QueryTimeoutError", (Exception,), {})

		def throw(message, exception=framework.ValidationError, title=None):
			raise exception(message)

		framework.throw = throw
		framework.whitelist = lambda **kwargs: lambda function: function
		framework.session = SimpleNamespace(user="identity-sync@example.test", sid=None)
		framework.local = SimpleNamespace(flags=SimpleNamespace(press_identity_sync=True))
		framework.request = SimpleNamespace(path="/api/method/press.api.site.all")
		framework.get_request_header = lambda name, default=None: self.headers.get(name, default)
		self.press.after_commit = []
		self.cache_cleared = []
		framework.db = SimpleNamespace(
			get_value=self.press.get_value,
			get_single_value=lambda dt, field: 30,
			set_value=self.press.set_value,
			delete=self.press.delete,
			after_commit=SimpleNamespace(add=lambda callback: self.press.after_commit.append(callback)),
			transaction_writes=0,
			rollback=lambda: None,
		)
		framework.delete_doc = self.press.delete_doc
		framework.qb = FakeQueryBuilder(self.press)
		framework.get_all = self.press.get_all
		framework.get_doc = self.press.get_doc
		self.framework = framework

		def stub(name, **members):
			module = ModuleType(name)
			vars(module).update(members)
			return module

		def claim(claims, name):
			claimed = claims.get(name)
			if not isinstance(claimed, str) or not claimed.strip() or len(claimed) > 255:
				raise PermissionDenied(name)
			return claimed

		def require_service(issuer):
			if not framework.local.flags.press_identity_sync or issuer != ISSUER:
				raise PermissionDenied("service")

		modules = patch.dict(
			sys.modules,
			{
				"frappe": framework,
				"frappe.utils": stub(
					"frappe.utils",
					now_datetime=lambda: self.press.clock_time,
					get_system_timezone=lambda: "Europe/Istanbul",
				),
				"frappe.query_builder": stub("frappe.query_builder"),
				"frappe.query_builder.functions": stub("frappe.query_builder.functions", Cast=None),
				"redis": stub("redis"),
				"redis.exceptions": stub("redis.exceptions", LockNotOwnedError=Exception),
				"werkzeug": stub("werkzeug"),
				"werkzeug.exceptions": stub("werkzeug.exceptions", Conflict=Conflict),
				"press_tr": stub("press_tr", __path__=[]),
				"press_tr.press_identity": stub("press_tr.press_identity", __path__=[]),
				"press_tr.press_identity.sessions": stub(
					"press_tr.press_identity.sessions",
					SESSION_MAPPING_DOCTYPE="PTR Keycloak Session",
					session_mapping_pages=self.press.mapping_pages,
				),
				"press_tr.press_identity.accounts": stub(
					"press_tr.press_identity.accounts", disable_user=None
				),
				"press_tr.press_identity.anonymization": stub(
					"press_tr.press_identity.anonymization",
					RECORD_PAGE_SIZE=100,
					clear_session_cache=lambda user, sids: self.cache_cleared.append((user, sids)),
					anonymize_linked_user=None,
					iter_named_rows=None,
				),
				"press_tr.press_identity.identity": stub(
					"press_tr.press_identity.identity",
					IDENTITY_LINK="PTR Identity Link",
					as_press_user=None,
					bind_identity=None,
					create_team=None,
					find_identity=None,
				),
				"press_tr.press_identity.oidc": stub(
					"press_tr.press_identity.oidc", claim=claim, reject=None, issuer=lambda: ISSUER
				),
				"press_tr.press_identity.service": stub(
					"press_tr.press_identity.service", require_service=require_service
				),
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		load("press_tr.press_identity.closure_periods", APP / "press_identity" / "closure_periods.py")
		load("press_tr.press_identity.closure_download", APP / "press_identity" / "closure_download.py")
		self.closure = load(
			"press_tr.press_identity.organization_closure", APP / "press_identity" / "organization_closure.py"
		)
		self.identity_api = load("press_tr.api.identity", APP / "api" / "identity.py")

	def close_event(self, organization_id):
		"""identity-sync sends the closure event to the Press endpoint."""
		self.framework.session.user = "identity-sync@example.test"
		self.framework.local.flags.press_identity_sync = True
		try:
			answer = self.identity_api.close_organization(issuer=ISSUER, organization_id=organization_id)
			# The request ends with a commit. Frappe then runs the after-commit callbacks.
			self.press.commit()
			return answer
		finally:
			self.framework.local.flags.press_identity_sync = False

	def request_as(self, user, sid, team=None):
		"""A record request of a browser. Frappe has resolved the session cookie to its user."""
		if sid not in self.press.sessions:
			# Frappe finds no session for the cookie. The request runs as Guest and Press refuses it.
			raise PermissionDenied("session expired")
		self.framework.session.user = user
		self.framework.session.sid = sid
		self.headers = {"X-Press-Team": team} if team else {}
		self.closure.guard_request()

	def sign_in(self, user):
		"""The sign-in callback checks the organization before it opens a Press session."""
		self.closure.require_open_organization(user)
		self.press.sign_in(user, f"sid-new-{user}")

	def test_cc_30_a_closed_organization_refuses_old_sessions_and_new_sign_in(self):
		answer = self.close_event("org-a")

		self.assertEqual(answer["team"], "team-a")
		self.assertTrue(answer["closed"])
		self.assertEqual(self.press.teams["team-a"]["enabled"], 0)
		# The old sessions of the people of A do not work.
		for user, sid in (
			("owner-a@example.test", "sid-owner-a"),
			("member-a@example.test", "sid-member-a"),
		):
			with self.subTest(user=user), self.assertRaises(PermissionDenied):
				self.request_as(user, sid, team="team-a")
		self.assertEqual(sorted(self.press.revoked), ["sid-member-a", "sid-owner-a"])
		# A session that Frappe still knew would be refused by the auth hook too.
		self.press.sessions["sid-left-behind"] = "member-a@example.test"
		with self.assertRaises(PermissionDenied):
			self.request_as("member-a@example.test", "sid-left-behind")
		# A shared person cannot use the closed team through their other session.
		with self.assertRaises(PermissionDenied):
			self.request_as("shared@example.test", "sid-shared", team="team-a")
		# New sign-in of a member is refused and opens no session.
		with self.assertRaises(PermissionDenied):
			self.sign_in("member-a@example.test")
		self.assertNotIn("sid-new-member-a@example.test", self.press.sessions)
		# The Keycloak mappings of the revoked sessions are gone.
		self.assertFalse(
			[name for name, link in self.press.mappings.items() if link == "link-owner-a@example.test"]
		)
		# CC-P764: the owner signs in to download the backup. Every other request is refused.
		self.sign_in("owner-a@example.test")
		with self.assertRaises(PermissionDenied):
			self.request_as("owner-a@example.test", "sid-new-owner-a@example.test", team="team-a")
		del self.press.sessions["sid-new-owner-a@example.test"]
		# The closure result is recorded once. A repeated event keeps that record.
		self.assertEqual(len(self.press.records), 1)
		record = next(iter(self.press.records.values()))
		self.assertEqual(
			(
				record["team"],
				record["organization_id"],
				record["revoked_session_count"],
				record["kept_member_count"],
			),
			("team-a", "org-a", 2, 1),
		)
		self.assertEqual(record["closed_at"], datetime(2026, 12, 25, 10, 0))
		repeated = self.close_event("org-a")
		self.assertTrue(repeated["repeated"])
		self.assertEqual(len(self.press.records), 1)
		# The team, its members and its data stay. Retention decides about deletion.
		self.assertIn("team-a", self.press.teams)
		self.assertEqual(len(self.press.members["team-a"]), 3)

	def test_cc_30_b_other_organization_keeps_its_active_sessions(self):
		self.close_event("org-a")

		# The open organization's session still works and is refreshed by the next request.
		self.request_as("owner-b@example.test", "sid-owner-b", team="team-b")
		self.request_as("owner-b@example.test", "sid-owner-b")
		self.assertIn("sid-owner-b", self.press.sessions)
		# A person of both organizations keeps the session for B.
		self.request_as("shared@example.test", "sid-shared", team="team-b")
		self.assertIn("sid-shared", self.press.sessions)
		self.assertNotIn("sid-owner-b", self.press.revoked)
		self.assertNotIn("sid-shared", self.press.revoked)
		# New sign-in into B still works.
		self.sign_in("owner-b@example.test")
		self.sign_in("shared@example.test")
		self.assertEqual(self.press.teams["team-b"]["enabled"], 1)
		self.assertEqual([r["team"] for r in self.press.records.values()], ["team-a"])

	def test_closure_deletes_sessions_in_its_transaction_and_clears_the_cache_after_commit(self):
		self.framework.local.flags.press_identity_sync = True
		self.identity_api.close_organization(issuer=ISSUER, organization_id="org-a")
		# The rows are gone in the open transaction. The session cache waits for the commit.
		self.assertNotIn("sid-owner-a", self.press.sessions)
		self.assertEqual(self.cache_cleared, [])
		self.press.commit()
		self.assertIn(("owner-a@example.test", ("sid-owner-a",)), self.cache_cleared)
		self.assertIn(("member-a@example.test", ("sid-member-a",)), self.cache_cleared)
		self.assertFalse([user for user, _sids in self.cache_cleared if user == "owner-b@example.test"])

	def test_team_disabled_by_press_for_another_reason_is_not_a_closure(self):
		# Press's own account disable sets enabled = 0 without a closure record. The owner must
		# still sign in to reach Press's reactivation flow.
		self.press.teams["team-a"]["enabled"] = 0
		self.sign_in("owner-a@example.test")
		self.request_as("owner-a@example.test", "sid-owner-a", team="team-a")
		self.assertIn("sid-owner-a", self.press.sessions)

	def test_closure_after_a_reopen_updates_the_record(self):
		self.close_event("org-a")
		self.press.teams["team-a"]["enabled"] = 1
		self.sign_in("owner-a@example.test")
		self.press.clock_time = datetime(2026, 12, 26, 9, 0)
		answer = self.close_event("org-a")
		self.assertFalse(answer["repeated"])
		self.assertEqual(answer["revoked_sessions"], 1)
		self.assertEqual(len(self.press.records), 1)
		record = next(iter(self.press.records.values()))
		self.assertEqual(record["revoked_session_count"], 1)
		self.assertEqual(record["closed_at"], datetime(2026, 12, 26, 9, 0))
		with self.assertRaises(PermissionDenied):
			self.sign_in("member-a@example.test")
		with self.assertRaises(PermissionDenied):
			self.request_as("owner-a@example.test", "sid-new-owner-a@example.test")

	def test_busy_organization_returns_conflict(self):
		self.framework.local.flags.press_identity_sync = True
		self.press.teams["team-a"]["busy"] = True
		with self.assertRaises(Conflict):
			self.identity_api.close_organization(issuer=ISSUER, organization_id="org-a")

	def test_closure_event_needs_the_identity_sync_service(self):
		self.framework.local.flags.press_identity_sync = False
		with self.assertRaises(PermissionDenied):
			self.identity_api.close_organization(issuer=ISSUER, organization_id="org-a")
		self.assertEqual(self.press.teams["team-a"]["enabled"], 1)
		self.assertEqual(len(self.press.sessions), 4)

	def test_unknown_organization_changes_nothing(self):
		self.assertEqual(self.close_event("org-missing"), {"team": None, "closed": False})
		self.assertEqual(len(self.press.sessions), 4)
		self.assertEqual(self.press.records, {})

	def test_product_entry_points_are_bound(self):
		hooks = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		auth_hooks = next(
			ast.literal_eval(node.value)
			for node in hooks.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "auth_hooks"
		)
		self.assertIn("press_tr.press_identity.organization_closure.guard_request", auth_hooks)
		callback = next(
			node
			for node in ast.parse((APP / "api" / "auth.py").read_text(encoding="utf-8")).body
			if isinstance(node, ast.FunctionDef) and node.name == "keycloak_callback"
		)
		lines = {
			getattr(node.func, "id", getattr(node.func, "attr", None)): node.lineno
			for node in ast.walk(callback)
			if isinstance(node, ast.Call)
		}
		# The check runs before Frappe opens the session.
		self.assertLess(lines["require_open_organization"], lines["login_as"])
		service = (APP / "press_identity" / "service.py").read_text(encoding="utf-8")
		self.assertIn('"press_tr.api.identity.close_organization": {"issuer", "organization_id"}', service)


if __name__ == "__main__":
	unittest.main()
