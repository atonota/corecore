# SPDX-License-Identifier: MIT
"""TEN-07: a search never shows the records or the total of another company.

Expected behaviour comes from task TEN-07 and `contracts/platform_core-collection.openapi.yaml`:

- TEN-07-A: two companies hold records with the same term. A search for the term through
  `list_records` and its total through `group_summary` show no record and no count of the other
  company.
- TEN-07-B: a member of the same company with the read right gets their own records and total.
- A user without the read role is refused on both endpoints.

The tests call the product endpoints in `platform_core.api.collection`. The list and the summary
code of `platform_core.shell.collection` runs unchanged. Frappe's query engine is represented by
a small stand-in over an in-memory SQLite database: like Frappe, it adds the
`permission_query_conditions` hooks to a query and never runs `has_permission` hooks. All
companies, users and records are invented for this test. No site and no production data is used.
"""

import importlib
import importlib.util
import json
import sqlite3
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]

DOCTYPE = "TEN07 Ledger Note"
READER_ROLE = "TEN07 Reader"
ALPHA = "Ten07 Alpha Trading"
BETA = "Ten07 Beta Trading"
ALPHA_READER = "ten07.alpha.reader@example.test"
ALPHA_SECOND_READER = "ten07.alpha.second@example.test"
BETA_READER = "ten07.beta.reader@example.test"
NO_ROLE_USER = "ten07.no-role@example.test"
COMMON_TERM = "harbor"
COMPANY_OF = {ALPHA_READER: ALPHA, ALPHA_SECOND_READER: ALPHA, BETA_READER: BETA, NO_ROLE_USER: ALPHA}
ROLES_OF = {ALPHA_READER: {READER_ROLE}, ALPHA_SECOND_READER: {READER_ROLE}, BETA_READER: {READER_ROLE}}
# name, company, title, status
RECORDS = (
	("TEN07-A-1", ALPHA, "Alpha harbor invoice", "Open"),
	("TEN07-A-2", ALPHA, "Harbor fee alpha", "Closed"),
	("TEN07-A-3", ALPHA, "Alpha office rent", "Open"),
	("TEN07-B-1", BETA, "Beta harbor invoice", "Open"),
	("TEN07-B-2", BETA, "Harbor fee beta", "Open"),
	("TEN07-B-3", BETA, "Beta harbor storage", "Closed"),
)
PLATFORM_RECORD_CHECK = "platform_core.access.hooks.has_permission"
PLATFORM_LIST_CONDITION = "platform_core.access.hooks.query_conditions"
MODULE_RECORD_CHECK = "ten07_module.access.company_record_check"


def _has_real_package(package_name: str) -> bool:
	loaded = sys.modules.get(package_name)
	if loaded is not None:
		return hasattr(loaded, "__path__") or getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec(package_name) is not None


REAL_FRAPPE = _has_real_package("frappe")


class PermissionDeniedError(PermissionError):
	http_status_code = 403


class ValidationFailedError(ValueError):
	http_status_code = 400


