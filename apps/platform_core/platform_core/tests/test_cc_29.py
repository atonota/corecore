# SPDX-License-Identifier: MIT
"""CC-29: put an organization's records and attachments into one delivery package.

Expected behaviour comes from task CC-29:

- Records and attachments are selected by the organization id.
- The package carries a content list and the record counts.
- CC-29-A: the record and file counts of the package equal the source. The package holds every
  record and every attachment of the requested organization, and nothing else.
- CC-29-B: organizations A and B have a file with the same name and a different content. The A
  package holds neither the B file nor its file data.
- Out of scope guardrails: no download link and no `File` record is created.

Each company has its own Frappe site (CC-22). The test builds two sites in memory, A and B. Each
site has its own records, its own `File` rows and its own file folder on disk. Both folders hold
`contract.txt`. The test calls the product entry point
`platform_core.api.collection.organization_package` on the A site.

Frappe is not installed here. A small stand-in supplies only the framework boundary: site config,
`frappe.get_all`, the File document's `get_content`, the session and the response object. The
product keeps its real package builder and its real site source.
"""

import datetime
import decimal
import hashlib
import importlib
import io
import json
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP = "cc29_notes"
MODULE = "CC29 Notes"
NOTE = "CC29 Note"
LINE = "CC29 Note Line"
OTHER = "CC29 Unrelated"
SAME_NAME = "contract.txt"
ENDPOINT = "platform_core.api.collection"
# Modules that bind `frappe` on import. Each request loads them again for its own site.
SITE_BOUND = (ENDPOINT, "platform_core.sdk.delivery", "platform_core.identity.site_membership")


class _Row(dict):
	def __getattr__(self, name):
		return self.get(name)


def _matches(row, filters):
	for field, wanted in (filters or {}).items():
		stored = row.get(field)
		if isinstance(wanted, tuple) and wanted[0] == "in":
			if stored not in wanted[1]:
				return False
		elif stored != wanted:
			return False
	return True


class _Site:
	"""One company's site: config, tables and file folder. Nothing is shared between two sites."""

	def __init__(self, root: Path, organization: str, notes: dict, files: list):
		self.organization = organization
		self.folder = root / organization / "private" / "files"
		self.folder.mkdir(parents=True)
		self.conf = {"keycloak_organization_id": organization, "sdk_enabled_apps": [APP]}
		self.tables = {
			"Module Def": [_Row(name=MODULE, app_name=APP), _Row(name="Core", app_name="frappe")],
			"DocType": [
				_Row(name=NOTE, module=MODULE, istable=0, issingle=0, is_virtual=0),
				_Row(name=LINE, module=MODULE, istable=1, issingle=0, is_virtual=0),
				_Row(name="CC29 Settings", module=MODULE, istable=0, issingle=1, is_virtual=0),
				_Row(name=OTHER, module="Core", istable=0, issingle=0, is_virtual=0),
			],
			NOTE: [
				_Row(
					name=name,
					title=title,
					creation=datetime.datetime(2026, 12, 21, 9, 30),
					amount=decimal.Decimal("1250.50"),
				)
				for name, title in notes.items()
			],
			LINE: [
				*(_Row(name=f"{name}-1", parent=name, parenttype=NOTE, text="line") for name in notes),
				# A row of the shared child table under a DocType outside the enabled modules.
				_Row(name=f"{organization}-foreign-1", parent=f"{organization}-other", parenttype=OTHER),
			],
			OTHER: [_Row(name=f"{organization}-other", title="not a module record")],
			"File": [],
		}
		for file_id, record, content, url_kind in files:
			if url_kind == "remote":
				file_url = "https://files.example.test/" + SAME_NAME
			else:
				(self.folder / file_id).mkdir()
				(self.folder / file_id / SAME_NAME).write_bytes(content)
				file_url = f"/private/files/{file_id}/{SAME_NAME}"
			self.tables["File"].append(
				_Row(
					name=file_id,
					file_name=SAME_NAME,
					file_url=file_url,
					attached_to_doctype=NOTE if record else None,
					attached_to_name=record,
					is_folder=0,
				)
			)
		self.created = []
		# Record rules of the signed-in user: DocType -> record names the user cannot read.
		self.hidden = {}
		self.denied_doctypes = set()

	def get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None):
		rows = [row for row in self.tables.get(doctype, []) if _matches(row, filters)]
		rows.sort(key=lambda row: row["name"])
		if pluck:
			return [row[pluck] for row in rows]
		if fields and fields != ["*"]:
			return [_Row({name: row.get(name) for name in fields}) for row in rows]
		return [_Row(row) for row in rows]

	def get_list(self, doctype, filters=None, fields=None, pluck=None, order_by=None, user=None):
		"""Like `frappe.get_list`: the user's record rules hide rows."""
		hidden = self.hidden.get(doctype, set())
		rows = [row for row in self.get_all(doctype, filters, fields, None, order_by)]
		names = {row["name"] for row in self.tables.get(doctype, []) if row["name"] not in hidden}
		if pluck:
			return [
				row[pluck]
				for row in self.tables.get(doctype, [])
				if row["name"] in names and _matches(row, filters)
			]
		return [row for row in rows if row.get("name") in names]

	def count(self, doctype):
		return len(self.tables.get(doctype, []))

	def file_doc(self, name):
		row = next(row for row in self.tables["File"] if row["name"] == name)
		relative = row["file_url"].removeprefix("/private/files/")
		path = self.folder / relative

		def get_content(encodings=None):
			raw = path.read_bytes()  # A missing file raises FileNotFoundError, like Frappe.
			# Like Frappe, a text file is decoded unless the caller passes no encoding.
			return raw if encodings == () else raw.decode("utf-8")

		return SimpleNamespace(get_content=get_content)


