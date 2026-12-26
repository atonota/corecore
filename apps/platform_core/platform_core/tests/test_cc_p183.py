# SPDX-License-Identifier: MIT
"""CC-P183: Frappe lists the active organisation memberships for the comparison command.

Keycloak organisation membership and the `PLT Organization Membership` record are kept apart
(AJA-368, AJA-391). The `atonota-login compare-memberships` command compares the two. Frappe gives
it the list of active memberships in two ways:

- the endpoint `platform_core.identity.enterprise_sync.active_memberships`, for `System Manager` only,
- the hand-started command `bench --site <site> export-organization-memberships --path <file>`.

Expected behaviour comes from task CC-P183:

- CC-P183-A: a user who left the Keycloak organisation still has an active Frappe record. The list
  names that membership by its Keycloak subject, so the command can report the difference.
- CC-P183-B: the list and the export only read. They write no record and no role.
- CC-P183-C: a user without the `System Manager` role calls the endpoint and gets 403. The real HTTP
  path of a bench site is checked in `platform_core/identity/test_enterprise_sync.py`.

Each test builds its own `MembershipSite` with its own site, records and session, so the samples
share no state. Keycloak is not called. The list holds no e-mail.
"""

import contextlib
import importlib
import io
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
BACKEND = PACKAGE.parents[2]


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()

MEMBERSHIP = "PLT Organization Membership"
POLICY = "PLT Organization Sign-in Policy"
LINK = "PLT Identity Link"
ISSUER = "http://identity.cc-p183.localhost:8660/realms/platform"
ORG_A = "1a2b3c4d-0000-4000-8000-0000000183aa"
ORG_B = "1a2b3c4d-0000-4000-8000-0000000183bb"
MANAGER = "cc-p183.yonetici@example.test"
MEMBER = "cc-p183.uye@example.test"
LEFT = "cc-p183.ayrilan@example.test"
UNLINKED = "cc-p183.hesapsiz@example.test"
ENDPOINT = "platform_core.identity.enterprise_sync.active_memberships"


class Forbidden(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Only the framework boundary, used when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	frappe_utils = _module(
		"frappe.utils",
		cint=int,
		get_datetime=lambda moment: moment,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: None,
	)
	return {
		"frappe": _module(
			"frappe",
			whitelist=decorator,
			_=lambda text, context=None: text,
			PermissionError=Forbidden,
			ValidationError=ValueError,
			utils=frappe_utils,
		),
		"frappe.utils": frappe_utils,
		# The real module reads the site configuration. Each test gives its own issuer instead.
		"platform_core.identity.site_settings": _module(
			"platform_core.identity.site_settings", issuer=lambda: ISSUER
		),
	}


def _load():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.identity.enterprise_sync")
	for folder in (PACKAGE.parent, BACKEND / "identity" / "atonota_login"):
		if str(folder) not in sys.path:
			sys.path.insert(0, str(folder))
	with patch.dict(sys.modules, _stand_ins()):
		for name in [name for name in sys.modules if name.startswith("platform_core.identity.enterprise")]:
			del sys.modules[name]
		return importlib.import_module("platform_core.identity.enterprise_sync")


enterprise_sync = _load()


def _command_module():
	"""Load `platform_core/commands.py` with stand-ins for click and the bench context."""

	def command(name):
		def wrap(function):
			function.name = name
			function.callback = function
			return function

		return wrap

	click = _module(
		"click", command=command, option=lambda *a, **k: (lambda function: function), echo=print
	)
	bench = _module(
		"frappe.commands", pass_context=lambda function: function, get_site=lambda context: context.sites[0]
	)
	sync = _module("frappe.utils.synchronization", filelock=lambda _key: contextlib.nullcontext())
	spec = importlib.util.spec_from_file_location("platform_core_commands_cc_p183", PACKAGE / "commands.py")
	module = importlib.util.module_from_spec(spec)
	with patch.dict(
		sys.modules,
		{
			"click": click,
			"frappe.commands": bench,
			"frappe.utils.synchronization": sync,
			"frappe": _module("frappe"),
		},
	):
		spec.loader.exec_module(module)
	return module


class Row(dict):
	__getattr__ = dict.get


class MembershipSite:
	"""One isolated trial site: its records, its session and a read-only database stand-in."""

	def __init__(self, site: str, user: str, roles: list[str]):
		self.site = site
		self.writes: list[tuple] = []
		self.tables = {MEMBERSHIP: [], POLICY: [], LINK: []}
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(site=site),
			session=SimpleNamespace(user=user),
			roles=set(roles),
			PermissionError=Forbidden,
			only_for=self._only_for,
			has_permission=lambda doctype, ptype="read", **options: "System Manager" in self.frappe.roles,
			throw=self._throw,
			get_all=self._get_all,
			get_doc=lambda *args, **kwargs: self.writes.append(("get_doc", args)),
			db=SimpleNamespace(
				set_value=lambda *args, **kwargs: self.writes.append(("set_value", args)),
				delete=lambda *args, **kwargs: self.writes.append(("delete", args)),
			),
			init=lambda site: self.writes.append(("init", site)),
			connect=lambda: None,
			destroy=lambda: None,
		)

	def member(self, name: str, user: str, organization: str, status: str = "active"):
		self.tables[MEMBERSHIP].append(Row(name=name, user=user, organization=organization, status=status))

	def link(self, user: str, subject: str, issuer: str = ISSUER):
		self.tables[LINK].append(Row(user=user, subject=subject, issuer=issuer, modified=len(self.tables[LINK])))

	@staticmethod
	def _throw(message, exception=ValueError):
		raise exception(message)

	def _only_for(self, roles):
		roles = (roles,) if isinstance(roles, str) else roles
		if self.frappe.roles.isdisjoint(roles):
			raise Forbidden

	@staticmethod
	def _matches(row, filters):
		for field, wanted in (filters or {}).items():
			if isinstance(wanted, tuple) and wanted[0] == "in":
				if row.get(field) not in wanted[1]:
					return False
			elif row.get(field) != wanted:
				return False
		return True

	def _get_all(self, doctype, filters=None, fields=None, pluck=None, distinct=False, order_by=None, **options):
		rows = [row for row in self.tables[doctype] if self._matches(row, filters)]
		if order_by == "modified desc":
			rows = sorted(rows, key=lambda row: row["modified"], reverse=True)
		if pluck:
			values = [row.get(pluck) for row in rows]
			return list(dict.fromkeys(values)) if distinct else values
		return [Row({field: row.get(field) for field in fields}) for row in rows]

	def open(self):
		"""Bind the product module to this site for the test."""
		stack = [
			patch.object(enterprise_sync, "frappe", self.frappe),
			patch.object(enterprise_sync, "site_settings", SimpleNamespace(issuer=lambda: ISSUER)),
		]
		for patcher in stack:
			patcher.start()
		return stack