class MissingDocumentError(LookupError):
	http_status_code = 404


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Only the names the endpoint modules import. The test replaces `frappe` in each module."""

	def passthrough(*_args, **_kwargs):
		return lambda function: function

	api_package = _module("platform_core.api")
	api_package.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": _module(
			"frappe",
			whitelist=passthrough,
			_=lambda text, context=None: text,
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			DoesNotExistError=MissingDocumentError,
			TimestampMismatchError=ValidationFailedError,
		),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=passthrough),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			numeric_fieldtypes=("Int", "Long Int", "Float", "Currency", "Percent"),
			get_permitted_fields=None,
		),
		"frappe.model.document": _module("frappe.model.document", get_controller=lambda doctype: None),
		"frappe.permissions": _module(
			"frappe.permissions", has_permission=None, is_system_user=lambda user: False
		),
		"frappe.utils": _module(
			"frappe.utils",
			cstr=lambda raw: "" if raw is None else str(raw),
			get_system_timezone=lambda: "Europe/Istanbul",
			now_datetime=lambda: "2026-12-28 12:00:00",
		),
		"frappe.utils.csvutils": _module("frappe.utils.csvutils", build_csv_response=None),
		"requests": _module("requests", post=None, RequestException=OSError),
		"platform_core.api": api_package,
		"platform_core.shell.http": _module(
			"platform_core.shell.http", conditional_response=None, no_store=None, require_session=None
		),
		"platform_core.shell.cache": _module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="platform_core:shell:bootstrap:v4:",
			forget_user_bootstrap=lambda user: None,
			permission_version=lambda: "ten07-perm-v1",
		),
		"platform_core.shell.bootstrap": _module(
			"platform_core.shell.bootstrap", compact_bootstrap=lambda payload: payload, get_bootstrap=dict
		),
	}


def _load_modules():
	names = (
		"pypika",
		"platform_core.shell.field_purpose",
		"platform_core.shell.collection",
		"platform_core.shell.list_export",
		"platform_core.api.collection",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_ins = _stand_ins()
	previous = {key: sys.modules[key] for key in stand_ins if key in sys.modules}
	sys.modules.update(stand_ins)
	try:
		return [importlib.import_module(name) for name in names]
	finally:
		# Only the stand-ins leave again. The loaded product modules stay for later imports.
		for key in stand_ins:
			if key in previous:
				sys.modules[key] = previous[key]
			else:
				sys.modules.pop(key, None)


pypika, field_purpose_mod, collection_mod, _list_export_mod, collection_api, company_limit_mod = (
	_load_modules()
)


class CompanyLedger:
	"""Two invented companies in one in-memory database, read through a stand-in query engine."""

	def __init__(self, list_conditions: dict, record_checks: dict):
		self.connection = sqlite3.connect(":memory:")
		self.connection.row_factory = sqlite3.Row
		self.connection.execute(
			'CREATE TABLE "tabTEN07 Ledger Note" (name TEXT PRIMARY KEY, company TEXT, title TEXT,'
			" status TEXT, creation TEXT)"
		)
		self.connection.executemany(
			'INSERT INTO "tabTEN07 Ledger Note" VALUES (?, ?, ?, ?, ?)',
			[(*record, f"2026-12-0{index + 1}") for index, record in enumerate(RECORDS)],
		)
		self.list_conditions = list_conditions
		self.record_checks = record_checks
		self.table = pypika.Table(f"tab{DOCTYPE}")
		self.executed: list[str] = []
		ledger = self

		class RunnableBuilder(pypika.queries.QueryBuilder):
			def run(self, as_dict: bool = False):
				return ledger.execute(self.get_sql(quote_char='"'), as_dict)

		class RunnableQuery(pypika.Query):
			@classmethod
			def _builder(cls, **kwargs):
				return RunnableBuilder(**kwargs)

		self.query_class = RunnableQuery

	def execute(self, sql: str, as_dict: bool):
		self.executed.append(sql)
		rows = self.connection.execute(sql).fetchall()
		return [dict(row) for row in rows] if as_dict else [tuple(row) for row in rows]

	def company_condition(self, user: str):
		"""What the access rule engine adds for a company scope rule: the user's own company."""
		return self.table.company == COMPANY_OF[user]

	def permission_criteria(self, doctype: str, user: str) -> list:
		"""Like Frappe's query engine: list hooks of the DocType and of `*`, never record hooks."""
		criteria = []
		for key in (doctype, "*"):
			for path in self.list_conditions.get(key, ()):
				condition = {PLATFORM_LIST_CONDITION: self.platform_list_condition}[path](user, doctype)
				if condition is not None:
					criteria.append(condition)
		return criteria

	def platform_list_condition(self, user: str, doctype: str):
		return self.company_condition(user) if self.governed else None

	governed = True

	def where(self, query, filters, user: str, ignore_permissions: bool):
		for fieldname, operator, operand in filters:
			column = self.table[fieldname]
			if operator == "like":
				query = query.where(column.like(operand))
			elif operator == "=":
				query = query.where(column == operand)
			else:
				raise AssertionError(f"the stand-in engine does not know {operator}")
		if not ignore_permissions:
			for criterion in self.permission_criteria(DOCTYPE, user):
				query = query.where(criterion)
		return query

	def get_query(self, doctype, fields=None, filters=None, ignore_permissions=True, user=None):
		query = self.query_class.from_(self.table).select(
			*[self.table[field] for field in fields or ["name"]]
		)
		return self.where(query, filters or [], user, ignore_permissions)

	def get_list(
		self, doctype, fields=None, filters=None, limit_start=0, limit_page_length=20, user=None, **_options
	):
		query = self.get_query(doctype, fields, filters, ignore_permissions=False, user=user)
		query = query.orderby(self.table.name).offset(limit_start).limit(limit_page_length)
		return query.run(as_dict=True)


