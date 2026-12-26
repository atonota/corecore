# SPDX-License-Identifier: MIT
"""CC-P228: the company administrator lists and exports “Activity Log”, “Access Log” and “Version” rows.

Expected behaviour comes from task CC-P228 (G-101) and the contract
`contracts/platform_core-access.openapi.yaml`:

- CC-P228-A: the administrator asks for the changes of one user. Only that user's “Version” rows
  come back.
- CC-P228-B: an ordinary user calls the same endpoint. The server answers 403.
- CC-P228-C: the administrator asks for a CSV file. The file holds the filtered rows only.

The tests call the whitelisted endpoints of `platform_core.api.access`, the place the panel calls.
Each test builds its own `AuditSite` with its own site, users and rows, so the samples share no
state. When no bench is installed, only the framework boundary is stood in. The audit service and
the CSV writer of `invoice_export.py` run as they are. All people are made up.
"""

import csv
import importlib
import importlib.util
import inspect
import io
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]


def _real_frappe() -> bool:
	"""True only on a bench. A stand-in left in `sys.modules` by another test has no file."""
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _real_frappe()

ADMIN = "cc-p228.yonetici@example.test"
MEMBER = "cc-p228.uye@example.test"
OTHER = "cc-p228.diger@example.test"
PLAIN = "cc-p228.calisan@example.test"


class ForbiddenError(Exception):
	"""Stands in for `frappe.PermissionError`. Frappe answers it with HTTP 403."""

	http_status_code = 403


class InvalidError(Exception):
	"""Stands in for `frappe.ValidationError`."""

	http_status_code = 417


class InvalidInputError(InvalidError):
	http_status_code = 400


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Only the framework boundary and the unrelated access services, used when no bench is installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	access_pkg = _module("platform_core.access")
	access_pkg.__path__ = [str(PACKAGE / "access")]
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	modules = {
		"frappe": _module(
			"frappe",
			whitelist=decorator,
			_=lambda text, context=None: text,
			PermissionError=ForbiddenError,
			ValidationError=InvalidError,
		),
		"frappe.permissions": _module("frappe.permissions", is_system_user=lambda: False),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=decorator),
		"frappe.utils": _module("frappe.utils"),
		"frappe.utils.synchronization": _module("frappe.utils.synchronization", filelock=None),
		"platform_core.access": access_pkg,
		"platform_core.api": api_pkg,
		"platform_core.access.permission_log": _module(
			"platform_core.access.permission_log", InvalidInput=InvalidInputError
		),
		"platform_core.identity": _module("platform_core.identity", step_up=None),
		"platform_core.identity.step_up": _module("platform_core.identity.step_up"),
		"platform_core.net": _module("platform_core.net", safe_fetch=None),
		"platform_core.net.safe_fetch": _module("platform_core.net.safe_fetch"),
	}
	for name in ("ai_action_log", "audit_delivery", "explain", "field_level", "files", "record_links", "tenant_admin"):
		full = f"platform_core.access.{name}"
		modules[full] = _module(full, ROLE="Tenant Admin")
		setattr(access_pkg, name, modules[full])
	access_pkg.permission_log = modules["platform_core.access.permission_log"]
	return modules


def _load():
	if REAL_FRAPPE:
		return importlib.import_module("platform_core.api.access")
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_ins = _stand_ins()
	with patch.dict(sys.modules, stand_ins):
		for name in ("platform_core.api.access", "platform_core.access.audit_records"):
			sys.modules.pop(name, None)
		module = importlib.import_module("platform_core.api.access")
		# The real audit service stays reachable after the stand-ins leave `sys.modules`.
		audit_records = sys.modules["platform_core.access.audit_records"]
	module.audit_records = audit_records
	return module


access = _load()


class Row(dict):
	__getattr__ = dict.get


