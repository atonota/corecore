# SPDX-License-Identifier: MIT
"""CC-P201: bulk table import endpoints, row-level retries, and database-backed company limits.

Each case opens an isolated cc-p201 trial site with fabricated table rows.

- CC-P201-A: a user with create permission sends a valid table. A bulk job opens, target records
  are created, and row results are saved.
- CC-P201-B: two requests arrive with the same `Idempotency-Key`. Only one bulk job opens and
  target records are created once.
- CC-P201-C: a company's running job limit is full in `PLT Bulk Job` (even when opened by another
  worker process). A new job of that company waits, while a job of another company starts.

`retry_failed_rows` re-runs only failed rows of an existing bulk job.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import sys
import types
import unittest
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
DOCTYPE = "CC201 Supply Order"
JOB_DOCTYPE = "PLT Bulk Job"
ROW_DOCTYPE = "PLT Bulk Job Row"
COMPANY_A = "company-a.cc-p201.example.test"
COMPANY_B = "company-b.cc-p201.example.test"
IMPORTER_A = "importer.a@cc-p201.example.test"
IMPORTER_B = "importer.b@cc-p201.example.test"
VIEWER_A = "viewer.a@cc-p201.example.test"

TURKISH_LABELS = {
	"Order Code": "Sipariş Kodu",
	"City": "İl",
	"Quantity": "Adet",
	"Unit Price": "Birim Fiyat",
	"Delivery Date": "Teslim Tarihi",
	"Urgent": "Acil",
	"Restricted Note": "Gizli Not",
}


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class _AttrDict(dict):
	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key: str, assigned: object) -> None:
		self[key] = assigned


class StandInValidationError(Exception):
	http_status_code = 417


class StandInPermissionError(Exception):
	http_status_code = 403


class StandInDoesNotExistError(Exception):
	http_status_code = 404


class StandInDuplicateEntryError(Exception):
	http_status_code = 409


class StandInQueryTimeoutError(Exception):
	pass


class StandInQueryDeadlockError(Exception):
	pass


class StandInDocument:
	"""Minimal Frappe Document stand-in used when running outside a Frappe bench."""

	def __init__(self, fields: dict[str, object]) -> None:
		self._db = None
		self._failure_hook = None
		for field_name, field_val in fields.items():
			setattr(self, field_name, field_val)

	def insert(self) -> StandInDocument:
		if not getattr(self, "name", None):
			self.name = f"{self.doctype}-{uuid.uuid4().hex[:10]}"
		stored = {
			key: copy.deepcopy(val)
			for key, val in self.__dict__.items()
			if not key.startswith("_")
		}
		self._db.insert_record(self.doctype, self.name, stored)
		if self._failure_hook is not None:
			self._failure_hook(self)
		return self


def _parse_datetime(raw: object) -> datetime:
	if isinstance(raw, datetime):
		return raw
	if isinstance(raw, str):
		return datetime.fromisoformat(raw)
	raise TypeError(f"Expected datetime or ISO text, got {type(raw).__name__}.")


def _add_to_date(
	base: datetime | None = None,
	*,
	seconds: int = 0,
	hours: int = 0,
	days: int = 0,
) -> datetime:
	origin = _parse_datetime(base) if base is not None else datetime(2026, 12, 26, 10, 0, 0)
	return origin + timedelta(seconds=seconds, hours=hours, days=days)


def _stand_in_modules() -> dict[str, types.ModuleType]:
	def whitelist(*_args, **_kwargs):
		return lambda fn: fn

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.now_datetime = lambda: datetime(2026, 12, 26, 10, 0, 0)
	utils_mod.get_datetime = _parse_datetime
	utils_mod.add_to_date = _add_to_date

	doc_mod = types.ModuleType("frappe.model.document")
	doc_mod.Document = StandInDocument
	model_mod = types.ModuleType("frappe.model")
	model_mod.document = doc_mod

	file_utils_mod = types.ModuleType("frappe.core.doctype.file.utils")
	file_utils_mod.get_content_hash = lambda raw: hashlib.md5(raw, usedforsecurity=False).hexdigest()
	file_mod = types.ModuleType("frappe.core.doctype.file")
	file_mod.utils = file_utils_mod
	doctype_mod = types.ModuleType("frappe.core.doctype")
	doctype_mod.file = file_mod
	core_mod = types.ModuleType("frappe.core")
	core_mod.doctype = doctype_mod

	rate_limiter_mod = types.ModuleType("frappe.rate_limiter")
	rate_limiter_mod.rate_limit = whitelist

	sessions_mod = types.ModuleType("frappe.sessions")
	sessions_mod.clear_sessions = lambda *a, **k: None
	sessions_mod.delete_session = lambda *a, **k: None

	translate_mod = types.ModuleType("frappe.translate")
	translate_mod.get_all_translations = lambda *a, **k: {}

	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__path__ = []
	frappe_mod.whitelist = whitelist
	frappe_mod._ = lambda text, context=None: text
	frappe_mod._dict = _AttrDict
	frappe_mod.ValidationError = StandInValidationError
	frappe_mod.PermissionError = StandInPermissionError
	frappe_mod.DoesNotExistError = StandInDoesNotExistError
	frappe_mod.DuplicateEntryError = StandInDuplicateEntryError
	frappe_mod.QueryTimeoutError = StandInQueryTimeoutError
	frappe_mod.QueryDeadlockError = StandInQueryDeadlockError
	frappe_mod.AuthenticationError = StandInPermissionError
	frappe_mod.local = SimpleNamespace()
	frappe_mod.session = _AttrDict(user="Guest")
	frappe_mod.conf = _AttrDict()
	frappe_mod.utils = utils_mod
	frappe_mod.model = model_mod
	frappe_mod.core = core_mod
	frappe_mod.rate_limiter = rate_limiter_mod
	frappe_mod.sessions = sessions_mod
	frappe_mod.translate = translate_mod

	def throw(message: str, exc: type[BaseException] = StandInValidationError) -> None:
		raise exc(message)

	frappe_mod.throw = throw
	api_pkg = types.ModuleType("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]

	return {
		"frappe": frappe_mod,
		"frappe.utils": utils_mod,
		"frappe.model": model_mod,
		"frappe.model.document": doc_mod,
		"frappe.core": core_mod,
		"frappe.core.doctype": doctype_mod,
		"frappe.core.doctype.file": file_mod,
		"frappe.core.doctype.file.utils": file_utils_mod,
		"frappe.rate_limiter": rate_limiter_mod,
		"frappe.sessions": sessions_mod,
		"frappe.translate": translate_mod,
		"platform_core.api": api_pkg,
	}


def _load_modules():
	if REAL_FRAPPE:
		import frappe as real_frappe

		return (
			real_frappe,
			importlib.import_module("platform_core.idempotency.core"),
			importlib.import_module("platform_core.idempotency.company_queue"),
			importlib.import_module("platform_core.idempotency.bulk"),
			importlib.import_module("platform_core.shell.table_import"),
			importlib.import_module("platform_core.api.bulk"),
		)
	stand_ins = _stand_in_modules()
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		core_mod = importlib.import_module("platform_core.idempotency.core")
		queue_mod = importlib.import_module("platform_core.idempotency.company_queue")
		bulk_layer = importlib.import_module("platform_core.idempotency.bulk")
		table_mod = importlib.import_module("platform_core.shell.table_import")
		bulk_api = importlib.import_module("platform_core.api.bulk")
		return stand_ins["frappe"], core_mod, queue_mod, bulk_layer, table_mod, bulk_api


class _InsertBuilder:
	def __init__(self, database: TrialDatabase, doctype: str) -> None:
		self._database = database
		self._doctype = doctype
		self._columns: tuple[str, ...] = ()
		self._rows: list[tuple[object, ...]] = []

	def columns(self, *names: str) -> _InsertBuilder:
		self._columns = names
		return self

	def insert(self, *row_values: object) -> _InsertBuilder:
		self._rows.append(row_values)
		return self

	def run(self) -> None:
		for row_values in self._rows:
			record = dict(zip(self._columns, row_values, strict=True))
			name = str(record["name"])
			self._database.insert_record(self._doctype, name, record)


class _QueryBuilder:
	def __init__(self, database: TrialDatabase) -> None:
		self._database = database

	@staticmethod
	def DocType(name: str) -> str:
		return name

	def into(self, doctype: str) -> _InsertBuilder:
		return _InsertBuilder(self._database, doctype)


class TrialDatabase:
	"""In-memory database supporting transactions, savepoints, filters, and query builder inserts."""

	def __init__(self, known_doctypes: set[str]) -> None:
		self._known_doctypes = set(known_doctypes)
		self._committed: dict[str, dict[str, dict[str, object]]] = {}
		self._working: dict[str, dict[str, dict[str, object]]] = {}
		self._savepoints: dict[str, dict[str, dict[str, dict[str, object]]]] = {}
		self._sequence = 0

	def _table(self, doctype: str) -> dict[str, dict[str, object]]:
		return self._working.setdefault(doctype, {})

	@staticmethod
	def is_duplicate_entry(error: BaseException) -> bool:
		return isinstance(error, StandInDuplicateEntryError)

	def insert_record(self, doctype: str, name: str, fields: dict[str, object]) -> None:
		table = self._table(doctype)
		if name in table:
			raise StandInDuplicateEntryError(f"Duplicate entry {name} in {doctype}")
		self._sequence += 1
		stored = copy.deepcopy(fields)
		stored["name"] = name
		stored.setdefault("_seq", self._sequence)
		table[name] = stored

	def _matches(self, record: dict[str, object], filters: object) -> bool:
		if filters is None:
			return True
		if isinstance(filters, str):
			return record.get("name") == filters
		if isinstance(filters, dict):
			for field_name, condition in filters.items():
				candidate = record.get(field_name)
				if isinstance(condition, tuple) and len(condition) == 2:
					operator, target = condition
					if operator == "in":
						if candidate not in set(target):
							return False
					elif operator == ">":
						if candidate is None or _parse_datetime(candidate) <= _parse_datetime(target):
							return False
					elif operator == "<":
						if candidate is None or _parse_datetime(candidate) >= _parse_datetime(target):
							return False
					elif operator == "!=":
						if candidate == target:
							return False
					else:
						raise ValueError(f"Unsupported filter operator: {operator}")
				elif candidate != condition:
					return False
			return True
		raise TypeError(f"Unsupported filter type: {type(filters).__name__}")

	def select(
		self,
		doctype: str,
		filters: object = None,
		fields: list[str] | None = None,
		pluck: str | None = None,
		order_by: str | None = None,
	) -> list:
		rows = [row for row in self._table(doctype).values() if self._matches(row, filters)]
		if order_by:
			sort_field, _space, direction = order_by.partition(" ")
			reverse = direction.strip().lower() == "desc"
			rows.sort(
				key=lambda row: (row.get(sort_field) is None, row.get(sort_field), row.get("_seq", 0)),
				reverse=reverse,
			)
		else:
			rows.sort(key=lambda row: row.get("_seq", 0))
		if pluck is not None:
			return [copy.deepcopy(row.get(pluck)) for row in rows]
		if fields is not None:
			return [_AttrDict({name: copy.deepcopy(row.get(name)) for name in fields}) for row in rows]
		return [_AttrDict({k: copy.deepcopy(v) for k, v in row.items() if k != "_seq"}) for row in rows]

	def exists(self, doctype: str, name_or_filters: object = None) -> object:
		if doctype == "DocType":
			return name_or_filters if name_or_filters in self._known_doctypes else None
		matched = self.select(doctype, filters=name_or_filters, pluck="name")
		return matched[0] if matched else None

	def count(self, doctype: str, filters: object = None) -> int:
		return len(self.select(doctype, filters=filters, pluck="name"))

	def get_value(
		self,
		doctype: str,
		filters: object,
		fieldname: str | list[str] = "name",
		as_dict: bool = False,
		for_update: bool = False,
	):
		del for_update
		matched = self.select(doctype, filters=filters)
		if not matched:
			return None
		first = matched[0]
		if isinstance(fieldname, list):
			if as_dict:
				return _AttrDict({col: first.get(col) for col in fieldname})
			return tuple(first.get(col) for col in fieldname)
		if as_dict:
			return _AttrDict({fieldname: first.get(fieldname)})
		return first.get(fieldname)

	def set_value(
		self,
		doctype: str,
		name: str,
		fieldname: str | dict[str, object],
		assigned: object = None,
		update_modified: bool = True,
	) -> None:
		del update_modified
		table = self._table(doctype)
		if name not in table:
			raise StandInDoesNotExistError(f"{doctype} {name} not found")
		updates = fieldname if isinstance(fieldname, dict) else {fieldname: assigned}
		for col, col_val in updates.items():
			table[name][col] = copy.deepcopy(col_val)

	def delete(self, doctype: str, filters: object = None) -> None:
		table = self._table(doctype)
		for row_id in self.select(doctype, filters=filters, pluck="name"):
			table.pop(row_id, None)

	def savepoint(self, name: str) -> None:
		self._savepoints[name] = copy.deepcopy(self._working)

	def rollback(self, save_point: str | None = None) -> None:
		if save_point is not None:
			self._working = copy.deepcopy(self._savepoints[save_point])
			return
		self._working = copy.deepcopy(self._committed)
		self._savepoints.clear()

	def commit(self) -> None:
		self._committed = copy.deepcopy(self._working)
		self._savepoints.clear()


class _DocField(SimpleNamespace):
	def __init__(
		self,
		fieldname: str,
		label: str,
		fieldtype: str = "Data",
		reqd: int = 0,
		permlevel: int = 0,
		options: str | None = None,
	) -> None:
		super().__init__(
			fieldname=fieldname,
			label=label,
			fieldtype=fieldtype,
			reqd=reqd,
			permlevel=permlevel,
			options=options,
			read_only=0,
		)

	def get(self, key: str, default: object = None) -> object:
		return getattr(self, key, default)


class _DocMeta:
	def __init__(self) -> None:
		self.fields = [
			_DocField("order_code", "Order Code", reqd=1),
			_DocField("city", "City"),
			_DocField("quantity", "Quantity", fieldtype="Int", reqd=1),
			_DocField("unit_price", "Unit Price", fieldtype="Currency"),
			_DocField("delivery_date", "Delivery Date", fieldtype="Date"),
			_DocField("urgent", "Urgent", fieldtype="Check"),
			_DocField("restricted_note", "Restricted Note", permlevel=1),
		]

	@staticmethod
	def writable_fieldnames(meta: _DocMeta, user: str) -> set[str]:
		"""Stand-in for the shared field source `shell.metadata.user_writable_fieldnames` (CC-P756)."""
		del user
		return {field.fieldname for field in meta.fields if field.permlevel == 0}


class CcP201TrialSite:
	"""Isolated cc-p201 trial environment sharing one worker pool database across company sites."""

	def __init__(self, *, slots: int = 2, per_company: int = 1) -> None:
		(
			self.frappe,
			self.core,
			self.company_queue,
			self.bulk_layer,
			self.table_import,
			self.bulk_api,
		) = _load_modules()
		self.db = TrialDatabase({DOCTYPE, JOB_DOCTYPE, ROW_DOCTYPE, "File"})
		self.qb = _QueryBuilder(self.db)
		self.meta = _DocMeta()
		self.clock = datetime(2026, 12, 26, 11, 0, 0)
		self.slots = slots
		self.per_company = per_company
		self.allowed_creators = {IMPORTER_A, IMPORTER_B}
		self.failing_codes: set[str] = set()
		self.insert_attempts: list[str] = []
		self.enqueued: list[tuple[str, str, str]] = []

	def _build_document(self, fields_or_doctype: dict | str, name: str | None = None) -> StandInDocument:
		if isinstance(fields_or_doctype, str):
			stored = self.db.select(fields_or_doctype, filters=name)
			if not stored:
				raise StandInDoesNotExistError(f"{fields_or_doctype} {name} not found")
			doc = StandInDocument({"doctype": fields_or_doctype, **stored[0]})
			doc._db = self.db
			return doc
		doc = StandInDocument(fields_or_doctype)
		doc._db = self.db

		def check_insert(inserted: StandInDocument) -> None:
			code = str(getattr(inserted, "order_code", ""))
			self.insert_attempts.append(code)
			if code in self.failing_codes:
				raise StandInValidationError(f"Simulated validation failure on {code}")

		if getattr(doc, "doctype", None) == DOCTYPE:
			doc._failure_hook = check_insert
		return doc

	def _has_permission(
		self,
		doctype: str,
		ptype: str = "read",
		doc: object = None,
		user: str | None = None,
	) -> bool:
		del doc
		active_user = user or self.frappe.session.user
		if doctype != DOCTYPE or not active_user or active_user == "Guest":
			return False
		if ptype == "create":
			return active_user in self.allowed_creators
		return True

	def _enqueue(self, method: str, **kwargs: object) -> None:
		self.enqueued.append((method, str(kwargs.get("organization", "")), str(kwargs.get("job_id", ""))))

	def context(
		self,
		*,
		site: str = COMPANY_A,
		user: str = IMPORTER_A,
		idempotency_key: str | None = None,
		body: dict[str, object] | None = None,
	) -> tuple[ExitStack, dict[str, str]]:
		response_headers: dict[str, str] = {}
		headers = {}
		if idempotency_key is not None:
			headers["Idempotency-Key"] = idempotency_key
		local_state = SimpleNamespace(
			site=site,
			lang="tr",
			request=SimpleNamespace(headers=headers),
			form_dict=_AttrDict(body or {}),
			response=_AttrDict(),
			response_headers=response_headers,
		)
		conf = _AttrDict(
			bulk_job_slots=self.slots,
			bulk_job_company_limit=self.per_company,
		)
		session = _AttrDict(user=user)
		now_fn = lambda: self.clock

		stack = ExitStack()
		for target_mod in (self.core, self.bulk_layer, self.table_import, self.bulk_api):
			stack.enter_context(patch.object(target_mod, "frappe", self.frappe))
		stack.enter_context(patch.object(self.frappe, "db", self.db, create=True))
		stack.enter_context(patch.object(self.frappe, "qb", self.qb, create=True))
		stack.enter_context(patch.object(self.frappe, "local", local_state, create=True))
		stack.enter_context(patch.object(self.frappe, "session", session, create=True))
		stack.enter_context(patch.object(self.frappe, "conf", conf, create=True))
		stack.enter_context(patch.object(self.frappe, "get_all", self.db.select, create=True))
		stack.enter_context(patch.object(self.frappe, "get_meta", lambda _dt: self.meta, create=True))
		stack.enter_context(
			patch.object(self.table_import, "user_writable_fieldnames", self.meta.writable_fieldnames)
		)
		stack.enter_context(patch.object(self.frappe, "has_permission", self._has_permission, create=True))
		stack.enter_context(patch.object(self.frappe, "get_doc", self._build_document, create=True))
		stack.enter_context(patch.object(self.frappe, "enqueue", self._enqueue, create=True))
		stack.enter_context(
			patch.object(self.frappe, "log_error", lambda *a, **k: None, create=True)
		)
		stack.enter_context(patch.object(self.core, "now_datetime", now_fn))
		stack.enter_context(patch.object(self.bulk_layer, "now_datetime", now_fn))
		stack.enter_context(
			patch.object(
				self.table_import,
				"_",
				lambda text, *a, **k: TURKISH_LABELS.get(text, text),
			)
		)
		return stack, response_headers

	def call_start_import(
		self,
		content: str,
		*,
		doctype: str = DOCTYPE,
		site: str = COMPANY_A,
		user: str = IMPORTER_A,
		idempotency_key: str | None = None,
	) -> tuple[dict, dict[str, str]]:
		payload = {"doctype": doctype, "content": content}
		stack, headers = self.context(
			site=site,
			user=user,
			idempotency_key=idempotency_key,
			body=payload,
		)
		with stack:
			reply = self.bulk_api.start_import(doctype=doctype, content=content)
			self.db.commit()
			return reply, headers

	def call_retry_failed_rows(
		self,
		content: str,
		*,
		doctype: str = DOCTYPE,
		site: str = COMPANY_A,
		user: str = IMPORTER_A,
		idempotency_key: str | None = None,
		job_key: str | None = None,
	) -> tuple[dict, dict[str, str]]:
		payload: dict[str, object] = {"doctype": doctype, "content": content}
		if job_key is not None:
			payload["job_key"] = job_key
		stack, headers = self.context(
			site=site,
			user=user,
			idempotency_key=idempotency_key,
			body=payload,
		)
		with stack:
			if job_key is None:
				reply = self.bulk_api.retry_failed_rows(doctype=doctype, content=content)
			else:
				reply = self.bulk_api.retry_failed_rows(doctype=doctype, content=content, job_key=job_key)
			self.db.commit()
			return reply, headers

	def insert_running_job_in_db(self, *, site: str, account: str = IMPORTER_A) -> str:
		"""Simulate another worker process holding an active running slot in `PLT Bulk Job`."""
		active_key = str(uuid.uuid4())
		job_id = self.core.key_name(
			organization=site,
			account=account,
			endpoint="platform_core.api.bulk.start_import",
			key=active_key,
		)
		self.db.insert_record(
			JOB_DOCTYPE,
			job_id,
			{
				"name": job_id,
				"creation": self.clock,
				"modified": self.clock,
				"owner": account,
				"modified_by": account,
				"docstatus": 0,
				"organization": site,
				"account": account,
				"endpoint": "platform_core.api.bulk.start_import",
				"idempotency_key": active_key,
				"request_digest": "other-worker-digest",
				"status": "running",
				"lock_expires_at": self.clock + timedelta(seconds=120),
				"total_rows": 10,
				"succeeded_rows": 4,
				"failed_rows": 0,
			},
		)
		self.db.commit()
		return job_id


class TestCcP201BulkImport(unittest.TestCase):
	def test_cc_p201_a_valid_table_opens_job_and_stores_row_results(self):
		trial = CcP201TrialSite()
		key = str(uuid.uuid4())
		table_text = (
			"Sipariş Kodu;İl;Adet;Birim Fiyat;Teslim Tarihi;Acil\n"
			"SP-101;İzmir;3;1.234,50;13.11.2026;Evet\n"
			"SP-102;Ankara;1.250;45,00;2026-11-14;Hayır\n"  # noqa: RUF001
			"SP-103;Van;12;;15.11.2026;\n"
		)

		reply, headers = trial.call_start_import(table_text, idempotency_key=key)

		self.assertEqual(reply["doctype"], DOCTYPE)
		self.assertEqual(reply["status"], "done")
		self.assertEqual(reply["total_rows"], 3)
		self.assertEqual(reply["succeeded_rows"], 3)
		self.assertEqual(reply["failed_rows"], 0)
		self.assertEqual(reply["failed_row_keys"], [])
		self.assertNotIn("Idempotent-Replayed", headers)
		self.assertEqual(trial.db.count(JOB_DOCTYPE), 1)
		self.assertEqual(trial.db.count(ROW_DOCTYPE), 3)
		self.assertEqual(trial.db.count(DOCTYPE), 3)
		self.assertEqual([row["row"] for row in reply["rows"]], [1, 2, 3])
		self.assertTrue(
			all(row["status"] == "done" and row["result_doctype"] == DOCTYPE and row["result_name"] for row in reply["rows"])
		)

	def test_cc_p201_b_same_idempotency_key_opens_only_one_job(self):
		trial = CcP201TrialSite()
		key = str(uuid.uuid4())
		table_text = (
			"Sipariş Kodu,İl,Adet\n"
			"SP-201,Bursa,4\n"
			"SP-202,Trabzon,7\n"
		)

		first_reply, first_headers = trial.call_start_import(table_text, idempotency_key=key)
		second_reply, second_headers = trial.call_start_import(table_text, idempotency_key=key)

		self.assertEqual(trial.db.count(JOB_DOCTYPE), 1)
		self.assertEqual(trial.db.count(DOCTYPE), 2)
		self.assertEqual(first_reply["job"], second_reply["job"])
		self.assertEqual(first_reply["rows"], second_reply["rows"])
		self.assertNotIn("Idempotent-Replayed", first_headers)
		self.assertEqual(second_headers.get("Idempotent-Replayed"), "true")

		with self.assertRaises(trial.core.IdempotencyKeyReusedError):
			trial.call_start_import("Sipariş Kodu,İl,Adet\nSP-299,Konya,9\n", idempotency_key=key)
		self.assertEqual(trial.db.count(JOB_DOCTYPE), 1)
		self.assertEqual(trial.db.count(DOCTYPE), 2)

	def test_cc_p201_c_full_company_limit_queues_same_company_and_starts_other_company(self):
		trial = CcP201TrialSite(slots=2, per_company=1)
		running_job_id = trial.insert_running_job_in_db(site=COMPANY_A)

		company_a_key = str(uuid.uuid4())
		company_a_table = "Sipariş Kodu,Adet\nSP-301,2\nSP-302,5\n"
		waiting_reply, _initial_headers = trial.call_start_import(
			company_a_table,
			site=COMPANY_A,
			user=IMPORTER_A,
			idempotency_key=company_a_key,
		)

		self.assertEqual(waiting_reply["status"], "waiting")
		self.assertEqual(waiting_reply["total_rows"], 2)
		self.assertEqual(waiting_reply["succeeded_rows"], 0)
		self.assertEqual(waiting_reply["rows"], [])
		self.assertEqual(trial.db.count(DOCTYPE), 0)

		# Duplicate request while still waiting returns the same waiting job without opening another.
		replayed_waiting, waiting_headers = trial.call_start_import(
			company_a_table,
			site=COMPANY_A,
			user=IMPORTER_A,
			idempotency_key=company_a_key,
		)
		self.assertEqual(replayed_waiting["job"], waiting_reply["job"])
		self.assertEqual(replayed_waiting["status"], "waiting")
		self.assertEqual(waiting_headers.get("Idempotent-Replayed"), "true")
		self.assertEqual(trial.db.count(JOB_DOCTYPE, {"organization": COMPANY_A}), 2)

		# Company B is under its limit and one global worker slot is free, so Company B starts at once.
		company_b_key = str(uuid.uuid4())
		company_b_reply, _company_b_headers = trial.call_start_import(
			"Sipariş Kodu,Adet\nSP-401,8\n",
			site=COMPANY_B,
			user=IMPORTER_B,
			idempotency_key=company_b_key,
		)
		self.assertEqual(company_b_reply["status"], "done")
		self.assertEqual(company_b_reply["succeeded_rows"], 1)
		self.assertEqual(trial.db.count(DOCTYPE), 1)

		# Once Company A's running job finishes in PLT Bulk Job, Company A's waiting job can run.
		trial.db.set_value(JOB_DOCTYPE, running_job_id, {"status": "done", "lock_expires_at": None})
		trial.db.commit()
		finished_a_reply, _finished_a_headers = trial.call_start_import(
			company_a_table,
			site=COMPANY_A,
			user=IMPORTER_A,
			idempotency_key=company_a_key,
		)
		self.assertEqual(finished_a_reply["job"], waiting_reply["job"])
		self.assertEqual(finished_a_reply["status"], "done")
		self.assertEqual(finished_a_reply["succeeded_rows"], 2)
		self.assertEqual(trial.db.count(DOCTYPE), 3)

	def test_retry_failed_rows_reruns_only_failed_rows(self):
		trial = CcP201TrialSite()
		trial.failing_codes = {"SP-502"}
		key = str(uuid.uuid4())
		table_text = (
			"Sipariş Kodu,Adet\n"
			"SP-501,1\n"
			"SP-502,2\n"
			"SP-503,3\n"
		)

		first_reply, _first_headers = trial.call_start_import(table_text, idempotency_key=key)
		self.assertEqual(first_reply["status"], "partial")
		self.assertEqual((first_reply["succeeded_rows"], first_reply["failed_rows"]), (2, 1))
		self.assertEqual(trial.db.count(DOCTYPE), 2)
		initial_names = {
			row["row"]: row["result_name"]
			for row in first_reply["rows"]
			if row["status"] == "done"
		}
		self.assertEqual(sorted(initial_names), [1, 3])

		trial.insert_attempts.clear()
		trial.failing_codes.clear()
		retried_reply, _retried_headers = trial.call_retry_failed_rows(table_text, idempotency_key=key)

		self.assertEqual(trial.insert_attempts, ["SP-502"])
		self.assertEqual(retried_reply["job"], first_reply["job"])
		self.assertEqual(retried_reply["status"], "done")
		self.assertEqual((retried_reply["succeeded_rows"], retried_reply["failed_rows"]), (3, 0))
		self.assertEqual(trial.db.count(DOCTYPE), 3)
		after_names = {row["row"]: row["result_name"] for row in retried_reply["rows"]}
		self.assertEqual(after_names[1], initial_names[1])
		self.assertEqual(after_names[3], initial_names[3])
		self.assertTrue(after_names[2])

		# Calling retry_failed_rows again with a separate header key + job_key when 0 failed rows remain replays cleanly.
		trial.insert_attempts.clear()
		replayed_retry, retry_headers = trial.call_retry_failed_rows(
			table_text,
			idempotency_key=str(uuid.uuid4()),
			job_key=key,
		)
		self.assertEqual(trial.insert_attempts, [])
		self.assertEqual(replayed_retry["job"], first_reply["job"])
		self.assertEqual(retry_headers.get("Idempotent-Replayed"), "true")

		# Unknown job key raises DoesNotExistError without opening a new job.
		with self.assertRaises(trial.frappe.DoesNotExistError):
			trial.call_retry_failed_rows(table_text, idempotency_key=str(uuid.uuid4()))

	def test_in_progress_job_answers_conflict(self):
		trial = CcP201TrialSite()
		key = str(uuid.uuid4())
		table_text = "Sipariş Kodu,Adet\nSP-550,3\n"
		first_reply, _conflict_headers = trial.call_start_import(table_text, idempotency_key=key)
		trial.db.set_value(
			JOB_DOCTYPE,
			first_reply["job"],
			{"status": "running", "lock_expires_at": trial.clock + timedelta(seconds=120)},
		)
		trial.db.commit()

		with self.assertRaises(trial.core.IdempotencyInProgressError):
			trial.call_start_import(table_text, idempotency_key=key)

	def test_job_queue_counts_running_jobs_from_plt_bulk_job_across_workers(self):
		trial = CcP201TrialSite(slots=2, per_company=1)
		stack, _queue_headers = trial.context(site=COMPANY_A, user=IMPORTER_A)
		with stack:
			worker_one = trial.bulk_layer.job_queue("platform_core.api.bulk.start_import")
			worker_two = trial.bulk_layer.job_queue("platform_core.api.bulk.start_import")

			self.assertEqual(worker_one.submit(COMPANY_A, "job-a-1"), "running")
			# worker_two has a brand-new in-memory instance; it must see job-a-1 in PLT Bulk Job.
			self.assertEqual(worker_two.submit(COMPANY_A, "job-a-2"), "waiting")
			self.assertEqual(worker_two.submit(COMPANY_B, "job-b-1"), "running")
			self.assertEqual(worker_two.finish("job-a-1"), [(COMPANY_A, "job-a-2")])

	def test_permission_and_preview_checks_guard_both_endpoints(self):
		trial = CcP201TrialSite()
		valid_table = "Sipariş Kodu,Adet\nSP-601,4\n"

		with self.assertRaises(trial.frappe.PermissionError):
			trial.call_start_import(valid_table, user=VIEWER_A, idempotency_key=str(uuid.uuid4()))

		with self.assertRaises(trial.frappe.PermissionError):
			trial.call_start_import(valid_table, doctype="Unknown DocType", idempotency_key=str(uuid.uuid4()))

		with self.assertRaises(trial.frappe.PermissionError):
			trial.call_retry_failed_rows(valid_table, user=VIEWER_A, idempotency_key=str(uuid.uuid4()))

		with self.assertRaises(trial.core.IdempotencyKeyMissingError):
			trial.call_start_import(valid_table, idempotency_key="not-a-uuid")

		# Restricted permlevel=1 column and wrong integer type are rejected by preview_table rules.
		for invalid_table in (
			"Sipariş Kodu,Adet,Gizli Not\nSP-602,2,secret\n",
			"Sipariş Kodu,Adet\nSP-603,wrong\n",
			"Sipariş Kodu,Adet\n",
		):
			with self.subTest(invalid_table=invalid_table), self.assertRaises(trial.frappe.ValidationError):
				trial.call_start_import(invalid_table, idempotency_key=str(uuid.uuid4()))

		self.assertEqual(trial.db.count(JOB_DOCTYPE), 0)
		self.assertEqual(trial.db.count(DOCTYPE), 0)


if __name__ == "__main__":
	unittest.main()
