# SPDX-License-Identifier: AGPL-3.0
"""CC-P225: an operator erases a closed tenant's backups, keys and Keycloak clients.

The test calls the real HTTP method ``press_tr.api.tenant_erasure.erase_closed_tenant``. It runs the
product's Press and Keycloak adapters against an in-memory Press site and a fake Keycloak admin API.
``frappe``, Press's Remote File helper and ``requests`` are small stubs. All data is invented.
"""

import importlib.util
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
OPERATOR = "operator@example.test"
SIGNING_INPUT = "invented-encryption-key-for-tests"
ADMIN_CREDENTIAL = "invented-admin-credential"
ACCESS = "invented-access"
GRANT_URL = "https://keycloak.example.test/realms/platform/protocol/openid-connect/token"


class Refused(Exception):
	pass


class Invalid(Exception):
	pass


def matches(row, filters):
	for field, condition in (filters or {}).items():
		actual = row.get(field)
		if isinstance(condition, list):
			operator, operand = condition
			if operator == "in" and actual not in operand:
				return False
			if operator == ">" and not actual > operand:
				return False
		elif actual != condition:
			return False
	return True


class FakePress:
	"""Tables of one invented Press site."""

	def __init__(self, delete_on, legal_hold=0):
		self.tables = {
			"PTR Organization Closure": [
				{
					"name": "closure-a",
					"team": "team-a",
					"organization_id": "org-a",
					"delete_on": delete_on,
					"legal_hold": legal_hold,
				}
			],
			"Team": [{"name": "team-a", "enabled": 0}, {"name": "team-b", "enabled": 1}],
			"Site": [
				{"name": "a.example.test.archived", "team": "team-a", "status": "Archived", "server": "f1"},
				{"name": "b.example.test.archived", "team": "team-a", "status": "Archived", "server": "f1"},
				{"name": "other.example.test", "team": "team-b", "status": "Active", "server": "f1"},
			],
			"Site Backup": [],
			"Remote File": [],
			"Site Config": [],
			"Invoice": [{"name": "inv-a", "team": "team-a"}],
			"PTR Tenant Erasure": [],
		}
		for site in ("a.example.test.archived", "b.example.test.archived", "other.example.test"):
			slug = site.split(".")[0]
			self.add_backups(site, slug)
			self.add_config(site, slug)
		self.snapshots_dropped = []
		self.cleaned_servers = []
		self.deleted_objects = []
		self.checked_teams = []

	def add_backups(self, site, slug):
		files = {field: f"{slug}-{field}" for field in ("db", "private", "public", "config")}
		self.tables["Site Backup"] += [
			{
				"name": f"{slug}-offsite",
				"site": site,
				"offsite": 1,
				"files_availability": "Available",
				"remote_database_file": files["db"],
				"remote_private_file": files["private"],
				"remote_public_file": files["public"],
				"remote_config_file": files["config"],
			},
			{"name": f"{slug}-local", "site": site, "offsite": 0, "files_availability": "Available"},
		]
		self.tables["Remote File"] += [
			{"name": name, "site": site, "status": "Available"} for name in files.values()
		]

	def add_config(self, site, slug):
		rows = [
			("keycloak_client_id", f"site-{slug}", "String"),
			("keycloak_service_client_id", f"site-{slug}-service", "String"),
			("keycloak_service_client_secret", "invented-secret", "Password"),
			("backup_encryption_key", "invented-backup-key", "String"),
			("encryption_key", "invented-fernet-key", "String"),
			("mail_server", "mail.example.test", "String"),
		]
		self.tables["Site Config"] += [
			{
				"name": f"{site}-{key}",
				"parent": site,
				"parenttype": "Site",
				"key": key,
				"value": stored,
				"type": kind,
			}
			for key, stored, kind in rows
		]

	def rows(self, doctype, filters=None):
		return [row for row in self.tables[doctype] if matches(row, filters)]

	# frappe.get_all and frappe.db

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit=None, **kwargs):
		rows = sorted(self.rows(doctype, filters), key=lambda row: row["name"])[:limit]
		return [{field: row.get(field) for field in fields} for row in rows]

	def get_value(self, doctype, filters, fields=None, as_dict=False, for_update=False):
		found = self.rows(doctype, filters if isinstance(filters, dict) else {"name": filters})
		if not found:
			return None
		row = found[0]
		if isinstance(fields, str):
			return row.get(fields)
		return SimpleNamespace(**{field: row.get(field) for field in fields})

	def set_value(self, doctype, name, field, new_value):
		self.rows(doctype, {"name": name})[0][field] = new_value

	def delete(self, doctype, filters):
		if doctype != "Site Config":
			raise AssertionError(doctype)
		self.tables[doctype] = [row for row in self.tables[doctype] if not matches(row, filters)]

	def check_team(self, team, ptype):
		self.checked_teams.append((team, ptype))

	def delete_remote_backup_objects(self, names):
		available = {
			row["name"] for row in self.rows("Remote File", {"name": ["in", names], "status": "Available"})
		}
		for row in self.rows("Remote File", {"name": ["in", names]}):
			row["status"] = "Unavailable"
		self.deleted_objects += sorted(available)
		return names

	def get_doc(self, doctype, name=None):
		press = self
		if isinstance(doctype, dict):

			class Record(SimpleNamespace):
				def insert(self):
					self.name = f"erasure-{len(press.tables['PTR Tenant Erasure']) + 1}"
					press.tables["PTR Tenant Erasure"].append(dict(vars(self)))
					return self

			return Record(**doctype)
		if doctype == "Site":
			return SimpleNamespace(delete_physical_backups=lambda: self.snapshots_dropped.append(name))
		if doctype == "Team":
			return SimpleNamespace(check_permission=lambda ptype: self.check_team(name, ptype))
		if doctype == "Server":
			return SimpleNamespace(
				cleanup_unused_files=lambda force: self.cleaned_servers.append((name, force))
			)
		raise AssertionError(doctype)


