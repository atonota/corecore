# SPDX-License-Identifier: MIT
"""CC-P358 (G-147): every tenant carries an isolation tier, and tiers 2 and 3 keep tenants apart.

G-147 tiers:
1. shared bench,
2. own bench, own database user and own encryption key,
3. own server, own network and own secrets.

The requested tier lives in the press_tr "Site" field ``ptr_requested_isolation_tier``. A blank
tier is tier 1. Only an operator changes it.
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

	def exists(self, path):
		return path in self.entries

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

	CREATE_DATABASE = re.compile(r"CREATE DATABASE (IF NOT EXISTS )?`(\w+)`")
	CREATE_USER = re.compile(r"CREATE USER (IF NOT EXISTS )?'(\w+)'@'%' IDENTIFIED BY '([\w-]+)'")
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
				if match[2] in self.databases and not match[1]:
					raise RuntimeError(f"ERROR 1007 (HY000): Can't create database '{match[2]}'")
				self.databases.add(match[2])
			elif match := self.CREATE_USER.fullmatch(statement):
				if match[2] in self.users and not match[1]:
					raise RuntimeError(f"ERROR 1396 (HY000): Operation CREATE USER failed for '{match[2]}'")
				self.users.setdefault(match[2], match[3])
			elif match := self.ALTER_USER.fullmatch(statement):
				self.users[match[1]] = match[2]
			elif match := self.GRANT.fullmatch(statement):
				self.grants.add((match[2], match[1]))
			elif statement != "FLUSH PRIVILEGES":
				raise AssertionError(f"unexpected SQL: {statement}")

	def taken(self, user, database):
		return user in self.users or database in self.databases

	def connect(self, user, password, database):
		if self.users.get(user) != password:
			raise PermissionError(f"Access denied for user '{user}'")
		if database not in self.databases:
			raise LookupError(f"Unknown database '{database}'")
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
		for direction in ("first_to_second", "second_to_first"):
			self.assertEqual(report["directions"][direction]["file_read"], "denied")
		for site in (FIRST, SECOND):
			self.assertEqual(report["own_access"][site]["file_read"], "allowed")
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
		for direction in ("first_to_second", "second_to_first"):
			self.assertEqual(report["directions"][direction]["db_connect"], "denied")
		for site in (FIRST, SECOND):
			self.assertEqual(report["own_access"][site]["db_connect"], "allowed")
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

	def test_missing_file_and_unknown_database_are_not_a_denial(self):
		"""A tenant that was never provisioned is not proof of isolation."""
		host, db = FakeHost(), FakeMariaDB()
		first = isolation.provision(isolation.plan(FIRST, 2), host, db)
		ghost_plan = isolation.plan(SECOND, 2)
		ghost = isolation.Tenant(ghost_plan, isolation.new_secrets(), host, db)
		report = isolation.verify(first, ghost)
		self.assertEqual(report["directions"]["first_to_second"]["file_read"], "error")
		self.assertEqual(report["directions"]["first_to_second"]["db_connect"], "error")
		# MariaDB answers an unknown user with "Access denied", so the own check is not "allowed".
		self.assertEqual(report["own_access"][SECOND]["file_read"], "error")
		self.assertNotEqual(report["own_access"][SECOND]["db_connect"], "allowed")
		self.assertNotEqual(report["file_read"], "denied")
		self.assertEqual(report["status"], "fail")

	def test_one_open_direction_fails_the_check(self):
		first, second, host, db = provision_pair(2)
		owner, _mode, content = host.entries[first.plan.site_config]
		host.entries[first.plan.site_config] = (owner, 0o644, content)
		host.entries[first.plan.site_dir] = (owner, 0o755, None)
		host.entries[first.plan.bench_dir] = (owner, 0o755, None)
		host.entries[str(PurePosixPath(first.plan.site_dir).parent)] = ("root", 0o755, None)
		report = isolation.verify(first, second)
		self.assertEqual(report["directions"]["first_to_second"]["file_read"], "denied")
		self.assertEqual(report["directions"]["second_to_first"]["file_read"], "allowed")
		self.assertEqual(report["directions"]["second_to_first"]["db_connect"], "allowed")
		self.assertEqual(report["status"], "fail")

	def test_process_and_container_split_is_not_checked(self):
		first, second, _host, _db = provision_pair(2)
		report = isolation.verify(first, second)
		self.assertEqual((report["process"], report["container"]), ("not_checked", "not_checked"))

	def test_existing_site_config_is_refused_and_kept(self):
		host, db = FakeHost(), FakeMariaDB()
		tenant_plan = isolation.plan(FIRST, 2)
		host.ensure_user("root")
		host.make_private_dir(tenant_plan.site_dir, "root")
		host.write_private_file(tenant_plan.site_config, "root", b'{"encryption_key": "old"}')
		with self.assertRaises(FileExistsError):
			isolation.provision(tenant_plan, host, db)
		self.assertEqual(host.entries[tenant_plan.site_config][2], b'{"encryption_key": "old"}')
		self.assertEqual(db.statements, [])

	def test_existing_bench_folder_is_refused(self):
		host, db = FakeHost(), FakeMariaDB()
		tenant_plan = isolation.plan(FIRST, 2)
		host.make_private_dir(tenant_plan.bench_dir, "root")
		with self.assertRaises(FileExistsError):
			isolation.provision(tenant_plan, host, db)
		self.assertEqual(host.entries[tenant_plan.bench_dir][0], "root")

	def test_existing_database_user_keeps_its_password(self):
		"""Provisioning never changes the password of a database user that already exists."""
		host, db = FakeHost(), FakeMariaDB()
		tenant_plan = isolation.plan(FIRST, 2)
		db.users[tenant_plan.db_user] = "old-password"
		with self.assertRaises(FileExistsError):
			isolation.provision(tenant_plan, host, db)
		self.assertEqual(db.users[tenant_plan.db_user], "old-password")
		self.assertEqual((db.statements, host.users), ([], {"root"}))
		self.assertNotIn(tenant_plan.bench_dir, host.entries)

	def test_existing_database_is_refused_before_any_write(self):
		host, db = FakeHost(), FakeMariaDB()
		tenant_plan = isolation.plan(FIRST, 2)
		db.databases.add(tenant_plan.db_name)
		with self.assertRaises(FileExistsError):
			isolation.provision(tenant_plan, host, db)
		self.assertEqual((db.statements, db.users, host.users), ([], {}, {"root"}))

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
		# The other tenant's files and database are on another server, so there is nothing to open.
		self.assertEqual((report["file_read"], report["db_connect"]), ("separate_server", "separate_server"))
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


BENCH = "fs-cc-p358-bench-1"
DATABASE = "fs-cc-p358-db-1"
ADMIN_CREDENTIAL = "test-admin-only"


def colima(container):
	return ["docker", "--context", "colima", "exec", "-i", container]


class CommandServer:
	"""Answers the argument lists that ShellHost and MariaDBClient send, like a Linux server would.

	``FakeHost`` and ``FakeMariaDB`` keep the state. Denials come back as a nonzero exit code and the
	same error text that ``cat`` and the ``mariadb`` client print. The MariaDB client reads its user
	and password only from the option file and its SQL only from stdin.
	"""

	OPTION = re.compile(r'\[client\]\nuser=(\w+)\npassword="(.*)"\n')

	def __init__(self):
		self.host, self.db = FakeHost(), FakeMariaDB()
		self.calls = []
		self.option_files = {}

	def __call__(self, prefix, args, content=None):
		self.calls.append((list(prefix), list(args)))
		if list(prefix) not in (colima(BENCH), colima(DATABASE)):
			raise AssertionError(f"unexpected prefix: {prefix}")
		try:
			stdout = self._answer(list(args), content)
		except PermissionError as error:
			return finished(1, b"", f"Permission denied: {error}".encode())
		except FileNotFoundError as error:
			return finished(1, b"", f"No such file or directory: {error}".encode())
		except LookupError as error:
			return finished(1, b"", f"ERROR 1049 (42000): {error}".encode())
		except RuntimeError as error:
			return finished(1, b"", str(error).encode())
		# "test -e" answers a missing path with exit code 1 and no output.
		return finished(1, b"", b"") if stdout is None else finished(0, stdout, b"")

	def _answer(self, args, content):
		match args:
			case ["id", "-u", name]:
				if name not in self.host.users:
					raise LookupError(name)
			case ["test", "-e", path]:
				if not self.host.exists(path):
					return None
			case ["useradd", "--system", "--user-group", "--no-create-home", name]:
				self.host.ensure_user(name)
			case ["install", "-d", "-m", "0700", "-o", owner, "-g", _group, path]:
				self.host.make_private_dir(path, owner)
			case ["install", "-m", "0600", "-o", owner, "-g", _group, "/dev/stdin", path]:
				self.host.write_private_file(path, owner, content)
			case ["runuser", "-u", user, "--", "cat", "--", path]:
				return self.host.read_as(user, path)
			case ["mktemp"]:
				path = f"/scratch/option{len(self.option_files)}"
				self.option_files[path] = b""
				return path.encode() + b"\n"
			case ["install", "-m", "0600", "/dev/stdin", path] if path in self.option_files:
				self.option_files[path] = content
			case ["rm", "-f", "--", path]:
				self.option_files.pop(path, None)
			case ["mariadb", option, "-h", "127.0.0.1", *rest] if option.startswith("--defaults-extra-file="):
				user, password = self.OPTION.fullmatch(
					self.option_files[option.removeprefix("--defaults-extra-file=")].decode()
				).groups()
				try:
					return self._sql(user, password, rest, content.decode())
				except PermissionError as error:
					raise PermissionError(f"ERROR 1045 (28000): Access denied: {error}") from None
			case _:
				raise AssertionError(f"unexpected command: {args}")
		return b""

	TAKEN = re.compile(
		r"SET @tenant_user = '(\w+)', @tenant_db = '(\w+)';\n"
		r"SELECT \(SELECT COUNT\(\*\) FROM mysql\.user WHERE User = @tenant_user\) \+ "
		r"\(SELECT COUNT\(\*\) FROM information_schema\.SCHEMATA WHERE SCHEMA_NAME = @tenant_db\);"
	)

	def _sql(self, user, password, rest, sql):
		admin = user == "root" and password == ADMIN_CREDENTIAL
		match rest:
			case [] if admin:
				self.db.execute(sql)
			case ["-N", "-B"] if admin and (match := self.TAKEN.fullmatch(sql.strip())):
				return b"1\n" if self.db.taken(*match.groups()) else b"0\n"
			case ["-D", database] if sql == "SELECT 1":
				self.db.connect(user, password, database)
			case _:
				raise PermissionError(user)
		return b""


def finished(returncode, stdout, stderr):
	"""The fields of subprocess.CompletedProcess that ShellHost and MariaDBClient read."""
	return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class CommandLineTrial(unittest.TestCase):
	"""The operator runs the script. ShellHost and MariaDBClient send real argument lists."""

	def trial(self, *extra, server=None, bench=BENCH, database=DATABASE, admin=ADMIN_CREDENTIAL):
		server = server or CommandServer()
		with tempfile.TemporaryDirectory() as folder, \
				patch.object(isolation, "run", server), \
				patch.dict(os.environ, {isolation.ADMIN_CREDENTIAL_ENV: admin}), \
				redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
			report_path = Path(folder) / "result.json"
			code = isolation.main([
				"--first-site", FIRST, "--second-site", SECOND, "--bench-container", bench,
				"--db-container", database, "--result", str(report_path), *extra,
			])
			report = json.loads(report_path.read_text()) if report_path.exists() else None
		return code, report, server

	def test_tier_two_trial_denies_file_read_and_database_connect(self):
		code, report, server = self.trial()
		self.assertEqual(code, 0)
		self.assertEqual((report["file_read"], report["db_connect"]), ("denied", "denied"))
		self.assertEqual(report["status"], "pass")
		bench_calls = [args for prefix, args in server.calls if prefix == colima(BENCH)]
		db_calls = [args for prefix, args in server.calls if prefix == colima(DATABASE)]
		self.assertIn("runuser", {args[0] for args in bench_calls})
		self.assertIn("mariadb", {args[0] for args in db_calls})
		first = isolation.plan(FIRST, 2)
		self.assertEqual(server.host.entries[first.site_config][:2], (first.unix_user, 0o600))
		# Option files are removed after each client call.
		self.assertEqual(server.option_files, {})

	def test_no_call_carries_a_secret(self):
		_code, _report, server = self.trial()
		hidden = {ADMIN_CREDENTIAL}
		for site in (FIRST, SECOND):
			config = json.loads(server.host.entries[isolation.plan(site, 2).site_config][2])
			hidden |= {config["db_password"], config["encryption_key"]}
		self.assertNotIn("", hidden)
		for prefix, args in server.calls:
			text = " ".join([*prefix, *args])
			for secret in hidden:
				self.assertNotIn(secret, text)
		self.assertNotIn("IDENTIFIED", " ".join(" ".join(args) for _prefix, args in server.calls))

	def test_trial_refuses_an_existing_site_config(self):
		server = CommandServer()
		path = isolation.plan(FIRST, 2).site_config
		server.host.make_private_dir(str(PurePosixPath(path).parent), "root")
		server.host.write_private_file(path, "root", b'{"encryption_key": "old"}')
		code, report, server = self.trial(server=server)
		self.assertEqual(code, 2)
		self.assertIsNone(report)
		self.assertEqual(server.host.entries[path][2], b'{"encryption_key": "old"}')
		self.assertFalse([args for _prefix, args in server.calls if args[0] in ("install", "useradd", "mariadb")])

	def assert_nothing_written(self, server):
		# Only the temporary 0600 option file may be written; it has no owner and is removed again.
		writes = [args for _prefix, args in server.calls if args[0] == "useradd" or "-o" in args]
		self.assertEqual((writes, server.db.statements, server.option_files), ([], [], {}))

	def test_failed_exists_check_keeps_site_config(self):
		"""Only exit 0 means "exists" and only exit 1 with empty stderr means "missing"."""
		for returncode, stderr in ((125, b"Error response from daemon: container is restarting"),
		                           (1, b"docker: error during connect"), (126, b"")):
			with self.subTest(returncode=returncode):
				server = CommandServer()
				path = isolation.plan(FIRST, 2).site_config
				server.host.make_private_dir(str(PurePosixPath(path).parent), "root")
				server.host.write_private_file(path, "root", b'{"encryption_key": "old"}')
				answer = server.__call__

				def flaky(prefix, args, content=None, answer=answer):
					if list(args[:2]) == ["test", "-e"]:
						server.calls.append((list(prefix), list(args)))
						return finished(returncode, b"", stderr)
					return answer(prefix, args, content)

				code, report, _server = self.trial(server=flaky)
				self.assertEqual((code, report), (2, None))
				self.assertEqual(server.host.entries[path][2], b'{"encryption_key": "old"}')
				self.assert_nothing_written(server)

	def test_shell_host_exists_accepts_only_zero_and_clean_one(self):
		host = isolation.ShellHost(BENCH)
		for (code, stderr), expected in (((0, b""), True), ((1, b""), False)):
			with patch.object(isolation, "run", lambda *_args, code=code, stderr=stderr: finished(code, b"", stderr)):
				self.assertIs(host.exists("/srv/tenants/x"), expected)
		for code, stderr in ((1, b"test: missing operand"), (125, b""), (2, b"")):
			with patch.object(isolation, "run", lambda *_args, code=code, stderr=stderr: finished(code, b"", stderr)), \
					self.subTest(code=code, stderr=stderr), self.assertRaises(RuntimeError):
				host.exists("/srv/tenants/x")

	def test_wrong_or_missing_admin_credential_writes_nothing(self):
		for admin in ("wrong-admin", ""):
			with self.subTest(admin=admin):
				code, report, server = self.trial(admin=admin)
				self.assertEqual((code, report), (2, None))
				self.assert_nothing_written(server)

	def test_second_tenant_conflict_stops_before_the_first_write(self):
		second = isolation.plan(SECOND, 2)
		for conflict in ("db_user", "database", "site_config"):
			with self.subTest(conflict=conflict):
				server = CommandServer()
				if conflict == "db_user":
					server.db.users[second.db_user] = "old-password"
				elif conflict == "database":
					server.db.databases.add(second.db_name)
				else:
					server.host.make_private_dir(second.site_dir, "root")
					server.host.write_private_file(second.site_config, "root", b"{}")
				code, report, server = self.trial(server=server)
				self.assertEqual((code, report), (2, None))
				self.assert_nothing_written(server)
				self.assertEqual(server.db.users.get(second.db_user, "old-password"), "old-password")

	def test_trial_accepts_only_tier_two(self):
		for tier in ("1", "3"):
			with self.subTest(tier=tier), self.assertRaises(SystemExit):
				self.trial("--tier", tier)

	def test_trial_refuses_ssh_empty_and_remote_targets(self):
		bad = ("", "ssh", "root@server.example.com", "tcp://10.0.0.5:2376", "fs-cc-p358-bench-1 sh",
		       "fs-other-bench-1", "server.example.com:2376")
		for name in bad:
			for role in ("bench", "database"):
				with self.subTest(name=name, role=role):
					code, report, server = self.trial(**{role: name})
					self.assertEqual(code, 2)
					self.assertEqual(server.calls, [])
		for option in (("--prefix", "ssh root@server"), ("--db-prefix", "ssh root@server"),
		               ("--db-host", "server.example.com")):
			with self.subTest(option=option), self.assertRaises(SystemExit):
				self.trial(*option)

	def test_trial_refuses_a_non_local_site(self):
		with redirect_stderr(io.StringIO()):
			self.assertEqual(isolation.main([
				"--first-site", "acme.example.com", "--second-site", SECOND, "--bench-container", BENCH,
				"--db-container", DATABASE, "--result", "unused.json"]), 2)


class TierRecord(unittest.TestCase):
	def test_plan_rejects_unknown_tier(self):
		for tier in (0, 4, "x"):
			with self.subTest(tier=tier), self.assertRaises(ValueError):
				isolation.plan(FIRST, tier)

	def test_blank_tier_is_tier_one(self):
		self.assertEqual(isolation.plan(FIRST, None).tier, 1)
		self.assertEqual(isolation.plan(FIRST, "").tier, 1)

	def test_site_field_names_the_requested_tier_and_defaults_to_tier_one(self):
		module = load_press_tier()
		self.assertEqual(module.TIER_FIELD, "ptr_requested_isolation_tier")
		field = next(f for f in module.SITE_FIELDS if f["fieldname"] == module.TIER_FIELD)
		self.assertEqual(field["label"], "Requested Isolation Tier")
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"].split("\n"), ["1", "2", "3"])
		self.assertEqual(field["default"], "1")
		self.assertIn("requested", field["description"])
		doc = SiteDoc(None)
		module.validate_site_tier(doc)
		self.assertEqual(doc.ptr_requested_isolation_tier, "1")

	def test_site_field_rejects_unknown_tier(self):
		module = load_press_tier(roles=["Press Ops Admin"])
		with self.assertRaises(ValueError):
			module.validate_site_tier(SiteDoc("4"))

	def test_only_an_operator_changes_the_tier(self):
		module = load_press_tier(roles=["Press Admin"])
		for doc in (SiteDoc("2"), SiteDoc("2", before="1"), SiteDoc("1", before="3")):
			with self.subTest(tier=doc.ptr_requested_isolation_tier), self.assertRaises(PermissionError):
				module.validate_site_tier(doc)
		# An unchanged tier and a new tier 1 site stay open to the customer flow.
		module.validate_site_tier(SiteDoc("2", before="2"))
		module.validate_site_tier(SiteDoc(""))
		operator = load_press_tier(roles=["Press Ops Admin"])
		changed = SiteDoc("2", before="1")
		operator.validate_site_tier(changed)
		self.assertEqual(changed.ptr_requested_isolation_tier, "2")

	def test_site_hooks_create_and_validate_the_field(self):
		hooks = (ROOT / "apps/press_tr/press_tr/hooks.py").read_text()
		self.assertEqual(hooks.count("press_tr.isolation_tier.sync_site_fields"), 2)
		self.assertIn('"press_tr.isolation_tier.validate_site_tier"', hooks)

	def test_documented_trial_result_is_recorded_or_marked_not_run(self):
		"""The document shows the real trial output, or says not_run and why. It never invents one."""
		text = (ROOT / "docs" / "tenant-isolation-tiers.md").read_text(encoding="utf-8")
		self.assertIn("## Deneme sonucu", text)
		section = text.split("## Deneme sonucu", 1)[1].split("\n## ", 1)[0]
		blocks = re.findall(r"```json\n(.*?)```", section, re.S)
		if blocks:
			report = json.loads(blocks[0])
			self.assertEqual(report["format"], isolation.REPORT_FORMAT)
			self.assertIn(report["status"], ("pass", "fail"))
			for line in ("Tarih:", "Sürümler:", "Colima", "MariaDB", "Docker"):
				self.assertIn(line, section)
		else:
			self.assertIn("`not_run`", section)
			self.assertRegex(section, r"Neden: \S")
			self.assertNotRegex(section, r'"status": "(pass|fail)"')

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


class SiteDoc(SimpleNamespace):
	"""A "Site" document. ``before`` is the saved tier; None means a new site."""

	def __init__(self, tier, before=None):
		super().__init__(ptr_requested_isolation_tier=tier)
		self._before = before

	def get_doc_before_save(self):
		return None if self._before is None else SimpleNamespace(ptr_requested_isolation_tier=self._before)


def load_press_tier(roles=()):
	frappe = ModuleType("frappe")
	frappe._ = lambda message, *args, **kwargs: message
	frappe.PermissionError = PermissionError
	frappe.session = SimpleNamespace(user="operator@example.test")
	frappe.get_roles = lambda user=None: list(roles)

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
