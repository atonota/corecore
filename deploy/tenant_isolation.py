# SPDX-License-Identifier: MIT
"""CC-P358 (G-147): tenant isolation tiers, tier 2 provisioning and the isolation check.

G-147 names three tiers. The press_tr "Site" field ``ptr_isolation_tier`` records the tier of each
tenant. A blank field is tier 1.

1. Shared bench. Every site runs in the same bench processes as the same system user.
2. Own bench. The tenant gets its own system user, its own bench folder (mode 0700), its own
   MariaDB user with grants on its own database only, and its own encryption key.
3. Own server, own network and own secrets. The DevOps owner builds the server. This script only
   plans it and checks two tier 3 tenants against each other.

``provision`` sends the same commands to a ``Host`` and a ``Database``. ``ShellHost`` and
``MariaDBClient`` reach a real server through an optional command prefix, for example
``docker --context colima exec -i <container>``. ``verify`` then acts as the first tenant: it
tries to read the second tenant's secret file and to open the second tenant's database.

The command line only accepts local ``*.localhost`` sites. It never reaches a customer server.

Usage: python3 deploy/tenant_isolation.py --first-site a.localhost --second-site b.localhost \
           --tier 2 --prefix "docker --context colima exec -i fs-cc-p358-bench-1" \
           --db-prefix "docker --context colima exec -i fs-cc-p358-db-1" --result result.json
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shlex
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
# The environment variable that holds the MariaDB admin credential. The value is never printed.
ADMIN_CREDENTIAL_ENV = "TENANT_DB_ROOT_PASSWORD"
REPORT_FORMAT = 1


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
	def ensure_user(self, name: str) -> None: ...
	def make_private_dir(self, path: str, owner: str) -> None: ...
	def write_private_file(self, path: str, owner: str, content: bytes) -> None: ...
	def read_as(self, user: str, path: str) -> bytes: ...


class Database(Protocol):
	def execute(self, sql: str) -> None: ...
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
	"""The tenant's database and its own user. The user gets grants on that database only."""
	if not re.fullmatch(r"[\w-]+", password):
		raise ValueError("Unsafe database password")
	db, user = tenant_plan.db_name, tenant_plan.db_user
	return "; ".join((
		f"CREATE DATABASE IF NOT EXISTS `{db}`",
		f"CREATE USER IF NOT EXISTS '{user}'@'%' IDENTIFIED BY '{password}'",
		f"ALTER USER '{user}'@'%' IDENTIFIED BY '{password}'",
		f"GRANT ALL PRIVILEGES ON `{db}`.* TO '{user}'@'%'",
		"FLUSH PRIVILEGES",
	))


def provision(tenant_plan: Plan, host: Host, db: Database, tenant_secrets: Secrets | None = None) -> Tenant:
	"""Create the tenant's system user, private bench folders, secret file and database user."""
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


def verify(first: Tenant, second: Tenant) -> dict:
	"""Act as the first tenant against the second one. Both attempts must be denied."""
	reasons = []
	leaked = None
	try:
		leaked = json.loads(first.host.read_as(first.plan.unix_user, second.plan.site_config))
		file_read = "allowed"
	except (PermissionError, FileNotFoundError):
		file_read = "denied"
	# With a leaked secret file the first tenant uses the second tenant's own password.
	user, password = (
		(leaked["db_user"], leaked["db_password"]) if leaked
		else (first.plan.db_user, first.secrets.db_password)
	)
	try:
		first.db.connect(user, password, second.plan.db_name)
		db_connect = "allowed"
	except PermissionError:
		db_connect = "denied"
	if file_read == "allowed":
		reasons.append("the first tenant reads the second tenant's secret file")
	if db_connect == "allowed":
		reasons.append("the first tenant opens the second tenant's database")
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
	return {
		"format": REPORT_FORMAT,
		"first_site": first.plan.site,
		"second_site": second.plan.site,
		"tiers": sorted(tiers),
		"file_read": file_read,
		"db_connect": db_connect,
		"status": "fail" if reasons else "pass",
		"reasons": reasons,
	}


def run(prefix: list[str], args: list[str], content: bytes | None = None) -> subprocess.CompletedProcess:
	"""Run one fixed argument list without a shell. Only ``prefix`` comes from the operator."""
	return subprocess.run([*prefix, *args], input=content, capture_output=True, check=False)


class ShellHost:
	"""A Linux server, reached directly or through ``prefix`` (for example ``docker exec -i``)."""

	def __init__(self, prefix: list[str] | None = None):
		self.prefix = prefix or []

	def _check(self, completed):
		if completed.returncode:
			raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "command failed")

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
		error = completed.stderr.decode(errors="replace")
		if "Permission denied" in error:
			raise PermissionError(path)
		if "No such file" in error:
			raise FileNotFoundError(path)
		raise RuntimeError(error.strip() or "read failed")


class MariaDBClient:
	"""A MariaDB server reached with the ``mariadb`` client. Passwords travel in MYSQL_PWD."""

	def __init__(self, prefix: list[str] | None = None, host: str = "127.0.0.1",
	             admin_user: str = "root", admin_credential_env: str = ADMIN_CREDENTIAL_ENV):
		self.prefix = prefix or []
		self.host = host
		self.admin_user = admin_user
		self.admin_credential_env = admin_credential_env

	def _client(self, user, password, args):
		# docker exec passes only named variables, so MYSQL_PWD goes through "env".
		command = ["env", f"MYSQL_PWD={password}", "mariadb", "-h", self.host, "-u", user, *args]
		return run(self.prefix, command)

	def execute(self, sql):
		password = os.environ.get(self.admin_credential_env, "")
		completed = self._client(self.admin_user, password, ["-e", sql])
		if completed.returncode:
			raise RuntimeError(completed.stderr.decode(errors="replace").strip() or "SQL failed")

	def connect(self, user, password, database):
		completed = self._client(user, password, ["-D", database, "-e", "SELECT 1"])
		if completed.returncode == 0:
			return
		error = completed.stderr.decode(errors="replace")
		if "Access denied" in error or "Unknown database" in error:
			raise PermissionError(error.strip())
		raise RuntimeError(error.strip() or "connect failed")


def parse_args(argv):
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--first-site", required=True)
	parser.add_argument("--second-site", required=True)
	parser.add_argument("--tier", type=int, choices=sorted(TIERS), default=2)
	parser.add_argument("--prefix", default="", help="Command prefix that reaches the bench server.")
	parser.add_argument("--db-prefix", default="", help="Command prefix that reaches the MariaDB client.")
	parser.add_argument("--db-host", default="127.0.0.1")
	parser.add_argument("--result", required=True, help="Where the JSON report is written.")
	return parser.parse_args(argv)


def main(argv=None) -> int:
	args = parse_args(argv)
	sites = (args.first_site.lower(), args.second_site.lower())
	if not all(LOCAL_SITE.fullmatch(site) for site in sites) or sites[0] == sites[1]:
		print("Use two different local *.localhost sites.", file=sys.stderr)
		return 2
	if args.tier == 3:
		print("A tier 3 server is built by the DevOps owner. This script does not create it.", file=sys.stderr)
		return 2
	host = ShellHost(shlex.split(args.prefix))
	db = MariaDBClient(shlex.split(args.db_prefix), args.db_host)
	first, second = (provision(plan(site, args.tier), host, db) for site in sites)
	report = verify(first, second)
	Path(args.result).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
	print(json.dumps({"status": report["status"], "reasons": report["reasons"]}))
	return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
	sys.exit(main())