class LedgerMeta:
	name = DOCTYPE
	istable = issingle = is_virtual = False
	autoname = "prompt"
	title_field = "title"

	def __init__(self):
		self.fields = {
			"company": SimpleNamespace(fieldname="company", fieldtype="Link", permlevel=0, hidden=0),
			"title": SimpleNamespace(fieldname="title", fieldtype="Data", permlevel=0, hidden=0),
			"status": SimpleNamespace(fieldname="status", fieldtype="Select", permlevel=0, hidden=0),
		}

	def get_title_field(self):
		return "title"

	def get_valid_columns(self):
		return ["name", "creation", *self.fields]

	def get_field(self, fieldname):
		return self.fields.get(fieldname)

	def get_masked_fields(self, _parenttype=None):
		return []

	def get_permissions(self):
		return [SimpleNamespace(role=READER_ROLE, read=1, permlevel=0, if_owner=0)]


class OpenViewMasker:
	"""No field of the test DocType is masked. Field masking has its own tests."""

	def name_exposes_masked_view_field(self, *_args, **_kwargs):
		return False

	def should_mask_in_view(self, *_args, **_kwargs):
		return False

	def mask_row_for_view(self, _doctype, row, *_args, **_kwargs):
		return row


class CompanySearchIsolationCase(unittest.TestCase):
	list_conditions: ClassVar[dict] = {"*": [PLATFORM_LIST_CONDITION]}
	record_checks: ClassVar[dict] = {"*": [PLATFORM_RECORD_CHECK]}

	def setUp(self):
		self.ledger = CompanyLedger(self.list_conditions, self.record_checks)
		self.addCleanup(self.ledger.connection.close)

	def call(self, endpoint, user: str, **params):
		"""Call one product endpoint as `user`, the way Frappe hands over the request."""
		meta = LedgerMeta()
		ledger = self.ledger

		def has_permission(doctype, ptype="read", doc=None, user=None, throw=False, **_options):
			allowed = doctype == DOCTYPE and READER_ROLE in ROLES_OF.get(user, set())
			if not allowed and throw:
				raise PermissionDeniedError("No permission")
			return allowed

		def get_hooks(name=None, *_args, **_kwargs):
			return {
				"has_permission": ledger.record_checks,
				"permission_query_conditions": ledger.list_conditions,
			}[name]

		def throw(message, exception=None):
			raise (exception or ValidationFailedError)(message)

		fake_frappe = SimpleNamespace(
			conf={},
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(site="ten07.example.test", form_dict=dict(params)),
			form_dict=dict(params),
			db=SimpleNamespace(db_type="sqlite", exists=lambda doctype, *_a, **_k: doctype == "DocType"),
			qb=SimpleNamespace(
				from_=ledger.query_class.from_, DocType=pypika.Table, get_query=ledger.get_query
			),
			get_meta=lambda name: meta,
			get_roles=lambda account=None: sorted(ROLES_OF.get(account or user, set())),
			get_hooks=get_hooks,
			has_permission=has_permission,
			get_list=ledger.get_list,
			_=lambda text, context=None: text,
			throw=throw,
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			DoesNotExistError=MissingDocumentError,
		)
		with ExitStack() as stack:
			for module in (collection_api, collection_mod, field_purpose_mod):
				stack.enter_context(patch.object(module, "frappe", fake_frappe))
			stack.enter_context(patch.object(collection_api, "require_session", return_value=user))
			stack.enter_context(patch.object(company_limit_mod, "enforce", lambda *_a, **_k: None))
			stack.enter_context(patch.object(collection_mod, "IdentityViewMasker", OpenViewMasker))
			stack.enter_context(
				patch.object(
					collection_mod, "get_permitted_fields", lambda *_a, **_k: meta.get_valid_columns()
				)
			)
			return endpoint()

	def search(self, user: str) -> list[dict]:
		return self.call(
			collection_api.list_records,
			user,
			doctype=DOCTYPE,
			search=COMMON_TERM,
			fields=json.dumps(["name", "company", "title"]),
		)

	def search_total(self, user: str) -> dict:
		return self.call(
			collection_api.group_summary,
			user,
			doctype=DOCTYPE,
			group_by="status",
			filters=json.dumps([["title", "like", f"%{COMMON_TERM}%"]]),
		)

	@staticmethod
	def names_of(company: str) -> set[str]:
		return {
			name
			for name, owner, title, _status in RECORDS
			if owner == company and COMMON_TERM in title.lower()
		}

	def assert_no_trace_of(self, answer, company: str) -> None:
		text = json.dumps(answer)
		self.assertNotIn(company, text)
		for name, owner, _title, _status in RECORDS:
			if owner == company:
				self.assertNotIn(name, text)


