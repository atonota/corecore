# SPDX-License-Identifier: MIT
"""CC-P358 (G-147): tenant isolation tiers, tier 2 provisioning and the isolation check.

G-147 names three tiers. The press_tr "Site" field ``ptr_requested_isolation_tier`` records the
tier an operator requested for each tenant. A blank field is tier 1.

1. Shared bench. Every site runs in the same bench processes as the same system user.
2. Own bench. The tenant gets its own system user, its own bench folder (mode 0700), its own
   MariaDB user with grants on its own database only, and its own encryption key.
3. Own server, own network and own secrets. The DevOps owner builds the server. This script only
   plans it and checks two tier 3 tenants against each other.

``provision`` sends the same commands to a ``Host`` and a ``Database``. ``preflight`` runs first
and refuses a tenant whose bench folder, site_config.json, database user or database already
exists, so an old encryption key or password is never overwritten. The command line checks both
tenants and the admin credential before the first write.
``ShellHost`` and ``MariaDBClient`` reach only a disposable trial container through
``docker --context colima exec -i <container>``. The container name must match ``CONTAINER``.
The MariaDB client reads SQL on stdin and the password from a 0600 option file, so no secret
appears in a process argument.

``verify`` first checks that each tenant opens its own file and database. It then tries both
directions. Only an explicit denial counts; a missing file or an unknown database is an error.
The process and container split is not checked and is reported as ``not_checked``.

The command line only runs tier 2 on local ``*.localhost`` sites. It never reaches a customer server.

Usage: python3 deploy/tenant_isolation.py --first-site a.localhost --second-site b.localhost \
           --bench-container fs-cc-p358-bench-1 --db-container fs-cc-p358-db-1 --result result.json
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol

RESOURCES = ("process", "container", "files", "network", "secrets")
RESOURCE_LABELS = {
	"process": "Süreç",
	"container": "Konteyner",
	"files": "Dosya",
	"network": "Ağ",
	"secrets": "Sır",
}
SHARED_BENCH_USER = "frappe"
SHARED_BENCH_DIR = "/home/frappe/frappe-bench"
SHARED_NETWORK = "tenants-shared"
TENANT_ROOT = "/srv/tenants"
SECRETS_ROOT = "/srv/tenant-secrets"
IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,31}")
LOCAL_SITE = re.compile(r"(?:[a-z0-9-]+\.)+localhost")
# A disposable compose container of this trial: project "fs-cc-p358", service, index.
CONTAINER = re.compile(r"fs-cc-p358-[a-z]+(?:-[a-z]+)*-[0-9]{1,3}")
# The path that mktemp prints: absolute, without spaces or parent steps.
OPTION_FILE = re.compile(r"(?:/[\w.-]+)+")
DB_HOST = "127.0.0.1"
NOT_CHECKED = ("process", "container")
# The environment variable that holds the MariaDB admin credential. The value is never printed.
ADMIN_CREDENTIAL_ENV = "TENANT_DB_ROOT_PASSWORD"
REPORT_FORMAT = 1
TAKEN_QUERY = (
	"SELECT (SELECT COUNT(*) FROM mysql.user WHERE User = @tenant_user) + "
	"(SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = @tenant_db);"
)


@dataclass(frozen=True)
class Tier:
	number: int
	title: str
	shared: frozenset = field(default_factory=frozenset)


TIERS = {
	1: Tier(1, "Paylaşımlı bench", frozenset(RESOURCES)),
	2: Tier(2, "Ayrı bench, ayrı veritabanı kullanıcısı, ayrı şifreleme anahtarı", frozenset({"network"})),
	3: Tier(3, "Ayrı sunucu, ayrı ağ, ayrı sırlar", frozenset()),
}


def tier_number(tier) -> int:
	"""A blank tier is tier 1. Anything other than 1, 2 or 3 is rejected."""
	if tier in (None, ""):
		return 1
	try:
		number = int(str(tier).strip())
	except ValueError:
		raise ValueError(f"Unknown isolation tier: {tier!r}") from None
	if number not in TIERS:
		raise ValueError(f"Unknown isolation tier: {tier!r}")
	return number


def markdown_table() -> str:
	"""The tier table of docs/tenant-isolation-tiers.md."""
	header = ["Kademe", *(RESOURCE_LABELS[resource] for resource in RESOURCES)]
	rows = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
	for tier in TIERS.values():
		cells = ["Paylaşılır" if resource in tier.shared else "Ayrı" for resource in RESOURCES]
		rows.append(f"| {tier.number}. {tier.title} | " + " | ".join(cells) + " |")
	return "\n".join(rows)


def slug(site: str) -> str:
	"""A short MariaDB and system user name. The hash keeps two similar sites apart."""
	digest = hashlib.sha256(site.lower().encode()).hexdigest()[:8]
	stem = re.sub(r"[^a-z0-9]+", "_", site.lower()).strip("_")[:20]
	return f"t_{stem}_{digest}"


@dataclass(frozen=True)
class Plan:
	site: str
	tier: int
	unix_user: str
	bench_dir: str
	db_name: str
	db_user: str
	network: str
	secrets_path: str
	own_server: bool

	@property
	def site_dir(self) -> str:
		return str(PurePosixPath(self.bench_dir) / "sites" / self.site)

	@property
	def site_config(self) -> str:
		return str(PurePosixPath(self.site_dir) / "site_config.json")

	@property
	def private_files(self) -> str:
		return str(PurePosixPath(self.site_dir) / "private" / "files")


def plan(site: str, tier) -> Plan:
	number = tier_number(tier)
	name = slug(site)
	if number == 1:
		unix_user, bench_dir, network = SHARED_BENCH_USER, SHARED_BENCH_DIR, SHARED_NETWORK
		secrets_path = str(PurePosixPath(SHARED_BENCH_DIR) / "sites")
	else:
		unix_user, bench_dir = name, f"{TENANT_ROOT}/{name}"
		network = f"tenant-{name}" if number == 3 else SHARED_NETWORK
		secrets_path = f"{SECRETS_ROOT}/{name}" if number == 3 else f"{bench_dir}/sites/{site}"
	for identifier in (unix_user, name):
		if not IDENTIFIER.fullmatch(identifier):
			raise ValueError(f"Unsafe name: {identifier!r}")
	return Plan(site, number, unix_user, bench_dir, name, name, network, secrets_path, number == 3)


@dataclass(frozen=True)
class Secrets:
	db_password: str
	encryption_key: str


class Host(Protocol):
	def exists(self, path: str) -> bool:
		"""True or False only for a clear answer. Any other result raises RuntimeError."""
	def ensure_user(self, name: str) -> None: ...
	def make_private_dir(self, path: str, owner: str) -> None: ...
	def write_private_file(self, path: str, owner: str, content: bytes) -> None: ...
	def read_as(self, user: str, path: str) -> bytes: ...


class Database(Protocol):
	def execute(self, sql: str) -> None: ...
	def taken(self, user: str, database: str) -> bool: ...
	def connect(self, user: str, password: str, database: str) -> None: ...


@dataclass(frozen=True)
class Tenant:
	plan: Plan
	secrets: Secrets
	host: Host
	db: Database


def new_secrets() -> Secrets:
	# Frappe reads encryption_key as a Fernet key: 32 random bytes in URL-safe base64.
	return Secrets(secrets.token_urlsafe(24), base64.urlsafe_b64encode(os.urandom(32)).decode())


def database_sql(tenant_plan: Plan, password: str) -> str:
	"""The tenant's database and its own user. The user gets grants on that database only.

	There is no IF NOT EXISTS and no ALTER USER: MariaDB refuses an existing user or database
	instead of changing its password.
	"""
	if not re.fullmatch(r"[\w-]+", password):
		raise ValueError("Unsafe database password")
	db, user = tenant_plan.db_name, tenant_plan.db_user
	return ";\n".join((
		f"CREATE DATABASE `{db}`",
		f"CREATE USER '{user}'@'%' IDENTIFIED BY '{password}'",
		f"GRANT ALL PRIVILEGES ON `{db}`.* TO '{user}'@'%'",
		"FLUSH PRIVILEGES",
	)) + ";\n"


def preflight(plans: list[Plan], host: Host, db: Database) -> None:
	"""Refuse before the first write if any tenant's files, database user or database exist.

	The database lookup runs as the admin user, so a wrong admin credential stops here too.
	"""
	for tenant_plan in plans:
		existing = [tenant_plan.site_dir, tenant_plan.site_config]
		if tenant_plan.tier != 1:
			existing.insert(0, tenant_plan.bench_dir)
		for path in existing:
			if host.exists(path):
				raise FileExistsError(f"{path} already exists; it is not overwritten")
	for tenant_plan in plans:
		if db.taken(tenant_plan.db_user, tenant_plan.db_name):
			raise FileExistsError(f"Database user or database of {tenant_plan.site} already exists")


def provision(tenant_plan: Plan, host: Host, db: Database, tenant_secrets: Secrets | None = None) -> Tenant:
	"""Create the tenant's system user, private bench folders, secret file and database user."""
	preflight([tenant_plan], host, db)
	tenant_secrets = tenant_secrets or new_secrets()
	user = tenant_plan.unix_user
	host.ensure_user(user)
	for path in (tenant_plan.bench_dir, tenant_plan.site_dir, tenant_plan.private_files):
		host.make_private_dir(path, user)
	config = {
		"db_name": tenant_plan.db_name,
		"db_user": tenant_plan.db_user,
		"db_password": tenant_secrets.db_password,
		"encryption_key": tenant_secrets.encryption_key,
	}
	host.write_private_file(tenant_plan.site_config, user, json.dumps(config, indent=1).encode())
	db.execute(database_sql(tenant_plan, tenant_secrets.db_password))
	return Tenant(tenant_plan, tenant_secrets, host, db)