def _frappe_for(site: _Site, user: str, roles: set):
	"""The parts of Frappe that the endpoint and the site source use, bound to one site."""
	frappe = types.ModuleType("frappe")
	frappe.__path__ = []
	frappe.conf = site.conf
	frappe.session = SimpleNamespace(user=user)
	frappe.local = SimpleNamespace(response=_Row(), response_headers={})
	frappe._ = lambda text, *args, **kwargs: text

	# Named like Frappe's own class, so the tests can compare the error by its name.
	frappe.PermissionError = type("PermissionError", (Exception,), {})
	frappe.ValidationError = type("ValidationError", (Exception,), {})

	def throw(message, exc=Exception):
		raise exc(message)

	def only_for(role):
		if role not in roles:
			raise frappe.PermissionError(role)

	def get_doc(doctype, name=None, **values):
		if doctype == "File" and name:
			return site.file_doc(name)
		site.created.append(doctype)
		raise AssertionError(f"the package must not create a {doctype} record")

	frappe.throw = throw
	frappe.only_for = only_for
	frappe.get_doc = get_doc
	frappe.get_all = site.get_all
	frappe.get_list = site.get_list
	frappe.db = SimpleNamespace(count=site.count)
	frappe.get_installed_apps = lambda: ["frappe", "platform_core", APP]
	# The sample module declares no `sdk_modules` hook. Only its DocTypes take part.
	vars(frappe).update(get_hooks=lambda name, app_name=None: [])
	frappe.get_attr = lambda path: None
	frappe.has_permission = lambda doctype, ptype="read", user=None, **kwargs: (
		doctype not in site.denied_doctypes
	)
	frappe.whitelist = lambda **kwargs: (lambda function: function)

	rate_limiter = types.ModuleType("frappe.rate_limiter")
	rate_limiter.rate_limit = lambda **kwargs: (lambda function: function)
	return {"frappe": frappe, "frappe.rate_limiter": rate_limiter}


