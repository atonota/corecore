# SPDX-License-Identifier: AGPL-3.0
"""CC-05: the trial setup opens the first admin account of the new site.

The test runs the product path without a bench. A trial setup result comes in through the
"Product Trial Request" document hook. The hook queues the job, and the test runs the queued job.
The job talks to the tenant site through its REST API. A fake tenant site answers those calls,
so the real HTTP client code of press_tr runs.
"""

import ast
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit

APP = Path(__file__).resolve().parents[1] / "press_tr"

TENANT_ADMIN = "Tenant Admin"
# frappe.enqueue keeps these arguments for itself. It passes the rest to the job.
ENQUEUE_OPTIONS = {"queue", "enqueue_after_commit", "job_id", "deduplicate", "timeout", "now"}
PLATFORM_ROLES = {
	"Administrator",
	"System Manager",
	"Platform Operator",
	"Press Admin",
	"Press Support Agent",
}


class FakeResponse:
	def __init__(self, status_code, body=None):
		self.status_code = status_code
		self._body = body if body is not None else {}

	def json(self):
		return self._body

	def raise_for_status(self):
		if self.status_code >= 400:
			raise RuntimeError(f"status {self.status_code}")


class FakeTenantSite:
	"""A tenant site that answers the Frappe REST calls of press_tr."""

	def __init__(self, host):
		self.host = host
		self.users = {}
		self.writes = []
		self.sids = []

	def _check(self, url, cookies):
		parts = urlsplit(url)
		if parts.netloc != self.host:
			raise AssertionError(f"Call to another host: {parts.netloc}")
		self.sids.append(cookies.get("sid"))
		return unquote(parts.path)

	def get(self, url, *, params=None, cookies=None, timeout=None, allow_redirects=None):
		path = self._check(url, cookies)
		if path == "/api/resource/User":
			filters = json.loads(params["filters"])
			self.assert_role_filter(filters)
			role = filters[0][3]
			names = [{"name": name} for name, roles in self.users.items() if role in roles]
			return FakeResponse(200, {"data": names})
		email = path.removeprefix("/api/resource/User/")
		if email not in self.users:
			return FakeResponse(404)
		roles = [{"role": role} for role in self.users[email]]
		return FakeResponse(200, {"data": {"name": email, "roles": roles}})

	def assert_role_filter(self, filters):
		if filters[0][:3] != ["Has Role", "role", "="]:
			raise AssertionError(f"Unexpected filter: {filters}")

	def post(self, url, *, json=None, cookies=None, timeout=None, allow_redirects=None):
		path = self._check(url, cookies)
		if path != "/api/resource/User":
			raise AssertionError(path)
		self.writes.append(("insert", json))
		self.users[json["email"]] = [row["role"] for row in json["roles"]]
		return FakeResponse(200, {"data": {"name": json["email"]}})

	def put(self, url, *, json=None, cookies=None, timeout=None, allow_redirects=None):
		path = self._check(url, cookies)
		email = path.removeprefix("/api/resource/User/")
		self.writes.append(("update", json))
		self.users[email] = [row["role"] for row in json["roles"]]
		return FakeResponse(200, {"data": {"name": email}})