class SiteTest(unittest.TestCase):
	def make_site(self, name: str, user: str = MANAGER, roles=("System Manager",)) -> MembershipSite:
		site = MembershipSite(name, user, list(roles))
		for patcher in site.open():
			self.addCleanup(patcher.stop)
		return site


class TestCCP183ActiveMembershipList(SiteTest):
	"""CC-P183-A and CC-P183-B: the list names every active membership and writes nothing."""

	def setUp(self):
		self.site = self.make_site("cc-p183-a.localhost")
		self.site.member("MEM-0001", MEMBER, ORG_A)
		# This user left the Keycloak organisation. The Frappe record stays active.
		self.site.member("MEM-0002", LEFT, ORG_A)
		self.site.member("MEM-0003", UNLINKED, ORG_A)
		self.site.member("MEM-0004", MEMBER, ORG_B, status="ended")
		self.site.link(MEMBER, "sub-cc-p183-uye")
		self.site.link(LEFT, "sub-cc-p183-ayrilan")
		# A link of another issuer is not a user of the platform realm.
		self.site.link(UNLINKED, "sub-baska", issuer="https://other.example/realms/platform")

	def test_endpoint_lists_active_memberships_by_subject(self):
		report = enterprise_sync.active_memberships()
		self.assertEqual(report["organizations"], [ORG_A, ORG_B])
		self.assertEqual(
			report["members"],
			[
				{"organization": ORG_A, "subject": "sub-cc-p183-uye", "membership": "MEM-0001"},
				{"organization": ORG_A, "subject": "sub-cc-p183-ayrilan", "membership": "MEM-0002"},
				{"organization": ORG_A, "subject": None, "membership": "MEM-0003"},
			],
		)
		text = json.dumps(report)
		for email in (MEMBER, LEFT, UNLINKED):
			self.assertNotIn(email, text)
		self.assertEqual(self.site.writes, [])

	def test_bench_command_writes_the_same_list_to_a_private_file(self):
		commands = _command_module()
		names = [command.name for command in commands.commands]
		self.assertIn("export-organization-memberships", names)
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		path = os.path.join(folder.name, "memberships.json")
		package = importlib.import_module("platform_core.identity")
		with (
			patch.object(commands, "frappe", self.site.frappe),
			patch.dict(sys.modules, {"platform_core.identity.enterprise_sync": enterprise_sync}),
			patch.object(package, "enterprise_sync", enterprise_sync, create=True),
			contextlib.redirect_stdout(io.StringIO()) as output,
		):
			commands.commands[0].callback(SimpleNamespace(sites=[self.site.site]), path=path)
		self.assertIn("3 active memberships were written.", output.getvalue())
		with open(path, encoding="utf-8") as handle:
			self.assertEqual(json.load(handle), enterprise_sync.active_memberships())
		self.assertEqual(os.stat(path).st_mode & 0o077, 0)
		# The command opens the site and reads. It writes no record.
		self.assertEqual(self.site.writes, [("init", self.site.site)])


class TestCCP183EndpointAccess(SiteTest):
	"""CC-P183-C: a user without the System Manager role gets 403 and no list."""

	def test_user_without_system_manager_gets_403(self):
		site = self.make_site("cc-p183-c.localhost", user="cc-p183.calisan@example.test", roles=["Employee"])
		site.member("MEM-0101", MEMBER, ORG_A)
		site.link(MEMBER, "sub-cc-p183-uye")
		with self.assertRaises(Exception) as raised:
			enterprise_sync.active_memberships()
		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		with self.assertRaises(Exception) as raised:
			enterprise_sync.export_memberships(os.devnull)
		self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertEqual(site.writes, [])


if __name__ == "__main__":
	unittest.main()