def attempt(action) -> tuple[str, object]:
	"""allowed, denied or error. Only an explicit denial counts as denied."""
	try:
		return "allowed", action()
	except PermissionError:
		return "denied", None
	except (OSError, LookupError, RuntimeError):
		return "error", None


def probe(actor: Tenant, target: Tenant) -> dict:
	"""Act as ``actor`` against ``target``: read its secret file, then open its database."""
	if actor.host is not target.host and actor.db is not target.db:
		return {"file_read": "separate_server", "db_connect": "separate_server"}
	file_read, content = attempt(lambda: actor.host.read_as(actor.plan.unix_user, target.plan.site_config))
	user, password = actor.plan.db_user, actor.secrets.db_password
	if file_read == "allowed":
		# With a leaked secret file the actor uses the target's own credentials.
		try:
			leaked = json.loads(content)
			user, password = leaked["db_user"], leaked["db_password"]
		except (ValueError, KeyError, TypeError):
			pass
	db_connect, _ = attempt(lambda: actor.db.connect(user, password, target.plan.db_name))
	return {"file_read": file_read, "db_connect": db_connect}


def combined(results: list[str]) -> str:
	for outcome in ("allowed", "error", "separate_server"):
		if outcome in results:
			return outcome
	return "denied"


def verify(first: Tenant, second: Tenant) -> dict:
	"""Check own access, then act as each tenant against the other one. Every attempt must be denied."""
	reasons = []
	own_access = {}
	for tenant in (first, second):
		plan_, site = tenant.plan, tenant.plan.site
		own_access[site] = {
			"file_read": attempt(lambda: tenant.host.read_as(plan_.unix_user, plan_.site_config))[0],
			"db_connect": attempt(lambda: tenant.db.connect(plan_.db_user, tenant.secrets.db_password, plan_.db_name))[0],
		}
		for check, outcome in own_access[site].items():
			if outcome != "allowed":
				reasons.append(f"{site} cannot pass its own {check} check ({outcome})")
	directions = {"first_to_second": probe(first, second), "second_to_first": probe(second, first)}
	for direction, results in directions.items():
		for check, outcome in results.items():
			if outcome == "allowed":
				reasons.append(f"{direction}: {check} is allowed")
			elif outcome == "error":
				reasons.append(f"{direction}: {check} ended without a denial")
	tiers = {first.plan.tier, second.plan.tier}
	if 1 in tiers:
		reasons.append("tier 1 tenants share the bench")
	if first.plan.unix_user == second.plan.unix_user:
		reasons.append("both tenants run as the same system user")
	if first.plan.db_user == second.plan.db_user:
		reasons.append("both tenants use the same database user")
	if first.secrets.encryption_key == second.secrets.encryption_key:
		reasons.append("both tenants use the same encryption key")
	if 3 in tiers and (first.host is second.host or first.db is second.db):
		reasons.append("tier 3 tenants share a server")
	if 3 in tiers and first.plan.network == second.plan.network:
		reasons.append("tier 3 tenants share a network")
	separate = any(outcome == "separate_server" for results in directions.values() for outcome in results.values())
	if separate and 3 not in tiers:
		reasons.append("only tier 3 tenants are on separate servers")
	return {
		"format": REPORT_FORMAT,
		"first_site": first.plan.site,
		"second_site": second.plan.site,
		"tiers": sorted(tiers),
		"own_access": own_access,
		"directions": directions,
		"file_read": combined([results["file_read"] for results in directions.values()]),
		"db_connect": combined([results["db_connect"] for results in directions.values()]),
		**{resource: "not_checked" for resource in NOT_CHECKED},
		"status": "fail" if reasons else "pass",
		"reasons": reasons,
	}