class FakeKeycloak:
	"""The Keycloak token endpoint and the admin calls the erasure makes."""

	def __init__(self):
		self.clients = {
			f"id-{name}": name
			for name in (
				"site-a",
				"site-a-service",
				"site-b",
				"site-b-service",
				"site-other",
				"site-other-service",
			)
		}
		self.scopes = {f"scope-{name}": f"aud-{name}" for name in ("site-a", "site-b", "site-other")}
		self.requests = []

	@staticmethod
	def answer(status, body=None):
		return SimpleNamespace(status_code=status, json=lambda: body)

	def post(self, url, **options):
		self.requests.append(("POST", url))
		valid = url == GRANT_URL and options["data"]["client_secret"] == ADMIN_CREDENTIAL
		return self.answer(200, {"access_token": ACCESS}) if valid else self.answer(401)

	def request(self, method, url, params=None, headers=None, timeout=None, allow_redirects=None):
		self.requests.append((method, url))
		if headers != {"Authorization": f"Bearer {ACCESS}"}:
			return self.answer(401)
		path = url.removeprefix("https://keycloak.internal.test/admin/realms/platform")
		if method == "GET" and path == "/clients":
			name = params["clientId"]
			return self.answer(
				200, [{"id": cid, "clientId": n} for cid, n in self.clients.items() if n == name]
			)
		if method == "GET" and path == "/client-scopes":
			return self.answer(200, [{"id": sid, "name": n} for sid, n in self.scopes.items()])
		if method == "DELETE" and path.startswith("/clients/"):
			return self.answer(204 if self.clients.pop(path.removeprefix("/clients/"), None) else 404)
		if method == "DELETE" and path.startswith("/client-scopes/"):
			return self.answer(204 if self.scopes.pop(path.removeprefix("/client-scopes/"), None) else 404)
		raise AssertionError((method, path))