class AuditSite:
	"""One isolated trial site: its session, its audit rows and a read-only database stand-in."""

	OPERATORS: ClassVar[dict] = {
		"=": lambda left, right: left == right,
		">=": lambda left, right: left is not None and left >= right,
		"<=": lambda left, right: left is not None and left <= right,
	}

	def __init__(self, site: str, user: str, roles: list[str]):
		self.site = site
		self.writes: list[tuple] = []
		self.tables: dict[str, list[Row]] = {"Activity Log": [], "Access Log": [], "Version": []}
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(site=site, response={}, response_headers={}),
			session=SimpleNamespace(user=user),
			form_dict={},
			PermissionError=getattr(access.frappe, "PermissionError", ForbiddenError),
			ValidationError=getattr(access.frappe, "ValidationError", InvalidError),
			get_roles=lambda user=None: list(roles),
			throw=self._throw,
			get_all=self._get_all,
			get_doc=lambda *args, **kwargs: self.writes.append(("get_doc", args)),
			db=SimpleNamespace(
				set_value=lambda *args, **kwargs: self.writes.append(("set_value", args)),
				delete=lambda *args, **kwargs: self.writes.append(("delete", args)),
			),
		)

	def add(self, doctype: str, **values) -> None:
		self.tables[doctype].append(Row(values))

	@staticmethod
	def _throw(message, exception=InvalidError, **_options):
		raise exception(message)

	def _get_all(
		self, doctype, filters=None, fields=None, order_by=None, limit_start=0, limit_page_length=None, **_options
	):
		rows = [
			row
			for row in self.tables[doctype]
			if all(self.OPERATORS[operator](row.get(field), wanted) for field, operator, wanted in filters or [])
		]
		rows.sort(key=lambda row: (row["creation"], row["name"]), reverse=True)
		end = None if limit_page_length is None else limit_start + limit_page_length
		return [Row({field: row.get(field) for field in fields}) for row in rows[limit_start:end]]

	def call(self, endpoint: str, **query):
		"""Call a whitelisted endpoint as Frappe does.

		All query fields are in `form_dict`. Like `frappe.call`, only the fields the function names
		reach it as arguments.
		"""
		self.frappe.form_dict = {**query, "cmd": f"platform_core.api.access.{endpoint}"}
		function = getattr(access, endpoint)
		named = inspect.signature(function).parameters
		return function(**{field: given for field, given in query.items() if field in named})


class SiteTest(unittest.TestCase):
	def make_site(self, name: str, user: str = ADMIN, roles=("Tenant Admin",)) -> AuditSite:
		site = AuditSite(name, user, list(roles))
		patcher = patch.object(access, "frappe", site.frappe)
		patcher.start()
		self.addCleanup(patcher.stop)
		return site

	@staticmethod
	def fill(site: AuditSite) -> None:
		site.add(
			"Version",
			name="VER-0001",
			creation="2026-12-01 09:00:00",
			owner=MEMBER,
			ref_doctype="ToDo",
			docname="TODO-0001",
			data='{"changed": [["description", "eski", "yeni"], ["status", "Open", "Closed"]]}',
		)
		site.add(
			"Version",
			name="VER-0002",
			creation="2026-12-05 11:30:00",
			owner=MEMBER,
			ref_doctype="Note",
			docname="NOTE-0001",
			data='{"changed": [["title", "a", "b"]]}',
		)
		site.add(
			"Version",
			name="VER-0003",
			creation="2026-12-02 10:00:00",
			owner=OTHER,
			ref_doctype="ToDo",
			docname="TODO-0002",
			data='{"changed": [["priority", "Low", "High"]]}',
		)
		site.add(
			"Version",
			name="VER-0004",
			creation="2026-12-20 08:00:00",
			owner=MEMBER,
			ref_doctype="ToDo",
			docname="=HYPERLINK(1)",
			data='{"changed": [["status", "Closed", "Open"]]}',
		)
		site.add(
			"Activity Log",
			name="ACT-0001",
			creation="2026-12-03 08:00:00",
			user=MEMBER,
			operation="Login",
			status="Success",
			subject="Giris yapildi",
			ip_address="192.0.2.10",
		)
		site.add(
			"Access Log",
			name="ACC-0001",
			creation="2026-12-04 08:00:00",
			user=MEMBER,
			export_from="ToDo",
			file_type="PDF",
			method="PDF",
			page="<table><tr><td>gizli rapor satiri</td></tr></table>",
		)


