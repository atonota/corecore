# SPDX-License-Identifier: MIT
"""TEN-12: a restore from the backup target keeps two companies isolated.

Expected behaviour comes from task TEN-12:

- TEN-12-A: the backup of company A cannot change a record of company B. A System Manager of
  company B asks for A's backup key from the shared backup target. The request is refused before
  the target is read, and nothing is written into B's backup folder.
- TEN-12-B: the permitted operation of the same company succeeds. A System Manager of company A
  gets A's own backup back into A's backup folder with the same bytes. A member of A without the
  System Manager role is refused, and nothing is written.

The tests call the product functions `backup_target.copy_backup_files` and
`backup_target.fetch_backup_files`. Each company is its own isolated `ten-12` sample site in a
temporary sites folder. Both sites name the same sample backup target, so one store holds the keys
of both companies. Frappe is a small local stand-in, so the tests run with plain `unittest`.
No server, object store or customer data is used.
"""

import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SITE_A = "ten-12-a.example.test"
SITE_B = "ten-12-b.example.test"
BACKEND = "ten_12_backup"
BACKEND_PATH = "ten_12.SampleBackupStore"
MANAGER = "System Manager"
PRODUCT_MODULES = ("platform_core.backup_target", "platform_core.data_region", "platform_core.file_storage")


class StandInPermissionError(Exception):
	"""Raised like `frappe.PermissionError`."""


class StandInValidationError(Exception):
	"""Raised like `frappe.ValidationError`."""


def _stand_in_frappe(sites_path: str, users: dict[str, list[str]], backends: dict[str, type]):
	"""The few Frappe 16 members the product code uses, for one request at a time."""
	local = types.SimpleNamespace()

	def throw(message, exc=StandInValidationError, **kwargs):
		raise exc(message)

	def get_roles(user=None):
		return list(users.get(user or local.session.user, []))

	def only_for(roles, message=False):
		# Frappe 16 frappe/__init__.py only_for: Administrator passes, another user needs one role.
		if local.session.user == "Administrator":
			return
		roles = (roles,) if isinstance(roles, str) else roles
		if set(roles).isdisjoint(get_roles()):
			raise StandInPermissionError("Not permitted")

	def get_hooks(name):
		return {BACKEND: [BACKEND_PATH]} if name == "backup_target_backends" else {}

	def open_request(site: str, user: str) -> None:
		local.site = site
		local.site_path = os.path.join(sites_path, site)
		local.session = types.SimpleNamespace(user=user)

	return types.SimpleNamespace(
		utils=types.SimpleNamespace(cint=lambda number: int(number or 0)),
		ValidationError=StandInValidationError,
		PermissionError=StandInPermissionError,
		_=lambda text, *args, **kwargs: text,
		local=local,
		throw=throw,
		whitelist=lambda **kwargs: lambda function: function,
		get_roles=get_roles,
		only_for=only_for,
		get_hooks=get_hooks,
		get_attr=lambda path: backends[path],
		get_site_path=lambda *parts: os.path.join(local.site_path, *parts),
		open_request=open_request,
	)


class SampleBackupStore:
	"""Local stand-in for one object store that both companies name. No network call.

	The class is made a subclass of the product `BackupTarget` when the product module is loaded.
	"""

	objects: dict[str, bytes] = {}
	reads: list[str] = []

	@property
	def region(self):
		return self.settings.get("region")

	def check(self) -> None:
		return None

	def put(self, key: str, path: str) -> None:
		with open(path, "rb") as stream:
			self.objects[key] = stream.read()

	def get(self, key: str, path: str) -> None:
		self.reads.append(key)
		with open(path, "xb") as stream:
			stream.write(self.objects[key])


