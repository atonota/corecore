# SPDX-License-Identifier: MIT
"""CC-P358 (G-147): every tenant carries an isolation tier, and tiers 2 and 3 keep tenants apart.

G-147 tiers:
1. shared bench,
2. own bench, own database user and own encryption key,
3. own server, own network and own secrets.

The tier lives in the press_tr "Site" field ``ptr_isolation_tier``. A blank tier is tier 1.
``deploy/tenant_isolation.py`` provisions a tier 2 bench and checks two tenants against each other.

CC-P358-A: a tier 2 tenant tries to read the other tenant's file. The read is denied.
CC-P358-B: a tier 2 tenant tries to connect to the other tenant's database. The connection is denied.

The server and the MariaDB server are external services. ``FakeHost`` checks POSIX owner and mode
bits the way the kernel does. ``FakeMariaDB`` keeps users and grants the way MariaDB does. The
product code sends them the same commands as to the real services. All tenants are made up.

Run: python3.14 -I -m unittest discover -s deploy/tests -p 'test_cc_p358.py' -v
"""

import importlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path, PurePosixPath
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))
import tenant_isolation as isolation  # noqa: E402

FIRST = "acme.localhost"
SECOND = "beta.localhost"


class FakeHost:
	"""One server. Files carry an owner and a mode. Reads follow the POSIX permission check."""

	def __init__(self):
		self.users = {"root"}
		self.entries = {"/": ("root", 0o755, None)}

	def ensure_user(self, name):
		self.users.add(name)

	def _parents(self, path):
		for parent in reversed(PurePosixPath(path).parents):
			yield str(parent)

	def make_private_dir(self, path, owner):
		if owner not in self.users:
			raise LookupError(owner)
		for parent in self._parents(path):
			self.entries.setdefault(parent, ("root", 0o755, None))
		self.entries[path] = (owner, 0o700, None)

	def write_private_file(self, path, owner, content):
		if owner not in self.users:
			raise LookupError(owner)
		self.entries[path] = (owner, 0o600, content)

	def _allowed(self, user, owner, mode, bit):
		if user == "root":
			return True
		return bool(mode & (bit << 6 if user == owner else bit))

	def read_as(self, user, path):
		if user not in self.users:
			raise LookupError(user)
		for parent in self._parents(path):
			if parent not in self.entries:
				raise FileNotFoundError(path)
			owner, mode, _content = self.entries[parent]
			if not self._allowed(user, owner, mode, 0o1):
				raise PermissionError(path)
		if path not in self.entries:
			raise FileNotFoundError(path)
		owner, mode, content = self.entries[path]
		if not self._allowed(user, owner, mode, 0o4):
			raise PermissionError(path)
		return content


class FakeMariaDB:
	"""One MariaDB server. It runs the provisioning SQL and checks grants on connect."""

	CREATE_DATABASE = re.compile(r"CREATE DATABASE IF NOT EXISTS `(\w+)`")
	CREATE_USER = re.compile(r"CREATE USER IF NOT EXISTS '(\w+)'@'%' IDENTIFIED BY '([\w-]+)'")
	ALTER_USER = re.compile(r"ALTER USER '(\w+)'@'%' IDENTIFIED BY '([\w-]+)'")
	GRANT = re.compile(r"GRANT ALL PRIVILEGES ON `(\w+)`\.\* TO '(\w+)'@'%'")

	def __init__(self):
		self.databases = set()
		self.users = {}
		self.grants = set()
		self.statements = []

	def execute(self, sql):
		self.statements.append(sql)
		for statement in filter(None, (part.strip() for part in sql.split(";"))):
			if match := self.CREATE_DATABASE.fullmatch(statement):
				self.databases.add(match[1])
			elif match := self.CREATE_USER.fullmatch(statement):
				self.users.setdefault(match[1], match[2])
			elif match := self.ALTER_USER.fullmatch(statement):
				self.users[match[1]] = match[2]
			elif match := self.GRANT.fullmatch(statement):
				self.grants.add((match[2], match[1]))
			elif statement != "FLUSH PRIVILEGES":
				raise AssertionError(f"unexpected SQL: {statement}")

	def connect(self, user, password, database):
		if self.users.get(user) != password:
			raise PermissionError(f"Access denied for user '{user}'")
		if database not in self.databases:
			raise PermissionError(f"Unknown database '{database}'")
		if (user, database) not in self.grants:
			raise PermissionError(f"Access denied for user '{user}' to database '{database}'")