def load(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


class TenantErasureTest(unittest.TestCase):
	today = datetime(2026, 12, 26, 9, 0)

	def start(self, delete_on, legal_hold=0):
		self.press = FakePress(delete_on, legal_hold)
		self.keycloak = FakeKeycloak()
		framework = ModuleType("frappe")
		framework._ = lambda text, context=None: text
		framework.PermissionError = Refused
		framework.ValidationError = Invalid

		def throw(message, exception=Invalid, title=None):
			raise exception(message)

		def only_for(role):
			if role not in self.roles:
				raise Refused(role)

		framework.throw = throw
		framework.only_for = only_for
		framework.whitelist = lambda **kwargs: lambda function: function
		framework.session = SimpleNamespace(user=OPERATOR)
		framework.conf = {
			"keycloak_public_url": "https://keycloak.example.test",
			"keycloak_internal_url": "https://keycloak.internal.test",
			"keycloak_realm": "platform",
			"keycloak_admin_client_id": "press-tenant-admin",
			"keycloak_admin_client_secret": ADMIN_CREDENTIAL,
		}
		self.settings = {"custom_ptr_real_erasure_enabled": 1}
		framework.db = SimpleNamespace(
			get_value=self.press.get_value,
			get_single_value=lambda doctype, field: self.settings.get(field),
			set_value=self.press.set_value,
			delete=self.press.delete,
		)
		framework.get_all = self.press.get_all
		framework.get_doc = self.press.get_doc
		self.framework = framework
		self.roles = {"System Manager"}

		def stub(name, **members):
			module = ModuleType(name)
			vars(module).update(members)
			return module

		modules = patch.dict(
			sys.modules,
			{
				"frappe": framework,
				"frappe.utils": stub("frappe.utils", now_datetime=lambda: self.today),
				"frappe.utils.password": stub(
					"frappe.utils.password", get_encryption_key=lambda: SIGNING_INPUT
				),
				"requests": self.keycloak,
				"press": stub("press", __path__=[]),
				"press.press": stub("press.press", __path__=[]),
				"press.press.doctype": stub("press.press.doctype", __path__=[]),
				"press.press.doctype.remote_file": stub("press.press.doctype.remote_file", __path__=[]),
				"press.press.doctype.remote_file.remote_file": stub(
					"press.press.doctype.remote_file.remote_file",
					delete_remote_backup_objects=self.press.delete_remote_backup_objects,
				),
				"press_tr": stub("press_tr", __path__=[]),
				"press_tr.api": stub("press_tr.api", __path__=[]),
				"press_tr.press_identity": stub("press_tr.press_identity", __path__=[]),
				"press_tr.press_identity.oidc": stub(
					"press_tr.press_identity.oidc", server_endpoint=lambda endpoint: GRANT_URL
				),
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		load("press_tr.backup_keys", APP / "backup_keys.py")
		self.erasure = load(
			"press_tr.press_identity.tenant_erasure", APP / "press_identity" / "tenant_erasure.py"
		)
		self.api = load("press_tr.api.tenant_erasure", APP / "api" / "tenant_erasure.py")

	def erase(self):
		"""The operator posts the closure name to the HTTP method."""
		return self.api.erase_closed_tenant(closure="closure-a")

	def assert_nothing_erased(self, answer, reason):
		self.assertEqual(answer, {"closure": "closure-a", "erased": False, "reason": reason})
		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(self.press.snapshots_dropped, [])
		self.assertEqual(self.press.cleaned_servers, [])
		self.assertEqual(
			{row["files_availability"] for row in self.press.tables["Site Backup"]}, {"Available"}
		)
		self.assertEqual(len(self.press.tables["Site Config"]), 18)
		self.assertEqual(len(self.keycloak.clients), 6)
		self.assertEqual(len(self.keycloak.scopes), 3)
		self.assertNotIn("DELETE", {method for method, _url in self.keycloak.requests})
		self.assertEqual(self.press.tables["PTR Tenant Erasure"], [])

	def test_cc_p225_a_past_deletion_date_erases_backups_keys_and_client(self):
		self.start(delete_on=date(2026, 12, 25))

		answer = self.erase()

		self.assertEqual(
			answer, {"closure": "closure-a", "erased": True, "repeated": False, "confirmation": "erasure-1"}
		)
		# Offsite backups of the team's sites are deleted from the bucket and marked unavailable.
		self.assertEqual(
			self.press.deleted_objects,
			sorted(f"{slug}-{kind}" for slug in ("a", "b") for kind in ("config", "db", "private", "public")),
		)
		# Server-side backups: snapshots dropped, archived folders cleaned, local backups unavailable.
		self.assertEqual(self.press.snapshots_dropped, ["a.example.test.archived", "b.example.test.archived"])
		self.assertEqual(self.press.cleaned_servers, [("f1", True)])
		availability = {row["name"]: row["files_availability"] for row in self.press.tables["Site Backup"]}
		for slug in ("a", "b"):
			self.assertEqual(availability[f"{slug}-offsite"], "Unavailable")
			self.assertEqual(availability[f"{slug}-local"], "Unavailable")
		# Passwords and encryption keys leave the site configuration. Other keys stay.
		left = {
			(row["parent"], row["key"])
			for row in self.press.tables["Site Config"]
			if row["parent"].endswith(".archived")
		}
		self.assertEqual(
			left,
			{
				(site, key)
				for site in ("a.example.test.archived", "b.example.test.archived")
				for key in ("keycloak_client_id", "keycloak_service_client_id", "mail_server")
			},
		)
		# The tenant's Keycloak clients and audience scopes are deleted.
		self.assertEqual(sorted(self.keycloak.clients.values()), ["site-other", "site-other-service"])
		self.assertEqual(sorted(self.keycloak.scopes.values()), ["aud-site-other"])
		# The other team is untouched.
		other = [row for row in self.press.tables["Site Backup"] if row["site"] == "other.example.test"]
		self.assertEqual({row["files_availability"] for row in other}, {"Available"})
		self.assertEqual(
			len([row for row in self.press.tables["Site Config"] if row["parent"] == "other.example.test"]), 6
		)
		# Billing records are kept.
		self.assertEqual(self.press.tables["Invoice"], [{"name": "inv-a", "team": "team-a"}])
		# The endpoint checked the operator's write right on the closed company.
		self.assertIn(("team-a", "write"), self.press.checked_teams)
		# A signed confirmation record is written.
		[record] = self.press.tables["PTR Tenant Erasure"]
		self.assertEqual(
			(record["closure"], record["team"], record["erased_by"]), ("closure-a", "team-a", OPERATOR)
		)
		self.assertEqual(record["erased_at"], self.today)
		self.assertRegex(record["signature"], r"^[0-9a-f]{64}$")
		signer = self.erasure.ConfirmationSigner(SIGNING_INPUT)
		payload = {
			"closure": "closure-a",
			"team": "team-a",
			"organization_id": "org-a",
			"erased_at": self.today,
			"erased_by": OPERATOR,
			"details": __import__("json").loads(record["details"]),
		}
		self.assertTrue(signer.verify(payload, record["signature"]))
		self.assertFalse(signer.verify({**payload, "team": "team-b"}, record["signature"]))
		self.assertEqual(
			payload["details"]["keycloak_clients"], ["site-a", "site-a-service", "site-b", "site-b-service"]
		)
		# A repeated request returns the same confirmation and deletes nothing again.
		self.keycloak.requests.clear()
		self.assertEqual(
			self.erase(),
			{"closure": "closure-a", "erased": True, "repeated": True, "confirmation": "erasure-1"},
		)
		self.assertEqual(self.keycloak.requests, [])
		self.assertEqual(len(self.press.tables["PTR Tenant Erasure"]), 1)

	def test_cc_p225_b_deletion_date_not_reached_erases_nothing(self):
		for delete_on in (date(2026, 12, 27), date(2026, 12, 26), None):
			with self.subTest(delete_on=delete_on):
				self.start(delete_on=delete_on)
				self.assert_nothing_erased(self.erase(), "not_due")

	def test_cc_p225_c_legal_hold_erases_nothing(self):
		self.start(delete_on=date(2026, 12, 1), legal_hold=1)
		self.assert_nothing_erased(self.erase(), "legal_hold")

	def test_reopened_team_or_live_site_erases_nothing(self):
		self.start(delete_on=date(2026, 12, 1))
		self.press.tables["Team"][0]["enabled"] = 1
		self.assert_nothing_erased(self.erase(), "reopened")
		self.start(delete_on=date(2026, 12, 1))
		self.press.tables["Site"][0]["status"] = "Active"
		self.assert_nothing_erased(self.erase(), "site_not_archived")

	def test_missing_keycloak_admin_account_stops_before_any_deletion(self):
		self.start(delete_on=date(2026, 12, 1))
		del self.framework.conf["keycloak_admin_client_secret"]
		with self.assertRaises(Invalid):
			self.erase()
		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(self.press.cleaned_servers, [])
		self.assertEqual(len(self.press.tables["Site Config"]), 18)
		self.assertEqual(len(self.keycloak.clients), 6)

	def test_only_system_manager_may_erase(self):
		self.start(delete_on=date(2026, 12, 1))
		self.roles = {"Press Admin"}
		with self.assertRaises(Refused):
			self.erase()
		self.assertEqual(self.press.deleted_objects, [])
		self.assertEqual(len(self.keycloak.clients), 6)


if __name__ == "__main__":
	unittest.main()