def _shell_boundary():
	"""The collection module also serves list endpoints. Their Frappe helpers are not used here.

	The `platform_core.api` package file loads the sign-out endpoints, so only its folder is kept.
	"""
	package = types.ModuleType("platform_core.api")
	package.__path__ = [str(Path(__file__).resolve().parents[1] / "api")]
	modules = {"platform_core.api": package}
	for name, functions in {
		"platform_core.shell.collection": ("read_list", "read_list_query", "read_query", "read_summary"),
		"platform_core.shell.list_export": ("export_list", "read_query"),
		"platform_core.shell.record_edit": ("save_record",),
		"platform_core.shell.row_order": ("reorder_rows",),
		"platform_core.subscription": ("require_export",),
	}.items():
		module = types.ModuleType(name)
		for function in functions:
			setattr(module, function, lambda *args, **kwargs: None)
		modules[name] = module
	http = types.ModuleType("platform_core.shell.http")

	def require_session():
		frappe = sys.modules["frappe"]
		if frappe.session.user == "Guest":
			raise frappe.PermissionError("Guest")
		return frappe.session.user

	http.require_session = require_session
	http.no_store = lambda: sys.modules["frappe"].local.response_headers.update(
		{"Cache-Control": "private, no-store"}
	)
	modules["platform_core.shell.http"] = http
	return modules


