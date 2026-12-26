# SPDX-License-Identifier: MIT
"""CC-P254: normalize plain-text fields to Unicode NFC before save and count legacy non-NFC rows.

Expected behaviour comes from task CC-P254:

- Shared `doc_events["*"]["validate"]` entry normalizes `Data`, `Small Text`, `Text` and `Long Text`
  fields to Unicode NFC on parent and child rows.
- `Code`, `Password` and `JSON` fields are never modified.
- Unique plain-text field validation uses the NFC value.
- A hand-started bench command (`count-unnormalized-text`) and HTTP endpoint
  (`platform_core.api.meta.count_unnormalized_text`) count legacy non-NFC fields and records
  without modifying records or emitting stored field text.
- CC-P254-A: decomposed `Istanbul` (`I\\u0307stanbul`) is saved and stored in NFC (`\\u0130stanbul`).
- CC-P254-B: a unique field already holds composed `Cicek` (`\\u00c7i\\u00e7ek`); saving decomposed
  `C\\u0327ic\\u0327ek` is rejected with a uniqueness error.
- CC-P254-C: decomposed text saved into a `Code` field is stored unchanged.
- CC-P254-D: the count command finds a legacy decomposed record, counts it and leaves it unchanged.

Each test creates an isolated `CCP254TrialSite` sandbox with synthetic records and no shared state.
"""

import ast
import contextlib
import importlib
import importlib.util
import io
import json
import sys
import types
import unicodedata
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
HOOKS_FILE = PACKAGE / "hooks.py"
VALIDATE_HOOK_PATH = "platform_core.shell.text_normalization.normalize_document_text"
DECOMPOSED_ISTANBUL = "I\u0307stanbul"
COMPOSED_ISTANBUL = "\u0130stanbul"
DECOMPOSED_CICEK = "C\u0327ic\u0327ek"
COMPOSED_CICEK = "\u00c7i\u00e7ek"
TRIAL_DOCTYPE = "CCP254 Trial Entry"
TRIAL_CHILD_DOCTYPE = "CCP254 Trial Note"


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class StandInPermissionError(PermissionError):
	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class StandInTimestampMismatchError(StandInValidationError):
	http_status_code = 409


class StandInUniqueValidationError(StandInValidationError):
	pass


