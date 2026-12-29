# SPDX-License-Identifier: AGPL-3.0
"""In-memory records and a small query engine for the panel read tests (CW-P37 to CW-P40, CW-P47).

The engine follows the Frappe rules that these reads depend on: ``filters`` are joined with AND,
``or_filters`` are joined with OR, an empty date never matches ``<`` or ``>``, and ``order_by``,
``limit_start`` and ``limit`` cut the list. An unknown operator fails the test.
"""

import importlib
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
	sys.path.insert(0, str(TESTS_DIR))

from test_cc_p202 import APP_ROOT, PACKAGE_ROOT, FakePressBillingSite

TODAY = "2026-12-27"
NOW = datetime(2026, 12, 27, 12, 0)


def _compare(actual, operator: str, operand) -> bool:
	if operator == "is":
		return (actual in (None, "")) == (operand == "not set")
	if operator == "in":
		return actual in operand
	if operator == "=":
		return actual == operand
	if operator == "!=":
		return actual != operand
	if operator == "like":
		return operand.strip("%").casefold() in str(actual or "").casefold()
	if actual in (None, ""):
		return False
	if operator == "<":
		return actual < operand
	if operator == "<=":
		return actual <= operand
	if operator == ">":
		return actual > operand
	if operator == ">=":
		return actual >= operand
	raise AssertionError(f"Unsupported filter operator: {operator}")


class PanelSite(FakePressBillingSite):
	"""The CC-P202 operator site with every record that the panel reads."""

	def __init__(self):
		super().__init__()
		self.system_settings: dict[str, object] = {}
		self.queries: list[dict] = []
		self.meta_fields: dict[str, set[str]] = {}
		self.doctype_permissions["Invoice"] = {"Press Ops Billing": {"read", "write"}}
		for doctype in (
			"Invoice",
			"Site",
			"Site App",
			"Subscription",
			"Support Access",
			"Support Access Resource",
			"PTR Subscription Period",
			"PTR Status Announcement",
		):
			self.records[doctype] = {}

	def add(self, doctype: str, name: str, **fields) -> None:
		self.records.setdefault(doctype, {})[name] = fields

	def insert_document(self, document) -> None:
		if document.doctype == "PTR Status Announcement":
			document.name = document.announcement_key
		super().insert_document(document)

	def _matches(self, row_name: str, row: dict, filters) -> bool:
		if isinstance(filters, str):
			return row_name == filters
		merged = {**row, "name": row_name}
		return all(
			_compare(
				merged.get(field), *(expected if isinstance(expected, list | tuple) else ("=", expected))
			)
			for field, expected in (filters or {}).items()
		)

	def get_all(
		self,
		doctype,
		filters=None,
		or_filters=None,
		fields=None,
		pluck=None,
		order_by=None,
		limit_start=0,
		limit=None,
	):
		self.queries.append({"doctype": doctype, "fields": fields, "limit": limit})
		source = self.users if doctype == "User" else self.records.get(doctype, {})
		rows = [
			{**row, "name": name}
			for name, row in source.items()
			if self._matches(name, row, filters)
			and (
				not or_filters
				or any(
					_compare({**row, "name": name}.get(field), op, operand)
					for field, op, operand in or_filters
				)
			)
		]
		for part in reversed((order_by or "name asc").split(",")):
			field, direction = part.split()
			rows.sort(
				key=lambda row, field=field: (
					(row.get(field) is not None, row.get(field) or 0)
					if field == "idx"
					else (row.get(field) is not None, str(row.get(field)))
				),
				reverse=direction == "desc",
			)
		rows = rows[limit_start or 0 :]
		if limit:
			rows = rows[:limit]
		if pluck:
			return [row.get(pluck) for row in rows]
		return [{field: row.get(field) for field in fields or ["name"]} for row in rows]

	def count(self, doctype, filters=None) -> int:
		return sum(self._matches(name, row, filters) for name, row in self.records.get(doctype, {}).items())

	def build_frappe_module(self):
		framework = super().build_frappe_module()
		framework.get_all = self.get_all
		framework.get_meta = lambda doctype: SimpleNamespace(
			has_field=lambda field: field in self.meta_fields.get(doctype, set())
		)
		framework.utils = SimpleNamespace(
			today=lambda: TODAY,
			getdate=lambda day=None: str(day or TODAY)[:10],
			now_datetime=lambda: NOW,
			get_datetime=lambda moment: datetime.fromisoformat(str(moment)),
			get_system_timezone=lambda: "Europe/Istanbul",
		)
		framework.db.count = self.count
		framework.db.get_single_value = lambda _doctype, field: self.system_settings.get(field)
		return framework


class CustomerSession:
	"""Stands in for ``press_tr.press_identity.customer`` with its session and form rules."""

	def __init__(self, site: PanelSite):
		self.site = site
		self.signed_in = True
		self.form: dict[str, object] = {}
		self.limits: list[tuple] = []

	def signed_in_customer(self, allowed_fields):
		if not self.signed_in or set(self.form) - {"cmd", *allowed_fields}:
			raise PermissionError("This Press request is not allowed.")
		return SimpleNamespace(user=self.site.user)

	def limit_user_requests(self, command, limit, seconds):
		self.limits.append((command, limit, seconds))

	def module(self) -> ModuleType:
		module = ModuleType("press_tr.press_identity.customer")
		module.signed_in_customer = self.signed_in_customer
		module.limit_user_requests = self.limit_user_requests
		return module


def load_endpoint(case, site: PanelSite, name: str, customer: CustomerSession | None = None):
	"""Import one endpoint module on top of the in-memory site. The test end restores sys.modules."""
	framework = site.build_frappe_module()
	api_package = ModuleType("press_tr.api")
	api_package.__path__ = [str(PACKAGE_ROOT / "api")]
	framework.utils.__name__ = "frappe.utils"
	for patcher in (
		patch.object(sys, "path", [str(APP_ROOT), *sys.path]),
		patch.dict(sys.modules),
	):
		patcher.start()
		case.addCleanup(patcher.stop)
	for loaded in [key for key in sys.modules if key == "press_tr" or key.startswith("press_tr.")]:
		del sys.modules[loaded]
	sys.modules.update(
		{
			"frappe": framework,
			"frappe.model": framework.model,
			"frappe.model.document": framework.model.document,
			"frappe.utils": framework.utils,
			"press_tr.api": api_package,
			# press_tr.api.ops also loads the iyzico refund client. These tests never call it.
			"requests": ModuleType("requests"),
		}
	)
	if customer is not None:
		sys.modules["press_tr.press_identity.customer"] = customer.module()
	return framework, importlib.import_module(name)