def provision_pair(tier, *, separate_servers=False):
	"""Provision both tenants. Tier 3 tenants each get their own server and MariaDB server."""
	host, db = FakeHost(), FakeMariaDB()
	second_host, second_db = (FakeHost(), FakeMariaDB()) if separate_servers else (host, db)
	first = isolation.provision(isolation.plan(FIRST, tier), host, db)
	second = isolation.provision(isolation.plan(SECOND, tier), second_host, second_db)
	return first, second, host, db


class TierTwoIsolation(unittest.TestCase):
	def test_cc_p358_a_tier_two_tenant_cannot_read_other_tenant_file(self):
		first, second, host, db = provision_pair(2)

		report = isolation.verify(first, second)

		self.assertEqual(report["file_read"], "denied")
		self.assertEqual(report["status"], "pass")
		# The owner still reads its own secret file, so the denial is not a broken file.
		self.assertIn(first.secrets.encryption_key, host.read_as(first.plan.unix_user, first.plan.site_config).decode())
		with self.assertRaises(PermissionError):
			host.read_as(first.plan.unix_user, second.plan.site_config)
		with self.assertRaises(PermissionError):
			host.read_as(first.plan.unix_user, second.plan.private_files + "/probe.txt")

	def test_cc_p358_b_tier_two_tenant_cannot_connect_to_other_tenant_database(self):
		first, second, host, db = provision_pair(2)

		report = isolation.verify(first, second)

		self.assertEqual(report["db_connect"], "denied")
		self.assertEqual(report["status"], "pass")
		db.connect(first.plan.db_user, first.secrets.db_password, first.plan.db_name)
		with self.assertRaises(PermissionError):
			db.connect(first.plan.db_user, first.secrets.db_password, second.plan.db_name)

	def test_tier_two_gives_each_tenant_its_own_user_database_user_and_key(self):
		first, second, _host, _db = provision_pair(2)
		self.assertNotEqual(first.plan.unix_user, second.plan.unix_user)
		self.assertNotEqual(first.plan.bench_dir, second.plan.bench_dir)
		self.assertNotEqual(first.plan.db_user, second.plan.db_user)
		self.assertNotEqual(first.secrets.encryption_key, second.secrets.encryption_key)
		self.assertNotEqual(first.secrets.db_password, second.secrets.db_password)

	def test_tier_one_shared_bench_fails_the_check(self):
		"""A shared bench runs both sites as one user, so the same check reports the leak."""
		first, second, host, db = provision_pair(1)
		report = isolation.verify(first, second)
		self.assertEqual(report["file_read"], "allowed")
		self.assertEqual(report["status"], "fail")


class TierThreeIsolation(unittest.TestCase):
	def test_tier_three_tenant_cannot_read_file_or_connect_across_servers(self):
		first, second, host, db = provision_pair(3, separate_servers=True)
		report = isolation.verify(first, second)
		self.assertEqual((report["file_read"], report["db_connect"]), ("denied", "denied"))
		self.assertEqual(report["status"], "pass")

	def test_tier_three_on_one_server_fails_the_check(self):
		first, second, host, db = provision_pair(3)
		report = isolation.verify(first, second)
		self.assertEqual(report["status"], "fail")
		self.assertIn("tier 3 tenants share a server", report["reasons"])

	def test_tier_three_plan_names_own_server_network_and_secrets(self):
		first, second = isolation.plan(FIRST, 3), isolation.plan(SECOND, 3)
		self.assertNotEqual(first.network, second.network)
		self.assertNotEqual(first.secrets_path, second.secrets_path)
		self.assertTrue(first.own_server and second.own_server)