class TestCommonTermSearchAcrossCompanies(CompanySearchIsolationCase):
	"""The access rule engine scopes the DocType to the user's company with a list condition."""

	def test_common_term_search_hides_other_company_records_and_total(self):
		for user, own, other in ((ALPHA_READER, ALPHA, BETA), (BETA_READER, BETA, ALPHA)):
			with self.subTest(user=user):
				rows = self.search(user)
				summary = self.search_total(user)

				self.assertEqual({row["name"] for row in rows}, self.names_of(own))
				self.assertEqual({row["company"] for row in rows}, {own})
				self.assertEqual(summary["total_count"], len(self.names_of(own)))
				self.assertEqual(sum(group["count"] for group in summary["groups"]), summary["total_count"])
				self.assert_no_trace_of(rows, other)
				self.assert_no_trace_of(summary, other)

	def test_same_company_permitted_search_succeeds(self):
		rows = self.search(ALPHA_SECOND_READER)
		summary = self.search_total(ALPHA_SECOND_READER)

		self.assertEqual({row["name"] for row in rows}, {"TEN07-A-1", "TEN07-A-2"})
		self.assertEqual(
			summary,
			{
				"groups": [{"value": "Closed", "count": 1}, {"value": "Open", "count": 1}],
				"total_count": 2,
				"truncated": False,
			},
		)

	def test_user_without_the_read_role_is_refused(self):
		for endpoint in (self.search, self.search_total):
			with self.subTest(endpoint=endpoint.__name__):
				self.ledger.executed.clear()
				self.assertRaises(PermissionDeniedError, endpoint, NO_ROLE_USER)
				self.assertEqual(self.ledger.executed, [])


class TestRecordCheckWithoutListCondition(CompanySearchIsolationCase):
	"""A module separates companies only with a `has_permission` hook on its DocType.

	Frappe's list query never runs that hook (`frappe/database/query.py`, `get_permission_query_conditions`),
	so a count over the query would include the other company. Both endpoints must refuse instead.
	"""

	record_checks: ClassVar[dict] = {"*": [PLATFORM_RECORD_CHECK], DOCTYPE: [MODULE_RECORD_CHECK]}

	def setUp(self):
		super().setUp()
		self.ledger.governed = False

	def test_search_total_does_not_count_the_other_company(self):
		for endpoint in (self.search, self.search_total):
			with self.subTest(endpoint=endpoint.__name__):
				self.ledger.executed.clear()
				self.assertRaises(PermissionDeniedError, endpoint, ALPHA_READER)
				self.assertEqual(self.ledger.executed, [])


if __name__ == "__main__":
	unittest.main()