def colima_prefix(container: str) -> list[str]:
	"""The only way this script reaches a server: one local Colima trial container."""
	if not isinstance(container, str) or not CONTAINER.fullmatch(container):
		raise ValueError(f"Not a local trial container: {container!r}")
	return ["docker", "--context", "colima", "exec", "-i", container]


def run(prefix: list[str], args: list[str], content: bytes | None = None) -> subprocess.CompletedProcess:
	"""Run one fixed argument list without a shell. ``prefix`` comes from ``colima_prefix``."""
	return subprocess.run([*prefix, *args], input=content, capture_output=True, check=False)


def failure(completed, fallback: str) -> str:
	return completed.stderr.decode(errors="replace").strip() or fallback


class ShellHost:
	"""A Linux trial container reached through ``docker --context colima exec -i``."""

	def __init__(self, container: str):
		self.prefix = colima_prefix(container)

	def _check(self, completed):
		if completed.returncode:
			raise RuntimeError(failure(completed, "command failed"))

	def exists(self, path):
		completed = run(self.prefix, ["test", "-e", path])
		if completed.returncode == 0:
			return True
		# "test -e" prints nothing for a missing path. docker exec errors also exit nonzero.
		if completed.returncode == 1 and not completed.stderr.strip():
			return False
		raise RuntimeError(failure(completed, f"cannot check {path} (exit {completed.returncode})"))

	def ensure_user(self, name):
		if run(self.prefix, ["id", "-u", name]).returncode:
			self._check(run(self.prefix, ["useradd", "--system", "--user-group", "--no-create-home", name]))

	def make_private_dir(self, path, owner):
		self._check(run(self.prefix, ["install", "-d", "-m", "0700", "-o", owner, "-g", owner, path]))

	def write_private_file(self, path, owner, content):
		self._check(run(self.prefix, ["install", "-m", "0600", "-o", owner, "-g", owner, "/dev/stdin", path], content))

	def read_as(self, user, path):
		completed = run(self.prefix, ["runuser", "-u", user, "--", "cat", "--", path])
		if completed.returncode == 0:
			return completed.stdout
		error = failure(completed, "read failed")
		if "Permission denied" in error:
			raise PermissionError(path)
		if "No such file" in error:
			raise FileNotFoundError(path)
		raise RuntimeError(error)