class CommandServer:
	"""Answers the argument lists that ShellHost and MariaDBClient send, like a Linux server would.

	``FakeHost`` and ``FakeMariaDB`` keep the state. Denials come back as a nonzero exit code and the
	same error text that ``cat`` and the ``mariadb`` client print.
	"""

	def __init__(self):
		self.host, self.db = FakeHost(), FakeMariaDB()
		self.calls = []

	def __call__(self, prefix, args, content=None):
		self.calls.append((list(prefix), list(args)))
		try:
			stdout = self._answer(list(args), content)
		except PermissionError as error:
			return finished(1, b"", f"Permission denied: {error}".encode())
		except FileNotFoundError as error:
			return finished(1, b"", f"No such file or directory: {error}".encode())
		except LookupError as error:
			return finished(1, b"", f"no such user: {error}".encode())
		return finished(0, stdout, b"")

	def _answer(self, args, content):
		match args:
			case ["id", "-u", name]:
				if name not in self.host.users:
					raise LookupError(name)
			case ["useradd", "--system", "--user-group", "--no-create-home", name]:
				self.host.ensure_user(name)
			case ["install", "-d", "-m", "0700", "-o", owner, "-g", _group, path]:
				self.host.make_private_dir(path, owner)
			case ["install", "-m", "0600", "-o", owner, "-g", _group, "/dev/stdin", path]:
				self.host.write_private_file(path, owner, content)
			case ["runuser", "-u", user, "--", "cat", "--", path]:
				return self.host.read_as(user, path)
			case ["env", credential, "mariadb", "-h", _server, "-u", user, *rest]:
				password = credential.removeprefix("MYSQL_PWD=")
				try:
					self._sql(user, password, rest)
				except PermissionError as error:
					raise PermissionError(f"ERROR 1045 (28000): Access denied: {error}") from None
			case _:
				raise AssertionError(f"unexpected command: {args}")
		return b""

	def _sql(self, user, password, rest):
		match rest:
			case ["-e", sql] if user == "root" and password == ADMIN_CREDENTIAL:
				self.db.execute(sql)
			case ["-D", database, "-e", "SELECT 1"]:
				self.db.connect(user, password, database)
			case _:
				raise PermissionError(user)


ADMIN_CREDENTIAL = "test-admin-only"


def finished(returncode, stdout, stderr):
	"""The fields of subprocess.CompletedProcess that ShellHost and MariaDBClient read."""
	return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class CommandLineTrial(unittest.TestCase):
	"""The operator runs the script. ShellHost and MariaDBClient send real argument lists."""

	def trial(self, tier):
		server = CommandServer()
		with tempfile.TemporaryDirectory() as folder, \
				patch.object(isolation, "run", server), \
				patch.dict(os.environ, {isolation.ADMIN_CREDENTIAL_ENV: ADMIN_CREDENTIAL}), \
				redirect_stdout(io.StringIO()):
			report_path = Path(folder) / "result.json"
			code = isolation.main([
				"--first-site", FIRST, "--second-site", SECOND, "--tier", str(tier),
				"--prefix", "docker exec -i bench", "--db-prefix", "docker exec -i db",
				"--result", str(report_path),
			])
			report = json.loads(report_path.read_text())
		return code, report, server

	def test_tier_two_trial_denies_file_read_and_database_connect(self):
		code, report, server = self.trial(2)
		self.assertEqual(code, 0)
		self.assertEqual((report["file_read"], report["db_connect"]), ("denied", "denied"))
		self.assertEqual(report["status"], "pass")
		bench_calls = [args for prefix, args in server.calls if prefix == ["docker", "exec", "-i", "bench"]]
		db_calls = [args for prefix, args in server.calls if prefix == ["docker", "exec", "-i", "db"]]
		self.assertIn("runuser", {args[0] for args in bench_calls})
		self.assertTrue(db_calls and all(args[2] == "mariadb" for args in db_calls))
		# The tenant secrets reach the server on stdin, never in an argument.
		first = isolation.plan(FIRST, 2)
		self.assertNotIn("encryption_key", " ".join(" ".join(args) for _prefix, args in server.calls))
		self.assertEqual(server.host.entries[first.site_config][:2], (first.unix_user, 0o600))

	def test_tier_one_trial_reports_the_leak(self):
		code, report, _server = self.trial(1)
		self.assertEqual(code, 1)
		self.assertEqual(report["file_read"], "allowed")
		self.assertEqual(report["status"], "fail")

	def test_trial_refuses_a_non_local_site_and_a_tier_three_server(self):
		with redirect_stderr(io.StringIO()):
			self.assertEqual(isolation.main([
				"--first-site", "acme.example.com", "--second-site", SECOND, "--result", "unused.json"]), 2)
			self.assertEqual(isolation.main([
				"--first-site", FIRST, "--second-site", SECOND, "--tier", "3", "--result", "unused.json"]), 2)