class RestoreIsolationTest(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory(prefix="ten-12-")
		self.addCleanup(folder.cleanup)
		self.sites_path = folder.name
		for site in (SITE_A, SITE_B):
			os.makedirs(os.path.join(self.sites_path, site, "private", "backups"))
			settings = {"data_region": "tr", "backup_target": {"backend": BACKEND, "region": "tr"}}
			with open(os.path.join(self.sites_path, site, "site_config.json"), "w", encoding="utf-8") as stream:
				json.dump(settings, stream)
		backends = {}
		self.frappe = _stand_in_frappe(
			self.sites_path,
			{
				f"manager@{SITE_A}": [MANAGER],
				f"clerk@{SITE_A}": ["Accounts User"],
				f"manager@{SITE_B}": [MANAGER],
			},
			backends,
		)
		modules = patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": self.frappe.utils})
		modules.start()
		self.addCleanup(modules.stop)
		# The product modules are loaded again against this stand-in. `from platform_core import x`
		# reads the package attribute first, so the attribute goes too.
		package = sys.modules["platform_core"]
		for name in PRODUCT_MODULES:
			sys.modules.pop(name, None)
			attribute = name.rpartition(".")[2]
			if hasattr(package, attribute):
				self.addCleanup(setattr, package, attribute, getattr(package, attribute))
				delattr(package, attribute)
		from platform_core import backup_target

		self.backup_target = backup_target
		backends[BACKEND_PATH] = type("SampleBackupStore", (SampleBackupStore, backup_target.BackupTarget), {})
		SampleBackupStore.objects = {}
		SampleBackupStore.reads = []

	def backups(self, site: str) -> dict[str, bytes]:
		folder = os.path.join(self.sites_path, site, "private", "backups")
		files = {}
		for name in sorted(os.listdir(folder)):
			with open(os.path.join(folder, name), "rb") as stream:
				files[name] = stream.read()
		return files

	def copy_backup_of_site(self, site: str, content: bytes) -> tuple[str, str]:
		"""Frappe wrote a backup file of `site`. Its manager copies it to the backup target."""
		name = f"20261229_000000-{site.replace('.', '_')}-database.sql.gz"
		path = os.path.join(self.sites_path, site, "private", "backups", name)
		with open(path, "wb") as stream:
			stream.write(content)
		self.frappe.open_request(site, f"manager@{site}")
		(key,) = self.backup_target.copy_backup_files([path])
		return key, path

	def test_ten_12_a_backup_of_company_a_cannot_change_company_b(self):
		key_a, _path = self.copy_backup_of_site(SITE_A, b"company A records")
		key_b, _path = self.copy_backup_of_site(SITE_B, b"company B records")
		self.assertEqual(key_a.split("/")[0], SITE_A)
		before = self.backups(SITE_B)

		self.frappe.open_request(SITE_B, f"manager@{SITE_B}")
		foreign_keys = (
			key_a,
			f"{SITE_B}/../{key_a}",
			f"{SITE_B}/{SITE_A}/{key_a.split('/')[-1]}",
			f"/{key_a}",
		)
		for key in foreign_keys:
			with self.subTest(key=key), self.assertRaises(StandInPermissionError):
				self.backup_target.fetch_backup_files([key])
		# A list that also names B's own key is refused as a whole.
		with self.assertRaises(StandInPermissionError):
			self.backup_target.fetch_backup_files([key_b, key_a])

		self.assertEqual(SampleBackupStore.reads, [])
		self.assertEqual(self.backups(SITE_B), before)
		self.assertEqual(SampleBackupStore.objects[key_b], b"company B records")

	def test_ten_12_b_company_a_restores_its_own_backup_file(self):
		key_a, path = self.copy_backup_of_site(SITE_A, b"company A records")
		os.remove(path)

		self.frappe.open_request(SITE_A, f"clerk@{SITE_A}")
		with self.assertRaises(StandInPermissionError):
			self.backup_target.fetch_backup_files([key_a])
		self.assertEqual(self.backups(SITE_A), {})
		self.assertEqual(SampleBackupStore.reads, [])

		self.frappe.open_request(SITE_A, f"manager@{SITE_A}")
		self.assertEqual(self.backup_target.fetch_backup_files([key_a]), [os.path.realpath(path)])
		self.assertEqual(self.backups(SITE_A), {os.path.basename(path): b"company A records"})
		self.assertEqual(self.backups(SITE_B), {})

		# A backup file that is already in the folder is never replaced.
		with self.assertRaises(StandInValidationError):
			self.backup_target.fetch_backup_files([key_a])
		self.assertEqual(SampleBackupStore.reads, [key_a])

	def test_a_broken_transfer_leaves_no_file_and_can_run_again(self):
		key_a, path = self.copy_backup_of_site(SITE_A, b"company A records")
		os.remove(path)
		second = f"{SITE_A}/second.sql.gz"

		def broken(_store, key, target_path):
			with open(target_path, "xb") as stream:
				stream.write(b"part")
			if key == second:
				raise ConnectionError("the target closed the connection")

		self.frappe.open_request(SITE_A, f"manager@{SITE_A}")
		with patch.object(SampleBackupStore, "get", broken), self.assertRaises(ConnectionError):
			self.backup_target.fetch_backup_files([key_a, second])
		self.assertEqual(self.backups(SITE_A), {})
		self.assertEqual(self.backup_target.fetch_backup_files([key_a]), [os.path.realpath(path)])
		self.assertEqual(self.backups(SITE_A), {os.path.basename(path): b"company A records"})

	def test_a_file_that_appears_during_the_transfer_is_kept(self):
		key_a, path = self.copy_backup_of_site(SITE_A, b"company A records")
		os.remove(path)
		fetch = SampleBackupStore.get

		def slow(store, key, target_path):
			fetch(store, key, target_path)
			with open(path, "wb") as stream:
				stream.write(b"newer backup")

		self.frappe.open_request(SITE_A, f"manager@{SITE_A}")
		with patch.object(SampleBackupStore, "get", slow), self.assertRaises(FileExistsError):
			self.backup_target.fetch_backup_files([key_a])
		self.assertEqual(self.backups(SITE_A), {os.path.basename(path): b"newer backup"})


if __name__ == "__main__":
	unittest.main()