class FirstAdminTest(unittest.TestCase):
	def setUp(self):
		self.teams = {
			"team-a": SimpleNamespace(user="owner-a@example.test"),
			"team-b": SimpleNamespace(user="owner-b@example.test"),
		}
		self.sites = {
			"s1.example.test": SimpleNamespace(name="s1.example.test", team="team-a", host_name=None)
		}
		self.tenant = FakeTenantSite("s1.example.test")
		self.press_roles = {"owner-a@example.test": ["Press User"], "owner-b@example.test": ["Press User"]}
		self.queue = []

		framework = ModuleType("frappe")
		framework._ = lambda text, context=None: text
		framework.PermissionError = type("PermissionError", (Exception,), {})
		framework.ValidationError = type("ValidationError", (Exception,), {})

		def throw(message, exception=framework.ValidationError):
			raise exception(message)

		framework.throw = throw
		framework.session = SimpleNamespace(user="Administrator")
		framework.local = SimpleNamespace(request=None, job=SimpleNamespace())
		framework.conf = SimpleNamespace()
		framework.get_roles = lambda user=None: list(self.press_roles.get(user, []))

		def get_value(doctype, name, field, *args, **kwargs):
			if doctype == "Site":
				site = self.sites.get(name)
				return getattr(site, field) if site else None
			if doctype == "Team":
				team = self.teams.get(name)
				return getattr(team, field) if team else None
			raise AssertionError(doctype)

		framework.db = SimpleNamespace(get_value=get_value)

		def get_doc(doctype, name, *args, **kwargs):
			if doctype != "Site":
				raise AssertionError(doctype)
			site = self.sites[name]
			doc = SimpleNamespace(**vars(site))
			doc.get_login_sid = lambda user="Administrator": f"sid-of-{user}"
			return doc

		framework.get_doc = get_doc
		self.lock = SimpleNamespace(acquire=Mock(return_value=True), release=Mock())
		framework.cache = SimpleNamespace(make_key=lambda key: key, lock=Mock(return_value=self.lock))
		framework.enqueue = lambda method, **kwargs: self.queue.append(
			(method, {key: argument for key, argument in kwargs.items() if key not in ENQUEUE_OPTIONS})
		)
		framework.logger = lambda *args, **kwargs: Mock()
		self.framework = framework

		password = ModuleType("frappe.utils.password")
		password.remove_encrypted_password = Mock()
		framework_utils = ModuleType("frappe.utils")
		framework_utils.password = password
		recovery = ModuleType("press_tr.press_identity.recovery")
		recovery.REVIEWER_ROLE = "Recovery Reviewer"
		http = ModuleType("requests")
		http.get = self.tenant.get
		http.post = self.tenant.post
		http.put = self.tenant.put
		modules = patch.dict(
			sys.modules,
			{
				"frappe": framework,
				"frappe.utils": framework_utils,
				"frappe.utils.password": password,
				"press_tr": ModuleType("press_tr"),
				"press_tr.press_identity": ModuleType("press_tr.press_identity"),
				"press_tr.press_identity.recovery": recovery,
				"requests": http,
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		spec = importlib.util.spec_from_file_location(
			"isolated_accounts", APP / "press_identity" / "accounts.py"
		)
		self.accounts = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.accounts)

	def setup_result(self, team="team-a", status="Site Created", site="s1.example.test"):
		return SimpleNamespace(
			doctype="Product Trial Request", name="ptr-1", team=team, site=site, status=status
		)

	def run_setup_result(self, doc):
		"""Run the document hook, then every job it queued, like the worker does."""
		self.accounts.on_trial_request_update(doc)
		jobs, self.queue = self.queue, []
		for method, kwargs in jobs:
			self.assertTrue(method.startswith("press_tr.press_identity.accounts."))
			getattr(self.accounts, method.rsplit(".", 1)[-1])(**kwargs)
		return jobs

	def admins(self):
		return sorted(name for name, roles in self.tenant.users.items() if TENANT_ADMIN in roles)

	def test_cc_05_a_same_setup_result_twice_gives_one_first_admin(self):
		self.run_setup_result(self.setup_result())
		self.run_setup_result(self.setup_result())

		# The company has exactly one first admin: the owner of the company of the site.
		self.assertEqual(self.admins(), ["owner-a@example.test"])
		# The second run reads the site and writes nothing.
		self.assertEqual(len(self.tenant.writes), 1)
		# The role is given only on this site. No platform role is given there or in Press.
		self.assertEqual(self.tenant.users["owner-a@example.test"], [TENANT_ADMIN])
		self.assertFalse(PLATFORM_ROLES & set(self.tenant.users["owner-a@example.test"]))
		self.assertEqual(self.press_roles["owner-a@example.test"], ["Press User"])
		# Press uses its own site session, and one lock per site keeps two runs apart.
		self.assertEqual(set(self.tenant.sids), {"sid-of-Administrator"})
		self.framework.cache.lock.assert_called_with(
			"press_tr:first-admin:s1.example.test", timeout=60, blocking_timeout=5
		)

	def test_cc_05_a_existing_admin_keeps_the_site_at_one_first_admin(self):
		self.tenant.users["owner-a@example.test"] = ["Desk User"]
		self.run_setup_result(self.setup_result())
		self.run_setup_result(self.setup_result())
		self.assertEqual(self.admins(), ["owner-a@example.test"])
		self.assertEqual(self.tenant.users["owner-a@example.test"], ["Desk User", TENANT_ADMIN])
		self.assertEqual(len(self.tenant.writes), 1)

	def test_cc_05_b_owner_of_another_company_cannot_become_admin_of_this_site(self):
		# The setup result names team B, but site S1 belongs to team A.
		self.accounts.on_trial_request_update(self.setup_result(team="team-b"))
		self.assertEqual(len(self.queue), 1)
		method, kwargs = self.queue.pop()
		with self.assertRaises(self.framework.PermissionError):
			getattr(self.accounts, method.rsplit(".", 1)[-1])(**kwargs)
		# A direct call with the owner of team B is refused for site S1 too.
		with self.assertRaises(self.framework.PermissionError):
			self.accounts.FirstSiteAdmin().ensure("s1.example.test", "team-a", "owner-b@example.test")
		with self.assertRaises(self.framework.PermissionError):
			self.accounts.FirstSiteAdmin().ensure("s1.example.test", "team-b", "owner-b@example.test")
		self.assertEqual(self.admins(), [])
		self.assertEqual(self.tenant.writes, [])

	def test_cc_05_b_owner_of_another_company_is_refused_after_the_first_admin(self):
		self.run_setup_result(self.setup_result())
		with self.assertRaises(self.framework.PermissionError):
			self.accounts.FirstSiteAdmin().ensure("s1.example.test", "team-b", "owner-b@example.test")
		self.assertEqual(self.admins(), ["owner-a@example.test"])

	def test_hooks_bind_the_trial_setup_result_to_the_first_admin_job(self):
		tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		events = next(
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "doc_events"
		)
		self.assertEqual(
			events["Product Trial Request"],
			{"on_update": "press_tr.press_identity.accounts.on_trial_request_update"},
		)

	def test_setup_result_before_the_site_is_ready_queues_nothing(self):
		for status in ("Pending", "Wait for Site", "Error"):
			with self.subTest(status=status):
				self.assertEqual(self.run_setup_result(self.setup_result(status=status)), [])
		self.assertEqual(self.run_setup_result(self.setup_result(site=None)), [])
		self.assertEqual(self.tenant.writes, [])


if __name__ == "__main__":
	unittest.main()