class TierRecord(unittest.TestCase):
	def test_plan_rejects_unknown_tier(self):
		for tier in (0, 4, "x"):
			with self.subTest(tier=tier), self.assertRaises(ValueError):
				isolation.plan(FIRST, tier)

	def test_blank_tier_is_tier_one(self):
		self.assertEqual(isolation.plan(FIRST, None).tier, 1)
		self.assertEqual(isolation.plan(FIRST, "").tier, 1)

	def test_site_field_defaults_to_tier_one(self):
		module = load_press_tier()
		field = next(f for f in module.SITE_FIELDS if f["fieldname"] == module.TIER_FIELD)
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"].split("\n"), ["1", "2", "3"])
		self.assertEqual(field["default"], "1")
		self.assertTrue(field["description"])
		doc = SimpleNamespace(ptr_isolation_tier=None)
		module.validate_site_tier(doc)
		self.assertEqual(doc.ptr_isolation_tier, "1")

	def test_site_field_rejects_unknown_tier(self):
		module = load_press_tier()
		with self.assertRaises(ValueError):
			module.validate_site_tier(SimpleNamespace(ptr_isolation_tier="4"))

	def test_site_hooks_create_and_validate_the_field(self):
		hooks = (ROOT / "apps/press_tr/press_tr/hooks.py").read_text()
		self.assertEqual(hooks.count("press_tr.isolation_tier.sync_site_fields"), 2)
		self.assertIn('"press_tr.isolation_tier.validate_site_tier"', hooks)

	def test_documented_table_matches_the_tiers(self):
		doc = (ROOT / "docs/tenant-isolation-tiers.md").read_text()
		self.assertIn(isolation.markdown_table(), doc)
		self.assertEqual(isolation.RESOURCES, ("process", "container", "files", "network", "secrets"))
		self.assertEqual(isolation.TIERS[1].shared, set(isolation.RESOURCES))
		self.assertEqual(isolation.TIERS[2].shared, {"network"})
		self.assertEqual(isolation.TIERS[3].shared, set())

	def test_press_tier_values_match_deploy_tiers(self):
		module = load_press_tier()
		self.assertEqual(module.TIERS, tuple(str(tier) for tier in isolation.TIERS))


def load_press_tier():
	frappe = ModuleType("frappe")
	frappe._ = lambda message, *args, **kwargs: message

	def throw(message, exc=ValueError, **_kwargs):
		raise exc(message)

	frappe.throw = throw
	with (
		patch.object(sys, "path", [str(ROOT / "apps/press_tr"), *sys.path]),
		patch.dict(sys.modules, {"frappe": frappe}),
	):
		sys.modules.pop("press_tr.isolation_tier", None)
		return importlib.import_module("press_tr.isolation_tier")


if __name__ == "__main__":
	unittest.main()