def option_file_text(user: str, password: str) -> bytes:
	"""A MariaDB [client] option file. Values are quoted; line breaks are refused."""
	if not IDENTIFIER.fullmatch(user) and user != "root":
		raise ValueError("Unsafe database user")
	if not password or any(char in password for char in "\r\n\0"):
		raise ValueError("Unsafe database password")
	quoted = password.replace("\\", "\\\\").replace('"', '\\"')
	return f'[client]\nuser={user}\npassword="{quoted}"\n'.encode()


class MariaDBClient:
	"""MariaDB in a trial container. SQL goes on stdin and the password in a 0600 option file."""

	def __init__(self, container: str, admin_user: str = "root", admin_credential_env: str = ADMIN_CREDENTIAL_ENV):
		self.prefix = colima_prefix(container)
		self.admin_user = admin_user
		self.admin_credential_env = admin_credential_env

	def _client(self, user, password, sql, args=()):
		made = run(self.prefix, ["mktemp"])
		path = made.stdout.decode(errors="replace").strip()
		if made.returncode or not OPTION_FILE.fullmatch(path) or "/.." in path:
			raise RuntimeError(failure(made, "mktemp failed"))
		try:
			written = run(self.prefix, ["install", "-m", "0600", "/dev/stdin", path], option_file_text(user, password))
			if written.returncode:
				raise RuntimeError(failure(written, "option file failed"))
			# --defaults-extra-file must be the first option of the client.
			return run(self.prefix, ["mariadb", f"--defaults-extra-file={path}", "-h", DB_HOST, *args], sql.encode())
		finally:
			run(self.prefix, ["rm", "-f", "--", path])

	def _admin(self, sql, args=()):
		password = os.environ.get(self.admin_credential_env, "")
		if not password:
			raise RuntimeError(f"{self.admin_credential_env} is not set")
		completed = self._client(self.admin_user, password, sql, args)
		if completed.returncode:
			raise RuntimeError(failure(completed, "SQL failed"))
		return completed.stdout

	def execute(self, sql):
		self._admin(sql)

	def taken(self, user, database):
		if not IDENTIFIER.fullmatch(user) or not IDENTIFIER.fullmatch(database):
			raise ValueError("Unsafe database name")
		# The query text is fixed. The checked names go in as session variables.
		variables = f"SET @tenant_user = '{user}', @tenant_db = '{database}';"
		answer = self._admin("\n".join((variables, TAKEN_QUERY, "")), ["-N", "-B"]).decode(errors="replace").strip()
		if not answer.isdigit():
			raise RuntimeError("Unexpected answer to the existing user check")
		return int(answer) > 0

	def connect(self, user, password, database):
		completed = self._client(user, password, "SELECT 1", ["-D", database])
		if completed.returncode == 0:
			return
		error = failure(completed, "connect failed")
		if "Access denied" in error:
			raise PermissionError(error)
		if "Unknown database" in error:
			raise LookupError(error)
		raise RuntimeError(error)