class TestCCP228ListVersionsOfOneUser(SiteTest):
	"""CC-P228-A: the administrator asks for one user's changes and gets only that user's Version rows."""

	def test_admin_gets_only_the_version_rows_of_the_user(self):
		site = self.make_site("cc-p228-a.localhost")
		self.fill(site)

		page = site.call("list_audit_records", record_type="Version", user=MEMBER)

		self.assertEqual(page["record_type"], "Version")
		self.assertEqual([row["name"] for row in page["records"]], ["VER-0004", "VER-0002", "VER-0001"])
		self.assertEqual({row["record_type"] for row in page["records"]}, {"Version"})
		self.assertEqual({row["user"] for row in page["records"]}, {MEMBER})
		oldest = page["records"][-1]
		self.assertEqual(oldest["reference_doctype"], "ToDo")
		self.assertEqual(oldest["reference_name"], "TODO-0001")
		self.assertEqual(oldest["details"], "description, status")
		# The old and new values stay in the record.
		self.assertNotIn("eski", str(page))
		self.assertFalse(page["has_more"])
		self.assertEqual(site.writes, [])

	def test_dates_type_and_pages_narrow_the_rows(self):
		site = self.make_site("cc-p228-a2.localhost")
		self.fill(site)

		page = site.call(
			"list_audit_records",
			record_type="Version",
			user=MEMBER,
			from_date="2026-12-01",
			to_date="2026-12-05",
			page_length="1",
		)
		self.assertEqual([row["name"] for row in page["records"]], ["VER-0002"])
		self.assertTrue(page["has_more"])
		page = site.call(
			"list_audit_records",
			record_type="Version",
			user=MEMBER,
			from_date="2026-12-01",
			to_date="2026-12-05",
			start="1",
			page_length="1",
		)
		self.assertEqual([row["name"] for row in page["records"]], ["VER-0001"])
		self.assertFalse(page["has_more"])

		page = site.call("list_audit_records", record_type="Version", user=MEMBER, to_date="9999-12-31")
		self.assertEqual(len(page["records"]), 3)

		page = site.call("list_audit_records", record_type="Version", reference_doctype="Note")
		self.assertEqual([row["name"] for row in page["records"]], ["VER-0002"])
		page = site.call("list_audit_records", record_type="Activity Log", user=MEMBER)
		self.assertEqual(
			[(row["name"], row["action"], row["status"]) for row in page["records"]],
			[("ACT-0001", "Login", "Success")],
		)
		page = site.call("list_audit_records", record_type="Access Log", user=MEMBER)
		self.assertEqual([(row["name"], row["reference_doctype"]) for row in page["records"]], [("ACC-0001", "ToDo")])
		# Frappe keeps the whole HTML of a PDF report in `page`. It never leaves.
		self.assertNotIn("gizli rapor satiri", str(page))

	def test_wrong_filters_get_400(self):
		site = self.make_site("cc-p228-a3.localhost")
		for query in (
			{},
			{"record_type": "Error Log"},
			{"record_type": "Version", "from_date": "01.12.2026"},
			{"record_type": "Version", "from_date": "2026-W48-1"},
			{"record_type": "Version", "from_date": "2026-12-05", "to_date": "2026-12-01"},
			{"record_type": "Version", "page_length": "101"},
			{"record_type": "Version", "unknown": "1"},
		):
			with self.subTest(query=query), self.assertRaises(Exception) as raised:
				site.call("list_audit_records", **query)
			self.assertEqual(getattr(raised.exception, "http_status_code", None), 400)


class TestCCP228OrdinaryUserIsRefused(SiteTest):
	"""CC-P228-B: an ordinary user calls the same endpoint and the server answers 403."""

	def test_ordinary_user_gets_403_and_no_rows(self):
		site = self.make_site("cc-p228-b.localhost", user=PLAIN, roles=["Employee"])
		self.fill(site)

		for endpoint, query in (
			("list_audit_records", {"record_type": "Version", "user": MEMBER}),
			("list_audit_records", {"record_type": "Version", "user": PLAIN}),
			("list_audit_records", {}),
			("export_audit_records", {"record_type": "Version", "user": MEMBER}),
		):
			with self.subTest(endpoint=endpoint, query=query), self.assertRaises(Exception) as raised:
				site.call(endpoint, **query)
			self.assertEqual(getattr(raised.exception, "http_status_code", None), 403)
		self.assertEqual(site.frappe.local.response, {})
		self.assertEqual(site.writes, [])


class TestCCP228CsvExport(SiteTest):
	"""CC-P228-C: the administrator asks for a CSV file. The file holds the filtered rows only."""

	def test_csv_holds_the_filtered_rows(self):
		site = self.make_site("cc-p228-c.localhost", roles=["System Manager"])
		self.fill(site)

		site.call(
			"export_audit_records",
			record_type="Version",
			user=MEMBER,
			from_date="2026-12-01",
			to_date="2026-12-31",
		)

		response = site.frappe.local.response
		self.assertEqual(response["type"], "download")
		self.assertEqual(response["filename"], "audit-version.csv")
		self.assertEqual(response["content_type"], "text/csv; charset=utf-8")
		self.assertEqual(site.frappe.local.response_headers["Cache-Control"], "private, no-store")
		table = list(csv.DictReader(io.StringIO(response["filecontent"].decode("utf-8"))))
		self.assertEqual([row["name"] for row in table], ["VER-0004", "VER-0002", "VER-0001"])
		self.assertEqual({row["user"] for row in table}, {MEMBER})
		self.assertEqual({row["record_type"] for row in table}, {"Version"})
		self.assertNotIn("VER-0003", response["filecontent"].decode("utf-8"))
		# The invoice CSV writer stops a spreadsheet from running the text as a formula.
		self.assertEqual(table[0]["reference_name"], "'=HYPERLINK(1)")
		self.assertEqual(site.writes, [])

	def test_semicolon_file_and_wrong_format(self):
		site = self.make_site("cc-p228-c2.localhost")
		self.fill(site)

		site.call(
			"export_audit_records", record_type="Activity Log", user=MEMBER, file_format="csv_semicolon"
		)
		text = site.frappe.local.response["filecontent"].decode("utf-8")
		self.assertTrue(text.startswith("record_type;name;created_at;user;"))
		self.assertIn("ACT-0001", text)
		self.assertNotIn("VER-", text)

		with self.assertRaises(Exception) as raised:
			site.call("export_audit_records", record_type="Version", file_format="xlsx")
		self.assertEqual(getattr(raised.exception, "http_status_code", None), 400)


if __name__ == "__main__":
	unittest.main()