class OrganizationPackageTest(unittest.TestCase):
	def setUp(self):
		folder = tempfile.TemporaryDirectory()
		self.addCleanup(folder.cleanup)
		root = Path(folder.name)
		self.contract_a = b"Org A contract, version 3"
		self.contract_b = b"Org B contract with a different content"
		self.site_a = _Site(
			root,
			"cc29-org-a",
			{"NOTE-A-1": "First A note", "NOTE-A-2": "Second A note", "NOTE-A-3": "Third A note"},
			[
				("fa1", "NOTE-A-1", self.contract_a, "stored"),
				("fa2", "NOTE-A-3", b"A appendix", "stored"),
				("fa3", None, b"loose A file", "stored"),
				("fa4", "NOTE-A-2", b"", "remote"),
			],
		)
		self.site_b = _Site(
			root,
			"cc29-org-b",
			{"NOTE-B-1": "Only B note"},
			[("fb1", "NOTE-B-1", self.contract_b, "stored")],
		)

	def request_package(self, site, organization, *, user="cc29.admin@example.test", roles=None):
		roles = {"System Manager"} if roles is None else roles
		stand_in = {**_frappe_for(site, user, roles), **_shell_boundary()}
		with patch.dict(sys.modules, stand_in):
			for name in SITE_BOUND:
				sys.modules.pop(name, None)
			try:
				endpoint = importlib.import_module(ENDPOINT)
				endpoint.organization_package(organization=organization)
				return stand_in["frappe"].local
			finally:
				for name in SITE_BOUND:
					sys.modules.pop(name, None)

	@staticmethod
	def open_package(local):
		archive = zipfile.ZipFile(io.BytesIO(local.response.filecontent))
		return archive, json.loads(archive.read("manifest.json"))

	def test_package_counts_match_the_source(self):
		"""CC-29-A: the A package holds every record and stored attachment of A, and nothing else."""
		local = self.request_package(self.site_a, "cc29-org-a")

		self.assertEqual(local.response.type, "binary")
		self.assertEqual(local.response.filename, "cc29-org-a-delivery.zip")
		self.assertNotIn("location", local.response)
		self.assertEqual(local.response_headers.get("Cache-Control"), "private, no-store")
		self.assertEqual(self.site_a.created, [])
		archive, manifest = self.open_package(local)

		source_notes = self.site_a.tables[NOTE]
		# The child rows of the A notes. The row under the unrelated DocType stays out.
		source_lines = [row for row in self.site_a.tables[LINE] if row["parenttype"] == NOTE]
		stored = [
			row
			for row in self.site_a.tables["File"]
			if row["attached_to_name"] and row["file_url"].startswith("/private/files/")
		]
		self.assertEqual(manifest["organization"], "cc29-org-a")
		self.assertEqual(manifest["record_count"], len(source_notes) + len(source_lines))
		self.assertEqual(manifest["file_count"], len(stored))
		counts = {
			entry["doctype"]: (entry["record_count"], entry["file_count"]) for entry in manifest["doctypes"]
		}
		self.assertEqual(counts, {LINE: (len(source_lines), 0), NOTE: (len(source_notes), len(stored))})

		for entry in manifest["doctypes"]:
			rows = json.loads(archive.read(entry["path"]))
			self.assertEqual(len(rows), entry["record_count"])
		notes = json.loads(archive.read(f"records/{NOTE}.json"))
		self.assertEqual({row["name"] for row in notes}, {"NOTE-A-1", "NOTE-A-2", "NOTE-A-3"})
		self.assertEqual(notes[0]["creation"], "2026-12-21 09:30:00")
		self.assertEqual(notes[0]["amount"], "1250.50")
		lines = json.loads(archive.read(f"records/{LINE}.json"))
		self.assertEqual({row["parent"] for row in lines}, {"NOTE-A-1", "NOTE-A-2", "NOTE-A-3"})

		self.assertEqual({entry["file_id"] for entry in manifest["files"]}, {"fa1", "fa2"})
		for entry in manifest["files"]:
			content = archive.read(entry["path"])
			self.assertEqual(entry["size"], len(content))
			self.assertEqual(entry["sha256"], hashlib.sha256(content).hexdigest())
		listed = {"manifest.json"}
		listed |= {entry["path"] for entry in manifest["doctypes"]}
		listed |= {entry["path"] for entry in manifest["files"]}
		self.assertEqual(set(archive.namelist()), listed)

	def test_same_named_file_of_the_other_organization_stays_out(self):
		"""CC-29-B: the A package holds A's contract.txt only. B's file and file data never enter."""
		local = self.request_package(self.site_a, "cc29-org-a")
		archive, manifest = self.open_package(local)

		contract = next(entry for entry in manifest["files"] if entry["record"] == "NOTE-A-1")
		self.assertEqual(contract["file_name"], SAME_NAME)
		self.assertEqual(archive.read(contract["path"]), self.contract_a)
		whole = local.response.filecontent + json.dumps(manifest).encode()
		for archive_name in archive.namelist():
			whole += archive.read(archive_name)
		for foreign in (
			self.contract_b,
			b"fb1",
			b"NOTE-B-1",
			b"cc29-org-b",
			hashlib.sha256(self.contract_b).hexdigest().encode(),
		):
			self.assertNotIn(foreign, whole)

		# Asking the A site for B's package is refused. B's data lives only on the B site.
		with self.assertRaises(Exception) as refused:
			self.request_package(self.site_a, "cc29-org-b")
		self.assertEqual(type(refused.exception).__name__, "PermissionError")
		self.assertNotIn("cc29-org-b", str(refused.exception))

		# On its own site B gets its own file under the same name.
		archive_b, manifest_b = self.open_package(self.request_package(self.site_b, "cc29-org-b"))
		self.assertEqual([entry["file_id"] for entry in manifest_b["files"]], ["fb1"])
		self.assertEqual(archive_b.read(manifest_b["files"][0]["path"]), self.contract_b)

	def test_only_a_system_manager_receives_the_package(self):
		with self.assertRaises(Exception) as refused:
			self.request_package(self.site_a, "cc29-org-a", roles={"Employee"})
		self.assertEqual(type(refused.exception).__name__, "PermissionError")
		with self.assertRaises(Exception):
			self.request_package(self.site_a, "cc29-org-a", user="Guest")

	def test_site_without_organization_refuses(self):
		self.site_a.conf.pop("keycloak_organization_id")
		with self.assertRaises(Exception) as refused:
			self.request_package(self.site_a, "")
		self.assertEqual(type(refused.exception).__name__, "PermissionError")

	def assert_refused(self, error_name="PermissionError"):
		with self.assertRaises(Exception) as refused:
			self.request_package(self.site_a, "cc29-org-a")
		self.assertEqual(type(refused.exception).__name__, error_name)
		self.assertNotIn("cc29-org", str(refused.exception))

	def test_record_hidden_by_a_record_rule_refuses_the_package(self):
		"""A package never leaves a record out silently. It is complete or it is refused."""
		self.site_a.hidden[NOTE] = {"NOTE-A-2"}
		self.assert_refused()

	def test_attachment_hidden_by_the_file_rule_refuses_the_package(self):
		self.site_a.hidden["File"] = {"fa2"}
		self.assert_refused()

	def test_module_doctype_without_read_right_refuses_the_package(self):
		self.site_a.denied_doctypes.add(NOTE)
		self.assert_refused()

	def test_missing_stored_file_stops_the_package(self):
		(self.site_a.folder / "fa2" / SAME_NAME).unlink()
		self.assert_refused("ValidationError")


if __name__ == "__main__":
	unittest.main()