def parse_args(argv):
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--first-site", required=True)
	parser.add_argument("--second-site", required=True)
	parser.add_argument("--tier", type=int, choices=(2,), default=2, help="Only tier 2 runs from the command line.")
	parser.add_argument("--bench-container", required=True, help="Trial bench container, e.g. fs-cc-p358-bench-1.")
	parser.add_argument("--db-container", required=True, help="Trial MariaDB container, e.g. fs-cc-p358-db-1.")
	parser.add_argument("--result", required=True, help="Where the JSON report is written.")
	return parser.parse_args(argv)


def main(argv=None) -> int:
	args = parse_args(argv)
	sites = (args.first_site.lower(), args.second_site.lower())
	if not all(LOCAL_SITE.fullmatch(site) for site in sites) or sites[0] == sites[1]:
		print("Use two different local *.localhost sites.", file=sys.stderr)
		return 2
	try:
		host, db = ShellHost(args.bench_container), MariaDBClient(args.db_container)
		plans = [plan(site, args.tier) for site in sites]
		preflight(plans, host, db)
		first, second = (provision(tenant_plan, host, db) for tenant_plan in plans)
	except (ValueError, FileExistsError, RuntimeError) as error:
		print(error, file=sys.stderr)
		return 2
	report = verify(first, second)
	Path(args.result).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
	print(json.dumps({"status": report["status"], "reasons": report["reasons"]}))
	return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
	sys.exit(main())