def _module(name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(name)
	created.__dict__.update(attributes)
	return created


def _passthrough_decorator(*_args, **_kwargs):
	return lambda fn: fn


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when running outside a Frappe bench."""
	frappe_utils = _module("frappe.utils", cint=int, get_system_timezone=lambda: "Europe/Istanbul")
	frappe_mod = _module(
		"frappe",
		whitelist=_passthrough_decorator,
		_=lambda text, context=None: text,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		TimestampMismatchError=StandInTimestampMismatchError,
		UniqueValidationError=StandInUniqueValidationError,
		flags=SimpleNamespace(in_install=False, in_migrate=False, in_patch=False),
		local=SimpleNamespace(response={}, response_headers={}, form_dict={}),
		form_dict={},
		utils=frappe_utils,
	)
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_passthrough_decorator),
		"frappe.model": _module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			get_permitted_fields=None,
		),
		"frappe.desk": _module("frappe.desk"),
		"frappe.desk.desktop": _module("frappe.desk.desktop", get_workspaces=None),
		"frappe.desk.doctype": _module("frappe.desk.doctype"),
		"frappe.desk.doctype.sidebar": _module("frappe.desk.doctype.sidebar"),
		"frappe.desk.doctype.sidebar.sidebar": _module(
			"frappe.desk.doctype.sidebar.sidebar",
			SidebarContext=object,
			get_navigable_modules=None,
			resolve_sidebar=None,
		),
		"frappe.desk.utils": _module("frappe.desk.utils", is_item_allowed=None),
		"frappe.locale": _module(
			"frappe.locale",
			get_date_format=None,
			get_first_day_of_the_week=None,
			get_time_format=None,
		),
		"frappe.translate": _module("frappe.translate", get_all_languages=None),
		"redis": _module("redis"),
		"redis.exceptions": _module("redis.exceptions", ConnectionError=OSError, TimeoutError=TimeoutError),
		"pydantic": _module(
			"pydantic",
			BaseModel=type(
				"BaseModel",
				(),
				{
					"__init_subclass__": classmethod(lambda cls, **kw: None),
					"model_validate": classmethod(lambda cls, query: cls()),
				},
			),
			ConfigDict=lambda **kw: kw,
			Field=lambda *a, **kw: kw.get("default"),
			ValidationError=ValueError,
		),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _module(
			"platform_core.shell.http",
			conditional_response=lambda payload, _user, _compact: payload,
			no_store=lambda: None,
			require_session=lambda: "admin@cc-p254.test",
		),
		"platform_core.shell.metadata": _module(
			"platform_core.shell.metadata",
			check_required=None,
			compact_metadata=None,
			get_doctype=None,
			shared_schema=None,
		),
		"platform_core.shell.metadata_policy": _module(
			"platform_core.shell.metadata_policy",
			validate_mobile_policy=None,
		),
		"platform_core.shell.calculation": _module("platform_core.shell.calculation", calculate=None),
		"platform_core.shell.collection": _module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _module(
			"platform_core.shell.list_export", export_list=None, read_query=None
		),
		"platform_core.subscription": _module(
			"platform_core.subscription", require_export=lambda _doctype: None
		),
	}


def _load_modules():
	target_names = (
		"platform_core.shell.text_normalization",
		"platform_core.shell.api",
		"platform_core.shell.record_edit",
		"platform_core.version_check",
		"platform_core.api.meta",
		"platform_core.api.collection",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in target_names]
	stand_ins = _stand_ins()
	if importlib.util.find_spec("pydantic") is not None:
		del stand_ins["pydantic"]
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in target_names]


(
	text_normalization,
	shell_api,
	record_edit,
	version_check,
	meta_api,
	collection_api,
) = _load_modules()


def _load_commands_module():
	"""Load `platform_core/commands.py` with click and bench context stand-ins."""

	def click_command(command_name):
		def register(fn):
			fn.name = command_name
			fn.callback = fn
			return fn

		return register

	click_mod = _module(
		"click",
		command=click_command,
		option=lambda *_a, **_k: (lambda fn: fn),
		echo=print,
	)
	bench_mod = _module(
		"frappe.commands",
		pass_context=lambda fn: fn,
		get_site=lambda context: context.sites[0],
	)
	spec = importlib.util.spec_from_file_location("platform_core_commands_cc_p254", PACKAGE / "commands.py")
	loaded = importlib.util.module_from_spec(spec)
	with patch.dict(
		sys.modules,
		{"click": click_mod, "frappe.commands": bench_mod, "frappe": _module("frappe")},
	):
		spec.loader.exec_module(loaded)
	return loaded


def _registered_wildcard_validate_hooks() -> list[str]:
	tree = ast.parse(HOOKS_FILE.read_text(encoding="utf-8"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(
			isinstance(target, ast.Name) and target.id == "doc_events" for target in node.targets
		):
			events = ast.literal_eval(node.value)
			return list(events["*"]["validate"])
	raise AssertionError("hooks.py has no doc_events assignment")


class FieldSpec(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	def __init__(
		self,
		name: str,
		fields: list[FieldSpec],
		*,
		istable: int = 0,
		issingle: int = 0,
		is_virtual: int = 0,
		autoname: str = "",
	):
		self.name = name
		self.fields = list(fields)
		self.istable = istable
		self.issingle = issingle
		self.is_virtual = is_virtual
		self.autoname = autoname

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_masked_fields(self, parenttype=None):
		return []


class StoredRow(dict):
	__getattr__ = dict.get


class TrialDocument:
	"""Synthetic Frappe Document running the real wildcard validate hook and autoname sync."""

	def __init__(
		self,
		site: "CCP254TrialSite",
		doctype: str,
		fields: dict,
		*,
		name: str | None = None,
		is_local: bool = True,
		children: list["TrialDocument"] | None = None,
	):
		self._site = site
		self.doctype = doctype
		self.meta = site.metas[doctype]
		self.name = name
		self._is_local = is_local
		self._children = list(children or [])
		self.flags = SimpleNamespace(ignore_permissions=False, ignore_links=False)
		self.modified = fields.get("modified", datetime(2026, 12, 26, 12, 0, 0))
		self._cells = {
			key: cell
			for key, cell in fields.items()
			if key not in {"doctype", "name", "modified"}
		}

	def is_new(self) -> bool:
		return self._is_local

	def get(self, key: str, default=None):
		if key == "__islocal":
			return self._is_local
		if key == "name":
			return self.name
		if key == "modified":
			return self.modified
		return self._cells.get(key, default)

	def set(self, key: str, cell) -> None:
		if key == "name":
			self.name = cell
			return
		self._cells[key] = cell

	def __getattr__(self, key: str):
		if key in self._cells:
			return self._cells[key]
		raise AttributeError(key)

	def get_all_children(self) -> list["TrialDocument"]:
		return list(self._children)

	def check_permission(self, permission_type: str) -> None:
		if not self._site.has_permission(self.doctype, permission_type):
			raise StandInPermissionError("Permission denied")

	def update(self, changed_fields: dict) -> None:
		for key, cell in changed_fields.items():
			self.set(key, cell)

	def _set_new_name(self) -> None:
		autoname = self.meta.autoname or ""
		if autoname.startswith("field:"):
			source_field = autoname.removeprefix("field:").strip()
			candidate = self.get(source_field)
			if isinstance(candidate, str) and candidate.strip():
				self.name = candidate.strip()
		if not self.name:
			self.name = f"{self.doctype}-{self._site.next_sequence()}"

	def _sync_autoname_field(self) -> None:
		"""Mirror `Document._sync_autoname_field` (`frappe/model/document.py:3284`)."""
		autoname = self.meta.autoname or ""
		_prefix, _sep, fieldname = autoname.partition("field:")
		if fieldname and self.name and self.name != self.get(fieldname):
			self.set(fieldname, self.name)

	def insert(self) -> "TrialDocument":
		self._is_local = True
		self._set_new_name()
		for child in self._children:
			child._is_local = True
			child._set_new_name()
		self._site.run_wildcard_validate(self)
		self._sync_autoname_field()
		self._site.persist_insert(self)
		for child in self._children:
			self._site.persist_insert(child)
		self._is_local = False
		return self

	def save(self) -> "TrialDocument":
		if self._is_local or not self.name:
			return self.insert()
		self._site.run_wildcard_validate(self)
		self._sync_autoname_field()
		self._site.persist_update(self)
		return self


class CCP254TrialSite:
	"""Isolated cc-p254 trial site simulating MariaDB utf8mb4_unicode_ci storage without NFC folding."""

	def __init__(
		self,
		site_name: str = "cc-p254.localhost",
		*,
		user: str = "admin@cc-p254.test",
		roles: tuple[str, ...] = ("System Manager", "Website User"),
		autoname: str = "",
	):
		self.site_name = site_name
		self.user = user
		self.roles = set(roles)
		self._sequence = 0
		self.write_operations: list[tuple] = []
		self.metas: dict[str, FakeMeta] = {
			TRIAL_DOCTYPE: FakeMeta(
				TRIAL_DOCTYPE,
				[
					FieldSpec(fieldname="city", fieldtype="Data", unique=0, read_only=0, permlevel=0),
					FieldSpec(
						fieldname="flower_name", fieldtype="Data", unique=1, read_only=0, permlevel=0
					),
					FieldSpec(
						fieldname="short_summary",
						fieldtype="Small Text",
						unique=0,
						read_only=0,
						permlevel=0,
					),
					FieldSpec(
						fieldname="body_text", fieldtype="Text", unique=0, read_only=0, permlevel=0
					),
					FieldSpec(
						fieldname="detailed_notes",
						fieldtype="Long Text",
						unique=0,
						read_only=0,
						permlevel=0,
					),
					FieldSpec(
						fieldname="source_snippet", fieldtype="Code", unique=0, read_only=0, permlevel=0
					),
					FieldSpec(
						fieldname="credential_text",
						fieldtype="Password",
						unique=0,
						read_only=0,
						permlevel=0,
					),
					FieldSpec(
						fieldname="raw_payload", fieldtype="JSON", unique=0, read_only=0, permlevel=0
					),
				],
				autoname=autoname,
			),
			TRIAL_CHILD_DOCTYPE: FakeMeta(
				TRIAL_CHILD_DOCTYPE,
				[
					FieldSpec(fieldname="note_line", fieldtype="Data", unique=0, read_only=0, permlevel=0),
					FieldSpec(fieldname="script_line", fieldtype="Code", unique=0, read_only=0, permlevel=0),
				],
				istable=1,
			),
		}
		self.tables: dict[str, dict[str, StoredRow]] = {
			TRIAL_DOCTYPE: {},
			TRIAL_CHILD_DOCTYPE: {},
		}
		self.singles: dict[tuple[str, str], object] = {}
		self.response: dict = {}
		self.response_headers: dict = {}
		self.form_dict: dict = {}
		self.messages: list[str] = []
		self.frappe = SimpleNamespace(
			local=SimpleNamespace(
				site=site_name,
				response=self.response,
				response_headers=self.response_headers,
				form_dict=self.form_dict,
			),
			session=SimpleNamespace(user=user),
			flags=SimpleNamespace(in_install=False, in_migrate=False, in_patch=False),
			form_dict=self.form_dict,
			PermissionError=StandInPermissionError,
			ValidationError=StandInValidationError,
			TimestampMismatchError=StandInTimestampMismatchError,
			UniqueValidationError=StandInUniqueValidationError,
			_=lambda text, context=None: text,
			throw=self._throw,
			clear_messages=self.messages.clear,
			only_for=self._only_for,
			has_permission=self.has_permission,
			get_roles=lambda target_user=None: list(self.roles) if (target_user or self.user) != "Guest" else ["Guest"],
			get_meta=lambda doctype: self.metas[doctype],
			get_all=self._get_all,
			get_doc=self._get_doc,
			db=SimpleNamespace(
				exists=self._db_exists,
				table_exists=lambda doctype: doctype in self.tables,
				get_single_value=lambda doctype, fieldname: self.singles.get((doctype, fieldname)),
				set_value=self._unexpected_write,
				delete=self._unexpected_write,
				commit=self._unexpected_write,
			),
			init=lambda site: None,
			connect=lambda: None,
			destroy=lambda: None,
		)

	def next_sequence(self) -> int:
		self._sequence += 1
		return self._sequence

	def _unexpected_write(self, *args, **kwargs) -> None:
		self.write_operations.append(("db_write", args, kwargs))

	@staticmethod
	def _throw(message, exc=StandInValidationError):
		error_cls = exc if isinstance(exc, type) and issubclass(exc, BaseException) else StandInValidationError
		raise error_cls(message)

	def _only_for(self, allowed_roles, message=False) -> None:
		if self.user == "Guest":
			raise StandInPermissionError("Permission denied")
		required = {allowed_roles} if isinstance(allowed_roles, str) else set(allowed_roles)
		if self.roles.isdisjoint(required):
			raise StandInPermissionError("Permission denied")

	def has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None) -> bool:
		caller = user or self.user
		if caller == "Guest":
			return False
		if doctype == "User" and ptype == "read":
			return doc in (None, caller)
		if doctype == "DocType":
			return "System Manager" in self.roles
		return bool(self.roles - {"Guest"})

	def _db_exists(self, doctype: str, name=None) -> bool:
		if doctype == "DocType":
			return name in self.metas
		if isinstance(name, str):
			return name in self.tables.get(doctype, {})
		return False

	def seed_raw_row(self, doctype: str, name: str, **columns) -> StoredRow:
		"""Insert a pre-existing legacy row directly into storage without running validate hooks."""
		stored = StoredRow(
			name=name,
			modified=datetime(2026, 12, 20, 9, 30, 0),
			**columns,
		)
		self.tables[doctype][name] = stored
		return stored

	def run_wildcard_validate(self, doc: TrialDocument) -> None:
		self.assert_hook_registered()
		text_normalization.normalize_document_text(doc)

	@staticmethod
	def assert_hook_registered() -> None:
		if VALIDATE_HOOK_PATH not in _registered_wildcard_validate_hooks():
			raise AssertionError(f"{VALIDATE_HOOK_PATH} is missing from hooks.py doc_events['*']['validate']")

	def _check_database_constraints(self, doc: TrialDocument, *, is_insert: bool) -> None:
		table = self.tables[doc.doctype]
		if is_insert and doc.name in table:
			cause = Exception(1062, "Duplicate entry for key 'PRIMARY'")
			raise StandInUniqueValidationError(doc.doctype, doc.name, cause)
		for field in doc.meta.fields:
			if not field.get("unique"):
				continue
			candidate = doc.get(field.fieldname)
			if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
				continue
			for existing_name, existing_row in table.items():
				if not is_insert and existing_name == doc.name:
					continue
				# Like MariaDB utf8mb4_unicode_ci without Unicode normalization, distinct code-point
				# sequences (NFC vs NFD) only collide at the DB layer when normalized beforehand.
				if existing_row.get(field.fieldname) == candidate:
					cause = Exception(1062, f"Duplicate entry for key '{field.fieldname}'")
					raise StandInUniqueValidationError(doc.doctype, doc.name or "", cause)

	def persist_insert(self, doc: TrialDocument) -> None:
		self._check_database_constraints(doc, is_insert=True)
		self.write_operations.append(("insert", doc.doctype, doc.name))
		self.tables[doc.doctype][doc.name] = StoredRow(
			name=doc.name,
			modified=doc.modified,
			**dict(doc._cells),
		)

	def persist_update(self, doc: TrialDocument) -> None:
		self._check_database_constraints(doc, is_insert=False)
		self.write_operations.append(("update", doc.doctype, doc.name))
		doc.modified = doc.modified + timedelta(seconds=5)
		self.tables[doc.doctype][doc.name] = StoredRow(
			name=doc.name,
			modified=doc.modified,
			**dict(doc._cells),
		)

	def _get_doc(self, doctype: str, name: str, for_update: bool = False) -> TrialDocument:
		stored = self.tables[doctype][name]
		return TrialDocument(self, doctype, dict(stored), name=name, is_local=False)

	@staticmethod
	def _row_matches(row: StoredRow, filters: dict | None) -> bool:
		for key, condition in (filters or {}).items():
			cell = row.get(key)
			if isinstance(condition, tuple):
				operator, operand = condition
				if operator == "in" and cell not in operand:
					return False
				if operator == "!=" and cell == operand:
					return False
				if operator == ">" and not (cell is not None and str(cell) > str(operand)):
					return False
			elif cell != condition:
				return False
		return True

	def _get_all(
		self,
		doctype: str,
		filters=None,
		fields=None,
		order_by: str | None = None,
		limit: int | None = None,
		limit_page_length: int | None = None,
		**kwargs,
	) -> list[StoredRow]:
		if doctype == "DocType":
			source_rows = [
				StoredRow(name=meta.name, is_virtual=meta.is_virtual, issingle=meta.issingle)
				for meta in self.metas.values()
			]
		else:
			source_rows = list(self.tables.get(doctype, {}).values())
		matched = [row for row in source_rows if self._row_matches(row, filters)]
		if order_by == "name asc":
			matched.sort(key=lambda row: str(row["name"]))
		effective_limit = limit if limit is not None else limit_page_length
		if isinstance(effective_limit, int) and effective_limit > 0:
			matched = matched[:effective_limit]
		selected_fields = fields or ["name"]
		return [StoredRow({col: row.get(col) for col in selected_fields}) for row in matched]

	def activate(self) -> contextlib.ExitStack:
		stack = contextlib.ExitStack()
		for target_mod in (
			text_normalization,
			record_edit,
			version_check,
			meta_api,
			collection_api,
		):
			stack.enter_context(patch.object(target_mod, "frappe", self.frappe))
		stack.enter_context(
			patch.object(
				record_edit,
				"get_permitted_fields",
				lambda doctype, **kw: [field.fieldname for field in self.metas[doctype].fields],
			)
		)
		stack.enter_context(
			patch.dict(record_edit.error_response_service.__globals__, {"frappe": self.frappe})
		)
		stack.enter_context(patch.object(collection_api, "require_session", lambda: self.user))
		return stack


class TestCCP254UnicodeNFCNormalization(unittest.TestCase):
	def test_wildcard_validate_hook_is_registered_once(self):
		validate_hooks = _registered_wildcard_validate_hooks()
		self.assertEqual(validate_hooks.count(VALIDATE_HOOK_PATH), 1)

	def test_cc_p254_a_decomposed_istanbul_is_saved_in_nfc(self):
		self.assertNotEqual(DECOMPOSED_ISTANBUL, COMPOSED_ISTANBUL)
		self.assertEqual(unicodedata.normalize("NFC", DECOMPOSED_ISTANBUL), COMPOSED_ISTANBUL)

		site = CCP254TrialSite("cc-p254-a.localhost")
		with site.activate():
			child = TrialDocument(
				site,
				TRIAL_CHILD_DOCTYPE,
				{"note_line": f"Sube: {DECOMPOSED_ISTANBUL}", "script_line": DECOMPOSED_ISTANBUL},
			)
			record = TrialDocument(
				site,
				TRIAL_DOCTYPE,
				{
					"city": DECOMPOSED_ISTANBUL,
					"short_summary": f"Kisa: {DECOMPOSED_ISTANBUL}",
					"body_text": f"Metin: {DECOMPOSED_ISTANBUL}",
					"detailed_notes": f"Uzun: {DECOMPOSED_ISTANBUL}",
				},
				children=[child],
			)
			record.insert()

			stored = site.tables[TRIAL_DOCTYPE][record.name]
			self.assertEqual(stored["city"], COMPOSED_ISTANBUL)
			self.assertEqual(stored["short_summary"], f"Kisa: {COMPOSED_ISTANBUL}")
			self.assertEqual(stored["body_text"], f"Metin: {COMPOSED_ISTANBUL}")
			self.assertEqual(stored["detailed_notes"], f"Uzun: {COMPOSED_ISTANBUL}")

			stored_child = site.tables[TRIAL_CHILD_DOCTYPE][child.name]
			self.assertEqual(stored_child["note_line"], f"Sube: {COMPOSED_ISTANBUL}")

			# Exercise the versioned collection.save_record HTTP entry point too.
			site.form_dict.update(
				doctype=TRIAL_DOCTYPE,
				name=record.name,
				version=str(stored["modified"]),
				values={"city": f"{DECOMPOSED_ISTANBUL} Merkez"},
			)
			save_fn = getattr(collection_api.save_record, "__wrapped__", collection_api.save_record)
			save_fn()
			self.assertEqual(
				site.tables[TRIAL_DOCTYPE][record.name]["city"],
				f"{COMPOSED_ISTANBUL} Merkez",
			)

	def test_cc_p254_b_decomposed_cicek_in_unique_field_is_rejected(self):
		self.assertNotEqual(DECOMPOSED_CICEK, COMPOSED_CICEK)
		self.assertEqual(unicodedata.normalize("NFC", DECOMPOSED_CICEK), COMPOSED_CICEK)

		site = CCP254TrialSite("cc-p254-b.localhost")
		with site.activate():
			first = TrialDocument(site, TRIAL_DOCTYPE, {"flower_name": COMPOSED_CICEK})
			first.insert()

			second = TrialDocument(site, TRIAL_DOCTYPE, {"flower_name": DECOMPOSED_CICEK})
			with self.assertRaises(StandInUniqueValidationError):
				second.insert()
			self.assertEqual(len(site.tables[TRIAL_DOCTYPE]), 1)

			# Also verify rejection through collection.save_record on an existing second record.
			editable = TrialDocument(site, TRIAL_DOCTYPE, {"flower_name": "Lale"})
			editable.insert()
			site.form_dict.update(
				doctype=TRIAL_DOCTYPE,
				name=editable.name,
				version=str(site.tables[TRIAL_DOCTYPE][editable.name]["modified"]),
				values={"flower_name": DECOMPOSED_CICEK},
			)
			save_fn = getattr(collection_api.save_record, "__wrapped__", collection_api.save_record)
			with self.assertRaises(StandInValidationError):
				save_fn()
			self.assertEqual(site.response.get("field_error"), {"fieldname": "flower_name", "code": "unique"})
			self.assertEqual(site.tables[TRIAL_DOCTYPE][editable.name]["flower_name"], "Lale")

	def test_cc_p254_b_autoname_field_and_legacy_decomposed_unique_row_are_rejected(self):
		autoname_site = CCP254TrialSite("cc-p254-b-autoname.localhost", autoname="field:flower_name")
		with autoname_site.activate():
			created = TrialDocument(autoname_site, TRIAL_DOCTYPE, {"flower_name": DECOMPOSED_CICEK})
			created.insert()
			self.assertEqual(created.name, COMPOSED_CICEK)
			self.assertEqual(autoname_site.tables[TRIAL_DOCTYPE][COMPOSED_CICEK]["flower_name"], COMPOSED_CICEK)

			duplicate = TrialDocument(autoname_site, TRIAL_DOCTYPE, {"flower_name": DECOMPOSED_CICEK})
			with self.assertRaises(StandInUniqueValidationError):
				duplicate.insert()

		legacy_site = CCP254TrialSite("cc-p254-b-legacy.localhost")
		legacy_site.seed_raw_row(TRIAL_DOCTYPE, "LEGACY-1", flower_name=DECOMPOSED_CICEK)
		with legacy_site.activate():
			incoming = TrialDocument(legacy_site, TRIAL_DOCTYPE, {"flower_name": COMPOSED_CICEK})
			with self.assertRaises(StandInUniqueValidationError):
				incoming.insert()

	def test_cc_p254_c_code_password_and_json_fields_keep_decomposed_text(self):
		raw_code = f"const city = '{DECOMPOSED_ISTANBUL}';"
		raw_credential = f"key-{DECOMPOSED_CICEK}"
		raw_json = json.dumps({"label": DECOMPOSED_ISTANBUL}, ensure_ascii=False)

		site = CCP254TrialSite("cc-p254-c.localhost")
		with site.activate():
			record = TrialDocument(
				site,
				TRIAL_DOCTYPE,
				{
					"city": DECOMPOSED_ISTANBUL,
					"source_snippet": raw_code,
					"credential_text": raw_credential,
					"raw_payload": raw_json,
				},
			)
			record.insert()

			stored = site.tables[TRIAL_DOCTYPE][record.name]
			self.assertEqual(stored["city"], COMPOSED_ISTANBUL)
			self.assertEqual(stored["source_snippet"], raw_code)
			self.assertEqual(stored["credential_text"], raw_credential)
			self.assertEqual(stored["raw_payload"], raw_json)

			# Verify collection.save_record also leaves Code, Password and JSON untouched.
			updated_code = f"return '{DECOMPOSED_CICEK}';"
			site.form_dict.update(
				doctype=TRIAL_DOCTYPE,
				name=record.name,
				version=str(stored["modified"]),
				values={"source_snippet": updated_code},
			)
			save_fn = getattr(collection_api.save_record, "__wrapped__", collection_api.save_record)
			save_fn()
			self.assertEqual(site.tables[TRIAL_DOCTYPE][record.name]["source_snippet"], updated_code)

	def test_cc_p254_d_count_command_and_http_endpoint_count_legacy_record_without_modifying_it(self):
		site = CCP254TrialSite("cc-p254-d.localhost")
		site.seed_raw_row(
			TRIAL_DOCTYPE,
			"OLD-0001",
			city=DECOMPOSED_ISTANBUL,
			short_summary=COMPOSED_ISTANBUL,
			source_snippet=DECOMPOSED_CICEK,
			credential_text=DECOMPOSED_CICEK,
			raw_payload=json.dumps({"city": DECOMPOSED_ISTANBUL}, ensure_ascii=False),
		)
		site.seed_raw_row(
			TRIAL_DOCTYPE,
			"CLEAN-0002",
			city=COMPOSED_ISTANBUL,
			short_summary=COMPOSED_CICEK,
			source_snippet=DECOMPOSED_ISTANBUL,
		)

		expected_report = {
			"field_count": 1,
			"record_count": 1,
			"fields": [
				{
					"doctype": TRIAL_DOCTYPE,
					"fieldname": "city",
					"fieldtype": "Data",
					"record_count": 1,
				}
			],
		}

		with site.activate():
			endpoint_fn = getattr(
				meta_api.count_unnormalized_text, "__wrapped__", meta_api.count_unnormalized_text
			)
			http_report = endpoint_fn()
			self.assertEqual(http_report, expected_report)
			self.assertEqual(site.response_headers.get("Cache-Control"), "private, no-store")

			commands_mod = _load_commands_module()
			command_by_name = {cmd.name: cmd for cmd in commands_mod.commands}
			self.assertIn("count-unnormalized-text", command_by_name)
			shell_pkg = importlib.import_module("platform_core.shell")
			with (
				patch.object(commands_mod, "frappe", site.frappe),
				patch.dict(sys.modules, {"platform_core.shell.text_normalization": text_normalization}),
				patch.object(shell_pkg, "text_normalization", text_normalization, create=True),
				contextlib.redirect_stdout(io.StringIO()) as captured_stdout,
			):
				command_by_name["count-unnormalized-text"].callback(
					SimpleNamespace(sites=[site.site_name]),
					doctype=None,
				)
			cli_output = captured_stdout.getvalue().strip()
			self.assertEqual(json.loads(cli_output), expected_report)

			# Neither HTTP nor CLI output may contain record identifiers or stored field text.
			for serialized in (json.dumps(http_report, ensure_ascii=False), cli_output):
				self.assertNotIn("OLD-0001", serialized)
				self.assertNotIn("CLEAN-0002", serialized)
				self.assertNotIn(DECOMPOSED_ISTANBUL, serialized)
				self.assertNotIn(COMPOSED_ISTANBUL, serialized)
				self.assertNotIn(DECOMPOSED_CICEK, serialized)

			# The legacy record stays untouched and zero writes occurred.
			self.assertEqual(site.tables[TRIAL_DOCTYPE]["OLD-0001"]["city"], DECOMPOSED_ISTANBUL)
			self.assertEqual(site.write_operations, [])

	def test_count_endpoint_denies_guest_and_non_system_manager(self):
		endpoint_fn = getattr(
			meta_api.count_unnormalized_text, "__wrapped__", meta_api.count_unnormalized_text
		)
		for user, roles in (
			("Guest", ("Guest",)),
			("member@cc-p254.test", ("Website User", "Employee")),
		):
			with self.subTest(user=user):
				site = CCP254TrialSite("cc-p254-auth.localhost", user=user, roles=roles)
				site.seed_raw_row(TRIAL_DOCTYPE, "OLD-0001", city=DECOMPOSED_ISTANBUL)
				with site.activate(), self.assertRaises(StandInPermissionError) as caught:
					endpoint_fn()
				self.assertEqual(getattr(caught.exception, "http_status_code", None), 403)
				self.assertEqual(site.write_operations, [])

	def test_oop_services_accept_constructor_injected_collaborators(self):
		with self.assertRaises(TypeError):
			text_normalization.DocumentTextNormalizer(unique_store=object())
		with self.assertRaises(TypeError):
			text_normalization.UnnormalizedTextCounter(scan_source=object())

		class MemoryScanSource:
			def list_doctypes(self, doctype=None):
				return ["Synthetic Entry"]

			def text_fields_of(self, doctype):
				return False, [("title", "Data"), ("notes", "Long Text")]

			def iter_records(self, doctype, fieldnames, *, is_single=False):
				return [
					("ROW-1", {"title": DECOMPOSED_ISTANBUL, "notes": DECOMPOSED_CICEK}),
					("ROW-2", {"title": COMPOSED_ISTANBUL, "notes": "Plain ASCII"}),
				]

		counter = text_normalization.UnnormalizedTextCounter(scan_source=MemoryScanSource())
		report = counter.count().to_dict()
		self.assertEqual(report["field_count"], 2)
		self.assertEqual(report["record_count"], 1)
		self.assertEqual(
			report["fields"],
			[
				{"doctype": "Synthetic Entry", "fieldname": "title", "fieldtype": "Data", "record_count": 1},
				{
					"doctype": "Synthetic Entry",
					"fieldname": "notes",
					"fieldtype": "Long Text",
					"record_count": 1,
				},
			],
		)


@unittest.skipUnless(REAL_FRAPPE, "Live Frappe and MariaDB bench integration test.")
class TestCCP254LiveSiteDatabase(unittest.TestCase):
	"""End-to-end check on a live Frappe site backed by MariaDB utf8mb4 / utf8mb4_unicode_ci."""

	LIVE_DOCTYPE = "PLT CCP254 Trial Record"

	def setUp(self):
		import frappe

		self.live_frappe = frappe
		self.previous_user = frappe.session.user
		frappe.set_user("Administrator")
		if not frappe.db.exists("DocType", self.LIVE_DOCTYPE):
			doctype_doc = frappe.get_doc(
				{
					"doctype": "DocType",
					"name": self.LIVE_DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "hash",
					"description": "Temporary CC-P254 Unicode NFC trial record.",
					"fields": [
						{
							"fieldname": "city",
							"fieldtype": "Data",
							"label": "City",
							"description": "City name.",
						},
						{
							"fieldname": "unique_title",
							"fieldtype": "Data",
							"label": "Unique Title",
							"unique": 1,
							"description": "Unique title.",
						},
						{
							"fieldname": "script_code",
							"fieldtype": "Code",
							"label": "Script Code",
							"description": "Raw code text.",
						},
					],
					"permissions": [{"role": "System Manager", "read": 1, "write": 1, "create": 1, "delete": 1}],
				}
			)
			doctype_doc.insert()

	def tearDown(self):
		frappe = self.live_frappe
		try:
			if frappe.db.exists("DocType", self.LIVE_DOCTYPE):
				for existing_name in frappe.get_all(self.LIVE_DOCTYPE, pluck="name", limit=200):
					frappe.delete_doc(self.LIVE_DOCTYPE, existing_name, force=True)
				frappe.delete_doc("DocType", self.LIVE_DOCTYPE, force=True)
		finally:
			frappe.set_user(self.previous_user)

	def test_live_mariadb_nfc_unique_code_and_counter(self):
		frappe = self.live_frappe
		saved = frappe.get_doc(
			{
				"doctype": self.LIVE_DOCTYPE,
				"city": DECOMPOSED_ISTANBUL,
				"unique_title": COMPOSED_CICEK,
				"script_code": DECOMPOSED_ISTANBUL,
			}
		).insert()

		stored_city, stored_code = frappe.db.get_value(
			self.LIVE_DOCTYPE, saved.name, ["city", "script_code"]
		)
		self.assertEqual(stored_city, COMPOSED_ISTANBUL)
		self.assertEqual(stored_code, DECOMPOSED_ISTANBUL)

		duplicate = frappe.get_doc(
			{
				"doctype": self.LIVE_DOCTYPE,
				"city": "Ankara",
				"unique_title": DECOMPOSED_CICEK,
			}
		)
		with self.assertRaises(frappe.UniqueValidationError):
			duplicate.insert()

		# Simulate a legacy row written before NFC normalization existed.
		frappe.db.set_value(
			self.LIVE_DOCTYPE, saved.name, "city", DECOMPOSED_ISTANBUL, update_modified=False
		)
		frappe.local.form_dict = frappe._dict({"doctype": self.LIVE_DOCTYPE})
		report = meta_api.count_unnormalized_text(doctype=self.LIVE_DOCTYPE)
		self.assertEqual(
			report,
			{
				"field_count": 1,
				"record_count": 1,
				"fields": [
					{
						"doctype": self.LIVE_DOCTYPE,
						"fieldname": "city",
						"fieldtype": "Data",
						"record_count": 1,
					}
				],
			},
		)
		# The counter must not rewrite the legacy value.
		self.assertEqual(frappe.db.get_value(self.LIVE_DOCTYPE, saved.name, "city"), DECOMPOSED_ISTANBUL)


if __name__ == "__main__":
	unittest.main()
