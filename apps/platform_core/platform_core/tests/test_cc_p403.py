# SPDX-License-Identifier: MIT
"""CC-P403: verify Turkish alphabetical order across page boundaries and prevent order breaks.

Exercises the product HTTP entry point `platform_core.api.collection.list_records` on both a
real bench test site (`test-cc-p403.localhost`) and a lightweight stand-in boundary when no
bench virtualenv is active:

- CC-P403-A: 61 synthetic records with `C`, `C-cedilla`, `I`, `I-dot`, `dotless-i`, `i`, `S`
  and `S-cedilla` read in 20-row pages match an independent Turkish alphabetical reference
  with no missing or duplicate rows.
- CC-P403-B: equal Turkish names sorted in ascending and descending directions resolve ties
  deterministically across re-reads while preserving filters and record permissions.
- CC-P403-C: large list pagination records query count, duration and fetched row count without
  loading the whole table into memory, and refuses hidden, restricted or masked sort fields.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
import types
import typing
import unicodedata
import unittest
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]


def _has_real_package(package_name: str) -> bool:
	loaded = sys.modules.get(package_name)
	if loaded is not None:
		return hasattr(loaded, "__path__") or getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec(package_name) is not None


REAL_FRAPPE = _has_real_package("frappe")
HAS_PYDANTIC = _has_real_package("pydantic")
HAS_PYPIKA = _has_real_package("pypika")


class PermissionDeniedError(PermissionError):
	http_status_code = 403


class ValidationFailedError(ValueError):
	http_status_code = 400


class MissingDocumentError(LookupError):
	http_status_code = 404


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _pydantic_stand_in() -> types.ModuleType:
	"""Minimal pydantic boundary when running outside a bench virtualenv."""

	class StandInValidationError(ValueError):
		pass

	class FieldSpec:
		def __init__(self, default=None, ge=None, le=None, max_length=None):
			self.default = default
			self.ge = ge
			self.le = le
			self.max_length = max_length

	class StringConstraints:
		def __init__(self, strip_whitespace=False, min_length=None, max_length=None, pattern=None):
			self.strip_whitespace = strip_whitespace
			self.min_length = min_length
			self.max_length = max_length
			self.pattern = re.compile(pattern) if isinstance(pattern, str) else pattern

	def config_dict(**entries):
		return dict(entries)

	def field_builder(default=None, ge=None, le=None, max_length=None):
		return FieldSpec(default=default, ge=ge, le=le, max_length=max_length)

	def _validate_annotated(raw_arg, annotation):
		origin = typing.get_origin(annotation)
		args = typing.get_args(annotation)
		if origin is typing.Union or isinstance(annotation, types.UnionType):
			for branch in args:
				if branch is type(None):
					if raw_arg is None:
						return None
					continue
				try:
					return _validate_annotated(raw_arg, branch)
				except StandInValidationError:
					continue
			raise StandInValidationError("Union validation failed.")
		if origin is typing.Literal:
			if raw_arg not in args:
				raise StandInValidationError("Literal validation failed.")
			return raw_arg
		if origin is typing.Annotated:
			checked = _validate_annotated(raw_arg, args[0])
			for constraint in args[1:]:
				if isinstance(constraint, StringConstraints) and isinstance(checked, str):
					if constraint.strip_whitespace:
						checked = checked.strip()
					if constraint.min_length is not None and len(checked) < constraint.min_length:
						raise StandInValidationError("String shorter than min_length.")
					if constraint.max_length is not None and len(checked) > constraint.max_length:
						raise StandInValidationError("String longer than max_length.")
					if constraint.pattern is not None and not constraint.pattern.fullmatch(checked):
						raise StandInValidationError("String does not match pattern.")
			return checked
		if annotation is str:
			if not isinstance(raw_arg, str):
				raise StandInValidationError("Expected string.")
			return raw_arg
		if annotation is int:
			if isinstance(raw_arg, bool):
				raise StandInValidationError("Boolean is not a valid integer query parameter.")
			if isinstance(raw_arg, int):
				return raw_arg
			if isinstance(raw_arg, str) and re.fullmatch(r"[+-]?[0-9]+", raw_arg.strip()):
				return int(raw_arg.strip())
			raise StandInValidationError("Expected integer.")
		return raw_arg

	class BaseModel:
		model_config: dict = {}

		def __init__(self, **fields):
			for base in reversed(self.__class__.__mro__):
				for attr_name, attr_entry in base.__dict__.items():
					if isinstance(attr_entry, FieldSpec):
						setattr(self, attr_name, attr_entry.default)
			for key, entry in fields.items():
				setattr(self, key, entry)

		@classmethod
		def model_validate(cls, incoming):
			if not isinstance(incoming, dict):
				raise StandInValidationError("Expected parameter mapping.")
			annotations = {}
			defaults = {}
			for base in reversed(cls.__mro__):
				annotations.update(getattr(base, "__annotations__", {}))
				for attr_name, attr_entry in base.__dict__.items():
					if attr_name in annotations:
						defaults[attr_name] = attr_entry
			if cls.model_config.get("extra") == "forbid":
				if set(incoming) - set(annotations):
					raise StandInValidationError("Extra parameters are forbidden.")
			validated = {}
			for field_key, annotation in annotations.items():
				spec = defaults.get(field_key, ...)
				field_spec = spec if isinstance(spec, FieldSpec) else None
				if field_key in incoming:
					candidate = _validate_annotated(incoming[field_key], annotation)
				elif field_spec is not None:
					candidate = field_spec.default
				elif spec is not ...:
					candidate = spec
				else:
					raise StandInValidationError(f"Missing required field {field_key}.")
				if field_spec is not None and candidate is not None:
					if field_spec.ge is not None and candidate < field_spec.ge:
						raise StandInValidationError("Below minimum.")
					if field_spec.le is not None and candidate > field_spec.le:
						raise StandInValidationError("Above maximum.")
				validated[field_key] = candidate
			return cls(**validated)

	return _build_module(
		"pydantic",
		BaseModel=BaseModel,
		ConfigDict=config_dict,
		Field=field_builder,
		StringConstraints=StringConstraints,
		ValidationError=StandInValidationError,
	)


def _pypika_stand_in() -> dict[str, types.ModuleType]:
	"""Minimal PyPika AST boundary supporting `Term`, `CustomFunction`, `Lower` and `Order`."""

	class Order:
		asc = "ASC"
		desc = "DESC"

	class Term:
		def as_(self, alias: str):
			self.alias = alias
			return self

		def get_sql(self, **_kwargs) -> str:
			raise NotImplementedError

	class ValueWrapper(Term):
		def __init__(self, literal):
			self.value = literal

		def get_sql(self, **_kwargs) -> str:
			if self.value is None:
				return "NULL"
			escaped = str(self.value).replace("\\", "\\\\").replace("'", "''")
			return f"'{escaped}'"

	class ColumnTerm(Term):
		def __init__(self, table_name: str, column_name: str):
			self.table_name = table_name
			self.column_name = column_name

		def get_sql(self, **_kwargs) -> str:
			return f"`{self.table_name}`.`{self.column_name}`"

	class TableRef:
		def __init__(self, table_name: str):
			self._table_name = table_name

		def get_sql(self, **_kwargs) -> str:
			return f"`{self._table_name}`"

		def __getitem__(self, column_name: str) -> ColumnTerm:
			return ColumnTerm(self._table_name, column_name)

		def __getattr__(self, column_name: str) -> ColumnTerm:
			return ColumnTerm(self._table_name, column_name)

	class FunctionTerm(Term):
		def __init__(self, fn_name: str, *args):
			self.name = fn_name
			self.args = [arg if isinstance(arg, Term) else ValueWrapper(arg) for arg in args]

		def get_sql(self, **kwargs) -> str:
			rendered = ",".join(arg.get_sql(**kwargs) for arg in self.args)
			return f"{self.name}({rendered})"

	class Lower(FunctionTerm):
		def __init__(self, term):
			super().__init__("LOWER", term)

	def custom_function(fn_name: str, param_names=None):
		del param_names
		return lambda *args: FunctionTerm(fn_name, *args)

	class AnalyticFunction(Term):
		def __init__(self, *_args, **_kwargs):
			pass

		def over(self, *_args, **_kwargs):
			return self

	functions_mod = _build_module(
		"pypika.functions",
		Count=lambda *args: FunctionTerm("COUNT", *args),
		Sum=lambda *args: FunctionTerm("SUM", *args),
		Avg=lambda *args: FunctionTerm("AVG", *args),
		Lower=Lower,
	)
	terms_mod = _build_module(
		"pypika.terms",
		AnalyticFunction=AnalyticFunction,
		CustomFunction=custom_function,
		Function=FunctionTerm,
		Term=Term,
		ValueWrapper=ValueWrapper,
	)
	root_mod = _build_module(
		"pypika",
		CustomFunction=custom_function,
		Order=Order,
		Table=TableRef,
		functions=functions_mod,
		terms=terms_mod,
	)
	return {
		"pypika": root_mod,
		"pypika.functions": functions_mod,
		"pypika.terms": terms_mod,
	}


def _stand_ins() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda fn: fn

	frappe_stand_in = _build_module(
		"frappe",
		whitelist=passthrough_decorator,
		_=lambda text, context=None: text,
		PermissionError=PermissionDeniedError,
		ValidationError=ValidationFailedError,
		DoesNotExistError=MissingDocumentError,
		TimestampMismatchError=ValidationFailedError,
	)
	frappe_utils = _build_module(
		"frappe.utils",
		cstr=lambda raw: "" if raw is None else str(raw),
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: "2026-12-27 12:00:00",
	)
	api_pkg = _build_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	modules = {
		"frappe": frappe_stand_in,
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.model": _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break", "HTML", "Button"),
			numeric_fieldtypes=("Int", "Long Int", "Float", "Currency", "Percent"),
			get_permitted_fields=None,
		),
		"frappe.model.document": _build_module("frappe.model.document", get_controller=lambda doctype: None),
		"frappe.permissions": _build_module(
			"frappe.permissions", has_permission=None, is_system_user=lambda user: False
		),
		"frappe.utils": frappe_utils,
		"frappe.utils.csvutils": _build_module("frappe.utils.csvutils", build_csv_response=None),
		"requests": _build_module("requests", post=None, RequestException=OSError),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http", conditional_response=None, no_store=None, require_session=None
		),
		"platform_core.shell.cache": _build_module(
			"platform_core.shell.cache",
			BOOTSTRAP_KEY_PREFIX="platform_core:shell:bootstrap:v4:",
			forget_user_bootstrap=lambda user: None,
			permission_version=lambda: "ccp403-perm-v1",
		),
		"platform_core.shell.bootstrap": _build_module(
			"platform_core.shell.bootstrap",
			compact_bootstrap=lambda payload: payload,
			get_bootstrap=lambda user: {},
		),
	}
	if not HAS_PYDANTIC:
		modules["pydantic"] = _pydantic_stand_in()
	if not HAS_PYPIKA:
		modules.update(_pypika_stand_in())
	return modules


def _load_modules():
	target_names = (
		"pypika",
		"platform_core.shell.field_purpose",
		"platform_core.shell.session_locale",
		"platform_core.shell.collection",
		"platform_core.shell.list_export",
		"platform_core.api.collection",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return [importlib.import_module("frappe"), *(importlib.import_module(name) for name in target_names)]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_in_map = _stand_ins()
	previous = {key: sys.modules[key] for key in stand_in_map if key in sys.modules}
	sys.modules.update(stand_in_map)
	try:
		return [stand_in_map["frappe"], *(importlib.import_module(name) for name in target_names)]
	finally:
		for key in stand_in_map:
			if key in previous:
				sys.modules[key] = previous[key]
			else:
				sys.modules.pop(key, None)


(
	frappe_mod,
	pypika_mod,
	field_purpose_mod,
	session_locale_mod,
	collection_mod,
	list_export_mod,
	collection_api,
	company_limit_mod,
) = _load_modules()


# Independent Turkish reference rule from TDK 29-letter order plus ASCII digits and Q/W/X.
# Never imported from the module under test (rule D-1).
_REFERENCE_TR_ORDER = "0123456789abc\u00e7defg\u011fh\u0131ijklmno\u00f6pqrs\u015ftu\u00fcvwxyz"
_REFERENCE_TR_INDEX = {char: index for index, char in enumerate(_REFERENCE_TR_ORDER)}
_REFERENCE_CIRCUMFLEX = str.maketrans({"\u00e2": "a", "\u00ee": "i", "\u00fb": "u"})


def independent_turkish_key(raw_text: str) -> tuple[tuple[int, int], ...]:
	"""Independent Turkish alphabetical key derived directly from specification rules."""
	composed = unicodedata.normalize("NFC", raw_text)
	turkic_lower = composed.replace("\u0130", "i").replace("I", "\u0131").lower()
	folded = unicodedata.normalize("NFC", turkic_lower.casefold()).translate(_REFERENCE_CIRCUMFLEX)
	fallback_rank = len(_REFERENCE_TR_INDEX)
	return tuple((_REFERENCE_TR_INDEX.get(ch, fallback_rank), ord(ch)) for ch in folded)


def _mariadb_unicode_ci_weight(raw_text: object) -> tuple:
	"""Simulate MariaDB default `utf8mb4_unicode_ci` table collation where C==C-cedilla and S==S-cedilla."""
	if raw_text is None:
		return (0, ())
	text = str(raw_text)
	weights = []
	for ch in text:
		if ch == "\u0131":
			# In default UCA root `utf8mb4_unicode_ci`, dotless-i sorts after Latin `i`.
			weights.append(("i~",))
			continue
		decomposed = "".join(
			part for part in unicodedata.normalize("NFD", ch.casefold()) if not unicodedata.combining(part)
		)
		weights.append((decomposed,))
	return (1, tuple(weights))


def _eval_pypika_term(term, row: dict) -> tuple:
	"""Evaluate a PyPika `ORDER BY` term against one stored row in the stand-in MariaDB double."""
	collation = getattr(term, "_collation", None)
	inner_term = getattr(term, "_term", None)
	if collation is not None and inner_term is not None:
		raw_val = _eval_raw_value(inner_term, row)
		if raw_val is None:
			return (0, "")
		if collation == "utf8mb4_nopad_bin":
			return (1, str(raw_val))
		return _mariadb_unicode_ci_weight(raw_val)
	raw_val = _eval_raw_value(term, row)
	return _mariadb_unicode_ci_weight(raw_val)


def _eval_raw_value(term, row: dict):
	if hasattr(term, "column_name"):
		return row.get(term.column_name)
	if hasattr(term, "alias") and hasattr(term, "name") and not hasattr(term, "args"):
		return row.get(term.name)
	if hasattr(term, "value") and not hasattr(term, "args"):
		return term.value
	fn_name = getattr(term, "name", None)
	args = getattr(term, "args", None)
	if isinstance(fn_name, str) and isinstance(args, list):
		upper_fn = fn_name.upper()
		evaluated = [_eval_raw_value(arg, row) for arg in args]
		if any(part is None for part in evaluated):
			return None
		if upper_fn == "LOWER":
			# MariaDB `LOWER` on `utf8mb4_nopad_bin` applies Unicode simple lowercasing.
			return str(evaluated[0]).lower()
		if upper_fn == "REPLACE":
			return str(evaluated[0]).replace(str(evaluated[1]), str(evaluated[2]))
		if upper_fn == "REGEXP_REPLACE":
			pattern, replacement = str(evaluated[1]), str(evaluated[2])
			flags = 0
			if pattern.startswith("(?s)"):
				flags |= re.DOTALL
				pattern = pattern[4:]
			py_repl = re.sub(r"\\([0-9]+)", r"\\\1", replacement)
			return re.sub(pattern, py_repl, str(evaluated[0]), flags=flags)
	if hasattr(term, "_term"):
		return _eval_raw_value(term._term, row)
	if isinstance(term, str):
		return row.get(term)
	raise AssertionError(f"Unsupported stand-in SQL term: {term!r}")


class _StandInQueryBuilder:
	"""Permission-filtered stand-in `QueryBuilder` returned when `get_list(..., run=False)` is used."""

	def __init__(
		self,
		sandbox: CCP403StandInSandbox,
		*,
		doctype: str,
		selected_fields: list[str],
		matched_rows: list[dict],
		limit_start: int,
		limit_page_length: int,
	):
		self._sandbox = sandbox
		self._doctype = doctype
		self._fields_list = list(selected_fields)
		self._matched_rows = list(matched_rows)
		self._limit_start = limit_start
		self._limit_page_length = limit_page_length
		self._order_specs: list[tuple[object, bool]] = []
		self._from = [pypika_mod.Table(f"tab{doctype}")]

	def orderby(self, *terms, order=None) -> _StandInQueryBuilder:
		cloned = _StandInQueryBuilder(
			self._sandbox,
			doctype=self._doctype,
			selected_fields=self._fields_list,
			matched_rows=self._matched_rows,
			limit_start=self._limit_start,
			limit_page_length=self._limit_page_length,
		)
		cloned._order_specs = list(self._order_specs)
		is_desc = str(order or "ASC").upper() == "DESC"
		for term in terms:
			cloned._order_specs.append((term, is_desc))
		return cloned

	def run(self, as_dict: bool = True, **_kwargs) -> list:
		self._sandbox.executed_queries += 1
		ordered = list(self._matched_rows)
		for term, is_desc in reversed(self._order_specs):
			ordered.sort(
				key=lambda row, active_term=term: _eval_pypika_term(active_term, row),
				reverse=is_desc,
			)
		page = ordered[self._limit_start : self._limit_start + self._limit_page_length]
		self._sandbox.rows_materialized += len(page)
		if as_dict:
			return [{col: row.get(col) for col in self._fields_list} for row in page]
		return [tuple(row.get(col) for col in self._fields_list) for row in page]


class _FakeField(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class _FakeMeta:
	def __init__(self, doctype_name: str, field_defs: list[dict]):
		self.name = doctype_name
		self.module = "Shell"
		self.istable = 0
		self.issingle = 0
		self.is_virtual = 0
		self.title_field = "title"
		self.autoname = "hash"
		defaults = {
			"permlevel": 0,
			"read_only": 0,
			"hidden": 0,
			"in_list_view": 1,
			"options": None,
			"mask": 0,
		}
		self.fields = [_FakeField(**{**defaults, **entry}) for entry in field_defs]
		self._permissions = [
			SimpleNamespace(role="CC P403 Reader", permlevel=0, read=1, write=0, if_owner=0),
			SimpleNamespace(role="CC P403 Privileged", permlevel=0, read=1, write=1, if_owner=0),
			SimpleNamespace(role="CC P403 Privileged", permlevel=1, read=1, write=1, if_owner=0),
		]

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_valid_columns(self) -> list[str]:
		return ["name", "creation", "modified", "owner", "modified_by", *(f.fieldname for f in self.fields)]

	def get_permissions(self):
		return list(self._permissions)

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		del permission_type, parenttype, user
		return [0]

	def get_masked_fields(self, parenttype=None):
		del parenttype
		return [field for field in self.fields if field.get("mask")]


class CCP403StandInSandbox:
	"""Isolated stand-in MariaDB (`utf8mb4_unicode_ci`) company site for bench-free test runs."""

	DOCTYPE = "CC P403 Directory Entry"
	READER_USER = "cc-p403-reader@example.test"
	PRIVILEGED_USER = "cc-p403-privileged@example.test"

	def __init__(
		self,
		records: list[dict],
		*,
		allowed_scopes_by_user: dict[str, set[str]] | None = None,
		conf: dict | None = None,
		user_language: str = "tr-TR",
		autoname: str = "hash",
	):
		self.meta = _FakeMeta(
			self.DOCTYPE,
			[
				{"fieldname": "title", "fieldtype": "Data", "label": "Title"},
				{"fieldname": "department", "fieldtype": "Data", "label": "Department"},
				{"fieldname": "access_scope", "fieldtype": "Data", "label": "Access Scope"},
				{"fieldname": "hidden_note", "fieldtype": "Data", "label": "Hidden Note", "hidden": 1},
				{"fieldname": "internal_note", "fieldtype": "Data", "label": "Internal Note", "permlevel": 1},
				{"fieldname": "masked_code", "fieldtype": "Data", "label": "Masked Code", "mask": 1},
				{"fieldname": "tax_identity", "fieldtype": "Data", "label": "Tax Identity"},
				{"fieldname": "audit_only_tag", "fieldtype": "Data", "label": "Audit Only Tag"},
			],
		)
		self.meta.autoname = autoname
		self.records = [dict(row) for row in records]
		self.allowed_scopes_by_user = dict(allowed_scopes_by_user or {})
		self.user_roles = {
			self.READER_USER: ["CC P403 Reader"],
			self.PRIVILEGED_USER: ["CC P403 Reader", "CC P403 Privileged"],
		}
		self.user_language = user_language
		self.conf = {
			"shell_field_sensitivity": {
				self.DOCTYPE: {
					"tax_identity": {
						"visible_tail_digits": 2,
						"unmasked_roles": ["CC P403 Privileged"],
					}
				}
			},
			"shell_field_purposes": {
				self.DOCTYPE: {
					"audit_only_tag": ["export"],
				}
			},
			**(conf or {}),
		}
		self.executed_queries = 0
		self.rows_materialized = 0

	def reset_counters(self) -> None:
		self.executed_queries = 0
		self.rows_materialized = 0

	def _permitted_fields(
		self, doctype, parenttype=None, user=None, permission_type="read", ignore_virtual=True
	):
		del parenttype, permission_type, ignore_virtual
		if doctype != self.meta.name:
			return []
		roles = set(self.user_roles.get(user or "", ()))
		max_level = 1 if "CC P403 Privileged" in roles else 0
		allowed = [f.fieldname for f in self.meta.fields if (f.permlevel or 0) <= max_level]
		return ["name", "creation", "modified", "owner", "modified_by", *allowed]

	@staticmethod
	def _matches_conditions(row: dict, conditions: list) -> bool:
		if isinstance(conditions, dict):
			conditions = [[k, "=", v] for k, v in conditions.items()]
		for condition in conditions or []:
			fieldname, operator, operand = condition[-3:]
			val = row.get(fieldname)
			op = str(operator).lower()
			if op == "=" and val != operand:
				return False
			if op == "!=" and val == operand:
				return False
			if op == "in" and val not in operand:
				return False
			if op == "like":
				pattern = "^" + re.escape(str(operand)).replace("%", ".*") + "$"
				if not re.match(pattern, str(val or ""), flags=re.IGNORECASE):
					return False
		return True

	def _parse_legacy_order(self, order_by: str | None) -> list[tuple[str, bool]]:
		if not order_by:
			return [("creation", True)]
		parsed = []
		for raw_part in order_by.split(","):
			tokens = raw_part.strip().replace("`", "").split()
			col = tokens[0].split(".")[-1]
			is_desc = len(tokens) > 1 and tokens[1].lower() == "desc"
			parsed.append((col, is_desc))
		return parsed

	def call_list_records(self, user: str | None = None, *, observer=None, **query_params) -> list[dict]:
		active_user = user or self.READER_USER
		params = {"doctype": self.meta.name, **query_params}
		meta = self.meta
		table_cls = pypika_mod.Table

		def db_exists(doctype, target_name=None, cache=False):
			del cache
			if doctype == "DocType" and target_name == meta.name:
				return meta.name
			if doctype == meta.name:
				return any(r["name"] == target_name for r in self.records)
			return None

		def db_get_value(doctype, target_name, fieldname=None, **_kwargs):
			if doctype == "User" and fieldname == "language":
				return self.user_language
			return None

		def has_perm(doctype, ptype="read", doc=None, user=None, throw=False, **_kwargs):
			del ptype, doc
			account = user or active_user
			allowed = account in self.user_roles and doctype == meta.name
			if not allowed and throw:
				raise PermissionDeniedError("Permission denied")
			return allowed

		def get_list(
			doctype,
			fields=None,
			filters=None,
			order_by=None,
			limit_start=0,
			limit_page_length=20,
			parent_doctype=None,
			user=None,
			as_list=False,
			run=True,
		):
			del parent_doctype
			if doctype != meta.name:
				raise MissingDocumentError(doctype)
			account = user or active_user
			allowed_scopes = self.allowed_scopes_by_user.get(account)
			selected_fields = list(fields or ["name"])
			matched = []
			for row in self.records:
				if allowed_scopes is not None and row.get("access_scope") not in allowed_scopes:
					continue
				if not self._matches_conditions(row, filters or []):
					continue
				matched.append(row)
			if not run:
				return _StandInQueryBuilder(
					self,
					doctype=doctype,
					selected_fields=selected_fields,
					matched_rows=matched,
					limit_start=int(limit_start or 0),
					limit_page_length=int(limit_page_length or 20),
				)
			self.executed_queries += 1
			ordered = list(matched)
			for col, is_desc in reversed(self._parse_legacy_order(order_by)):
				ordered.sort(
					key=lambda record, column=col: (
						(1, str(record.get(column)))
						if column in {"creation", "modified"}
						else _mariadb_unicode_ci_weight(record.get(column))
					),
					reverse=is_desc,
				)
			sliced = ordered[int(limit_start or 0) : int(limit_start or 0) + int(limit_page_length or 20)]
			self.rows_materialized += len(sliced)
			if as_list:
				return [tuple(row.get(col) for col in selected_fields) for row in sliced]
			return [{col: row.get(col) for col in selected_fields} for row in sliced]

		def throw_err(message, exc_type=None):
			error_cls = exc_type or ValidationFailedError
			raise error_cls(message)

		fake_frappe = SimpleNamespace(
			conf=self.conf,
			session=SimpleNamespace(user=active_user),
			local=SimpleNamespace(site="test-cc-p403.localhost", form_dict=dict(params)),
			form_dict=dict(params),
			db=SimpleNamespace(
				db_type="mariadb",
				exists=db_exists,
				get_value=db_get_value,
				get_single_value=lambda *_a, **_k: "tr-TR",
				get_default=lambda *_a, **_k: None,
			),
			qb=SimpleNamespace(DocType=lambda dt: table_cls(f"tab{dt}")),
			get_meta=lambda name: meta if name == meta.name else None,
			get_roles=lambda account=None: list(self.user_roles.get(account or active_user, ())),
			get_hooks=lambda *_a, **_k: {},
			get_installed_apps=lambda **_k: ["frappe", "platform_core"],
			has_permission=has_perm,
			get_list=get_list,
			_=lambda text, context=None: text,
			throw=throw_err,
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			DoesNotExistError=MissingDocumentError,
		)
		with ExitStack() as stack:
			stack.enter_context(patch.object(collection_api, "frappe", fake_frappe))
			stack.enter_context(patch.object(collection_api, "require_session", return_value=active_user))
			stack.enter_context(patch.object(company_limit_mod, "enforce", lambda *_a, **_k: None))
			stack.enter_context(patch.object(collection_mod, "frappe", fake_frappe))
			stack.enter_context(patch.object(collection_mod, "get_permitted_fields", self._permitted_fields))
			stack.enter_context(patch.object(field_purpose_mod, "frappe", fake_frappe))
			stack.enter_context(patch.object(session_locale_mod, "frappe", fake_frappe))
			stack.enter_context(
				patch.object(list_export_mod, "list_rules_cover_record_rules", return_value=True)
			)
			if observer is not None and hasattr(collection_mod, "use_list_page_observer"):
				stack.enter_context(collection_mod.use_list_page_observer(observer))
			return collection_api.list_records()


class CCP403BenchSandbox:
	"""Real bench site adapter (`test-cc-p403.localhost`) using synthetic DocType and records."""

	SCOPE_DOCTYPE = "CC P403 Access Scope"
	DOCTYPE = "CC P403 Directory Entry"
	READER_ROLE = "CC P403 Reader"
	PRIVILEGED_ROLE = "CC P403 Privileged"
	READER_USER = "cc-p403-reader@example.test"
	PRIVILEGED_USER = "cc-p403-privileged@example.test"

	def __init__(
		self,
		test_case: unittest.TestCase,
		records: list[dict],
		*,
		allowed_scopes_by_user: dict[str, set[str]] | None = None,
	):
		if not getattr(frappe_mod.conf, "allow_tests", False):
			raise RuntimeError("Refusing to run CC-P403 synthetic fixtures when allow_tests is disabled.")
		self._test_case = test_case
		self.allowed_scopes_by_user = dict(allowed_scopes_by_user or {})
		self.executed_queries = 0
		self.rows_materialized = 0
		self._created_names: list[str] = []
		self._created_user_perms: list[str] = []
		self._ensure_schema()
		self._seed_records(records)
		self._configure_user_permissions()

	def _ensure_schema(self) -> None:
		frappe_mod.set_user("Administrator")
		for role_name in (self.READER_ROLE, self.PRIVILEGED_ROLE):
			if not frappe_mod.db.exists("Role", role_name):
				frappe_mod.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 0}).insert(
					ignore_permissions=True
				)
		if not frappe_mod.db.exists("DocType", self.SCOPE_DOCTYPE):
			frappe_mod.get_doc(
				{
					"doctype": "DocType",
					"name": self.SCOPE_DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "field:scope_code",
					"fields": [
						{
							"fieldname": "scope_code",
							"fieldtype": "Data",
							"label": "Scope Code",
							"reqd": 1,
							"unique": 1,
							"description": "Synthetic access scope identifier.",
						}
					],
					"permissions": [
						{"role": self.READER_ROLE, "read": 1},
						{"role": self.PRIVILEGED_ROLE, "read": 1, "write": 1, "create": 1},
					],
				}
			).insert(ignore_permissions=True)
		if frappe_mod.db.exists("DocType", self.DOCTYPE):
			existing_meta = frappe_mod.get_meta(self.DOCTYPE)
			scope_field = existing_meta.get_field("access_scope")
			hidden_field = existing_meta.get_field("hidden_note")
			if getattr(scope_field, "fieldtype", None) != "Link" or hidden_field is None:
				frappe_mod.delete_doc("DocType", self.DOCTYPE, force=True, ignore_permissions=True)
		if not frappe_mod.db.exists("DocType", self.DOCTYPE):
			frappe_mod.get_doc(
				{
					"doctype": "DocType",
					"name": self.DOCTYPE,
					"module": "Shell",
					"custom": 1,
					"autoname": "field:entry_code",
					"title_field": "title",
					"fields": [
						{
							"fieldname": "entry_code",
							"fieldtype": "Data",
							"label": "Entry Code",
							"reqd": 1,
							"unique": 1,
							"description": "Synthetic deterministic identifier for CC-P403.",
						},
						{
							"fieldname": "title",
							"fieldtype": "Data",
							"label": "Title",
							"in_list_view": 1,
							"description": "Synthetic Turkish display title.",
						},
						{
							"fieldname": "department",
							"fieldtype": "Data",
							"label": "Department",
							"in_list_view": 1,
							"description": "Synthetic department filter column.",
						},
						{
							"fieldname": "access_scope",
							"fieldtype": "Link",
							"options": self.SCOPE_DOCTYPE,
							"label": "Access Scope",
							"in_list_view": 1,
							"description": "Synthetic row permission scope.",
						},
						{
							"fieldname": "hidden_note",
							"fieldtype": "Data",
							"label": "Hidden Note",
							"hidden": 1,
							"description": "Hidden permlevel-0 synthetic field.",
						},
						{
							"fieldname": "internal_note",
							"fieldtype": "Data",
							"label": "Internal Note",
							"permlevel": 1,
							"description": "Privileged-only synthetic field.",
						},
						{
							"fieldname": "masked_code",
							"fieldtype": "Data",
							"label": "Masked Code",
							"mask": 1,
							"description": "Masked synthetic field.",
						},
						{
							"fieldname": "tax_identity",
							"fieldtype": "Data",
							"label": "Tax Identity",
							"description": "Sensitivity-masked synthetic field.",
						},
						{
							"fieldname": "audit_only_tag",
							"fieldtype": "Data",
							"label": "Audit Only Tag",
							"description": "Export-only purpose synthetic field.",
						},
					],
					"permissions": [
						{"role": self.READER_ROLE, "read": 1, "write": 0, "create": 0},
						{"role": self.PRIVILEGED_ROLE, "read": 1, "write": 1, "create": 1},
						{"role": self.PRIVILEGED_ROLE, "permlevel": 1, "read": 1, "write": 1},
					],
				}
			).insert(ignore_permissions=True)
		for email, roles in (
			(self.READER_USER, [self.READER_ROLE]),
			(self.PRIVILEGED_USER, [self.READER_ROLE, self.PRIVILEGED_ROLE]),
		):
			if not frappe_mod.db.exists("User", email):
				frappe_mod.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": "Synthetic",
						"last_name": "Tester",
						"language": "tr",
						"user_type": "Website User",
						"send_welcome_email": 0,
						"roles": [{"role": role_name} for role_name in roles],
					}
				).insert(ignore_permissions=True)
			else:
				frappe_mod.db.set_value("User", email, "language", "tr", update_modified=False)
		frappe_mod.clear_cache(doctype=self.DOCTYPE)
		frappe_mod.clear_cache(user=self.READER_USER)

	def _configure_user_permissions(self) -> None:
		frappe_mod.set_user("Administrator")
		frappe_mod.db.delete("User Permission", {"allow": self.SCOPE_DOCTYPE})
		for account, scopes in self.allowed_scopes_by_user.items():
			for scope_code in sorted(scopes):
				if not frappe_mod.db.exists(self.SCOPE_DOCTYPE, scope_code):
					frappe_mod.get_doc({"doctype": self.SCOPE_DOCTYPE, "scope_code": scope_code}).insert(
						ignore_permissions=True
					)
				perm_doc = frappe_mod.get_doc(
					{
						"doctype": "User Permission",
						"user": account,
						"allow": self.SCOPE_DOCTYPE,
						"for_value": scope_code,
						"apply_to_all_doctypes": 1,
					}
				).insert(ignore_permissions=True)
				self._created_user_perms.append(perm_doc.name)
			frappe_mod.clear_cache(user=account)

	def _seed_records(self, records: list[dict]) -> None:
		from frappe.utils import now_datetime

		frappe_mod.set_user("Administrator")
		frappe_mod.db.delete(self.DOCTYPE)
		seen_scopes = {str(row.get("access_scope", "public")) for row in records}
		for scope_code in sorted(seen_scopes):
			if not frappe_mod.db.exists(self.SCOPE_DOCTYPE, scope_code):
				frappe_mod.get_doc({"doctype": self.SCOPE_DOCTYPE, "scope_code": scope_code}).insert(
					ignore_permissions=True
				)
		now_ts = now_datetime()
		columns = [
			"name",
			"creation",
			"modified",
			"owner",
			"modified_by",
			"entry_code",
			"title",
			"department",
			"access_scope",
			"hidden_note",
			"internal_note",
			"masked_code",
			"tax_identity",
			"audit_only_tag",
		]
		values = []
		for row in records:
			rec_name = str(row["name"])
			self._created_names.append(rec_name)
			values.append(
				(
					rec_name,
					row.get("creation", now_ts),
					row.get("modified", now_ts),
					"Administrator",
					"Administrator",
					rec_name,
					row.get("title"),
					row.get("department", "Operasyon"),
					row.get("access_scope", "public"),
					row.get("hidden_note", "gizli-sira"),
					row.get("internal_note", "gizli-not"),
					row.get("masked_code", "M-991"),
					row.get("tax_identity", "90000000142"),
					row.get("audit_only_tag", "EXP-ONLY"),
				)
			)
		if values:
			frappe_mod.db.bulk_insert(self.DOCTYPE, columns, values)
		self._test_case.addCleanup(self._cleanup_records)

	def _cleanup_records(self) -> None:
		frappe_mod.set_user("Administrator")
		if self._created_user_perms:
			frappe_mod.db.delete("User Permission", {"name": ("in", self._created_user_perms)})
			frappe_mod.clear_cache(user=self.READER_USER)
		if self._created_names:
			frappe_mod.db.delete(self.DOCTYPE, {"name": ("in", self._created_names)})

	def reset_counters(self) -> None:
		self.executed_queries = 0
		self.rows_materialized = 0

	def call_list_records(self, user: str | None = None, *, observer=None, **query_params) -> list[dict]:
		active_user = user or self.READER_USER
		params = {"doctype": self.DOCTYPE, **query_params}
		previous_user = getattr(frappe_mod.session, "user", "Administrator")
		previous_form = dict(getattr(frappe_mod, "form_dict", {}) or {})
		base_conf = dict(getattr(frappe_mod, "conf", {}) or {})
		patched_conf = {
			**base_conf,
			"shell_field_sensitivity": {
				self.DOCTYPE: {
					"tax_identity": {
						"visible_tail_digits": 2,
						"unmasked_roles": [self.PRIVILEGED_ROLE],
					}
				}
			},
			"shell_field_purposes": {
				self.DOCTYPE: {
					"audit_only_tag": ["export"],
				}
			},
		}
		real_sql = frappe_mod.db.sql
		target_table = f"`tab{self.DOCTYPE}`"

		def counting_sql(query, *args, **kwargs):
			rows = real_sql(query, *args, **kwargs)
			is_target_select = (
				isinstance(query, str)
				and target_table in query
				and query.lstrip().upper().startswith("SELECT")
			)
			if is_target_select:
				self.executed_queries += 1
				if isinstance(rows, (list, tuple)):
					self.rows_materialized += len(rows)
			return rows

		frappe_mod.set_user(active_user)
		frappe_mod.local.form_dict = frappe_mod._dict(params)
		frappe_mod.form_dict = frappe_mod.local.form_dict
		try:
			with ExitStack() as stack:
				stack.enter_context(patch.dict(frappe_mod.conf, patched_conf, clear=False))
				stack.enter_context(patch.object(collection_api, "require_session", return_value=active_user))
				stack.enter_context(patch.object(company_limit_mod, "enforce", lambda *_a, **_k: None))
				stack.enter_context(patch.object(frappe_mod.db, "sql", counting_sql))
				if observer is not None and hasattr(collection_mod, "use_list_page_observer"):
					stack.enter_context(collection_mod.use_list_page_observer(observer))
				entry = getattr(collection_api.list_records, "__wrapped__", collection_api.list_records)
				while hasattr(entry, "__wrapped__"):
					entry = entry.__wrapped__
				return entry()
		finally:
			frappe_mod.local.form_dict = frappe_mod._dict(previous_form)
			frappe_mod.form_dict = frappe_mod.local.form_dict
			frappe_mod.set_user(previous_user)


def _make_sandbox(
	test_case: unittest.TestCase,
	records: list[dict],
	*,
	allowed_scopes_by_user: dict[str, set[str]] | None = None,
):
	if REAL_FRAPPE:
		return CCP403BenchSandbox(
			test_case,
			records,
			allowed_scopes_by_user=allowed_scopes_by_user,
		)
	return CCP403StandInSandbox(
		records,
		allowed_scopes_by_user=allowed_scopes_by_user,
	)


SYNTHETIC_61_TITLES: tuple[str, ...] = (
	"Candan Kaya",
	"caner ayd\u0131n",
	"Cansu Y\u0131ld\u0131z",
	"Cemal Arslan",
	"cemile ko\u00e7",
	"Cemre Polat",
	"Cengiz Aksoy",
	"Ceren \u00d6zt\u00fcrk",
	"Cevdet Kurt",
	"Ceyda \u015een",
	"Ceyhun Erdem",
	"\u00c7a\u011fatay Demir",
	"\u00e7a\u011fla y\u0131lmaz",
	"\u00c7a\u011flar Tekin",
	"\u00c7a\u011fr\u0131 Bulut",
	"\u00c7etin Karaca",
	"\u00e7i\u00e7ek do\u011fan",
	"\u00c7i\u011fdem Acar",
	"\u00c7\u0131nar Yal\u00e7\u0131n",
	"\u00c7olpan G\u00fcler",
	"\u00c7orum \u015eubesi",
	"I\u011fd\u0131r Deposu",
	"Ilgaz Ak\u0131n",
	"Ilg\u0131n Boz",
	"Il\u0131ca Merkezi",
	"Irmak \u00c7elik",
	"Isparta Birimi",
	"I\u015f\u0131k Toprak",
	"I\u015f\u0131l Ekinci",
	"I\u015f\u0131lay Mutlu",
	"\u0131l\u0131k r\u00fczgar",
	"\u0131lg\u0131m tan",
	"\u0131rmak su",
	"\u0131s\u0131tma hatt\u0131",
	"\u0131\u015f\u0131l g\u00fcne\u015f",
	"\u0131\u015f\u0131lt\u0131 at\u00f6lyesi",
	"\u0130brahim Korkmaz",
	"\u0130clal Yavuz",
	"\u0130dil Yaman",
	"\u0130hsan Sezer",
	"\u0130layda K\u0131l\u0131\u00e7",
	"\u0130lhan \u00c7etin",
	"\u0130lker Uysal",
	"\u0130nci Bayram",
	"\u0130pek Soylu",
	"\u0130zmir Ofisi",
	"ibrahim duman",
	"idris kaplan",
	"iklim enerji",
	"ilknur bal",
	"imran kaya",
	"inan\u00e7 g\u00fcnd\u00fcz",
	"Sabri Eren",
	"Sadiye Avc\u0131",
	"Salih Ta\u015f",
	"Samsun Liman\u0131",
	"Selim \u00dcnsal",
	"ufuk s\u00f6nmez",
	"Sinop \u0130skelesi",
	"\u015eahin Beyaz",
	"\u015eeyma Aktaş",
)


class TestCCP403CrossPageTurkishOrdering(unittest.TestCase):
	"""Verify cross-page Turkish alphabetical ordering, deterministic tie resolution and query bounds."""

	def test_cc_p403_a_sixty_one_turkish_records_keep_order_across_twenty_row_pages(self):
		"""CC-P403-A: 61 synthetic records across 20-row pages match the independent Turkish reference."""
		titles = list(SYNTHETIC_61_TITLES)
		# Replace index 57 so every entry starts with C, C-cedilla, I, dotless-i, I-dot, i, S or S-cedilla.
		titles[57] = "\u015eule Aydo\u011fan"
		self.assertEqual(len(titles), 61)
		required_initials = {"C", "\u00c7", "I", "\u0130", "\u0131", "i", "S", "\u015e"}
		observed_initials = {entry[0] for entry in titles}
		self.assertTrue(required_initials.issubset(observed_initials))

		# Shuffle deterministic record IDs relative to alphabetical titles so neither insertion
		# order nor primary-key order accidentally coincides with Turkish alphabetical order.
		records = [
			{
				"name": f"CCP403-A-{((idx * 19) % 61) + 1:03d}",
				"title": title_text,
				"department": "Operasyon",
				"access_scope": "public",
			}
			for idx, title_text in enumerate(titles)
		]
		sandbox = _make_sandbox(self, records)

		for direction in ("asc", "desc"):
			with self.subTest(direction=direction):
				page_lengths = []
				combined_rows: list[dict] = []
				for start in (0, 20, 40, 60):
					page = sandbox.call_list_records(
						fields=json.dumps(["name", "title"]),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					page_lengths.append(len(page))
					combined_rows.extend(page)

				self.assertEqual(page_lengths, [20, 20, 20, 1])
				returned_ids = [row["name"] for row in combined_rows]
				self.assertEqual(len(returned_ids), 61)
				self.assertEqual(len(set(returned_ids)), 61)

				# Independent Turkish reference: primary Turkish key in `direction`, tie-broken by `name asc`.
				expected = sorted(records, key=lambda record: record["name"])
				expected.sort(
					key=lambda record: independent_turkish_key(record["title"]),
					reverse=(direction == "desc"),
				)
				self.assertEqual(
					[(row["name"], row["title"]) for row in combined_rows],
					[(row["name"], row["title"]) for row in expected],
				)

	def test_cc_p403_b_equal_names_resolve_ties_stably_in_both_directions_with_filters_and_permissions(self):
		"""CC-P403-B: equal Turkish names resolve ties stably while keeping filters and permissions."""
		# 26 permitted rows in `Operasyon` (crossing the 20-row page boundary!) plus filtered-out
		# rows in `Finans` and unpermitted rows in `restricted`.
		equal_clusters = [
			("CCP403-B-03", "\u00e7a\u011fla"),
			("CCP403-B-01", "\u00c7a\u011fla"),
			("CCP403-B-02", "\u00c7A\u011eLA"),
			("CCP403-B-06", "cem"),
			("CCP403-B-04", "Cem"),
			("CCP403-B-05", "CEM"),
			("CCP403-B-09", "\u0131\u015f\u0131k"),
			("CCP403-B-07", "I\u015f\u0131k"),
			("CCP403-B-08", "I\u015eIK"),
			("CCP403-B-12", "ipek"),
			("CCP403-B-10", "\u0130pek"),
			("CCP403-B-11", "\u0130PEK"),
			("CCP403-B-15", "selim"),
			("CCP403-B-13", "Selim"),
			("CCP403-B-14", "SEL\u0130M"),
			("CCP403-B-18", "\u015fahin"),
			("CCP403-B-16", "\u015eahin"),
			("CCP403-B-17", "\u015eAH\u0130N"),
			("CCP403-B-21", "\u00e2dem"),
			("CCP403-B-19", "Adem"),
			("CCP403-B-20", "\u00c2dem"),
			("CCP403-B-24", "candan"),
			("CCP403-B-22", "Candan"),
			("CCP403-B-23", "CANDAN"),
			("CCP403-B-26", "\u015fule"),
			("CCP403-B-25", "\u015eule"),
		]
		records = [
			{
				"name": rec_id,
				"title": title_text,
				"department": "Operasyon",
				"access_scope": "team-open",
			}
			for rec_id, title_text in equal_clusters
		]
		# Add noise rows that must be excluded by filter (`Finans`) or by row permission (`team-secret`).
		records.extend(
			[
				{
					"name": "CCP403-B-FIN-01",
					"title": "Cem",
					"department": "Finans",
					"access_scope": "team-open",
				},
				{
					"name": "CCP403-B-FIN-02",
					"title": "I\u015f\u0131k",
					"department": "Finans",
					"access_scope": "team-open",
				},
				{
					"name": "CCP403-B-SEC-01",
					"title": "Cem",
					"department": "Operasyon",
					"access_scope": "team-secret",
				},
				{
					"name": "CCP403-B-SEC-02",
					"title": "\u0130pek",
					"department": "Operasyon",
					"access_scope": "team-secret",
				},
			]
		)
		reader_email = CCP403BenchSandbox.READER_USER if REAL_FRAPPE else CCP403StandInSandbox.READER_USER
		sandbox = _make_sandbox(
			self,
			records,
			allowed_scopes_by_user={reader_email: {"team-open"}},
		)
		permitted_operasyon = [
			row for row in records if row["department"] == "Operasyon" and row["access_scope"] == "team-open"
		]
		self.assertEqual(len(permitted_operasyon), 26)

		for direction in ("asc", "desc"):
			with self.subTest(direction=direction):
				first_pass: list[dict] = []
				second_pass: list[dict] = []
				for start in (0, 20):
					page_one = sandbox.call_list_records(
						user=reader_email,
						fields=json.dumps(["name", "title", "department"]),
						filters=json.dumps({"department": "Operasyon"}),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					page_repeat = sandbox.call_list_records(
						user=reader_email,
						fields=json.dumps(["name", "title", "department"]),
						filters=json.dumps({"department": "Operasyon"}),
						order_by=f"title {direction}",
						limit_start=start,
						limit_page_length=20,
					)
					self.assertEqual(page_one, page_repeat)
					first_pass.extend(page_one)
					second_pass.extend(page_repeat)

				self.assertEqual(first_pass, second_pass)
				self.assertEqual(len(first_pass), 26)
				returned_names = [row["name"] for row in first_pass]
				self.assertFalse(any(name.startswith("CCP403-B-FIN-") for name in returned_names))
				self.assertFalse(any(name.startswith("CCP403-B-SEC-") for name in returned_names))

				expected = sorted(permitted_operasyon, key=lambda record: record["name"])
				expected.sort(
					key=lambda record: independent_turkish_key(record["title"]),
					reverse=(direction == "desc"),
				)
				self.assertEqual(returned_names, [record["name"] for record in expected])

	def test_cc_p403_c_large_list_measures_query_count_duration_memory_bound_and_blocks_hidden_fields(self):
		"""CC-P403-C: large list reads one 20-row page, records metrics and denies hidden sort fields."""
		prefixes = (
			"Cem",
			"\u00c7a\u011fla",
			"I\u011fd\u0131r",
			"\u0131\u015f\u0131k",
			"\u0130zmir",
			"ipek",
			"Selim",
			"\u015eahin",
			"Ceyhan",
			"\u00c7\u0131nar",
		)
		large_records = [
			{
				"name": f"CCP403-C-{index:04d}",
				"title": f"{prefixes[index % len(prefixes)]} Kay\u0131t {(index * 37) % 400:03d}",
				"department": "Operasyon",
				"access_scope": "public",
			}
			for index in range(400)
		]
		sandbox = _make_sandbox(self, large_records)

		recorder_cls = getattr(collection_mod, "ListPageMetricsRecorder", None)
		self.assertIsNotNone(
			recorder_cls,
			"Expected OOP ListPageMetricsRecorder in platform_core.shell.collection for CC-P403-C.",
		)
		recorder = recorder_cls()

		sandbox.reset_counters()
		started = perf_counter()
		middle_page = sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
			limit_start=120,
			limit_page_length=20,
		)
		elapsed_ms = (perf_counter() - started) * 1000.0

		self.assertEqual(len(middle_page), 20)
		# Entire 400-row table must not be fetched into Python memory, and only one table SELECT runs.
		self.assertEqual(sandbox.rows_materialized, 20)
		self.assertEqual(sandbox.executed_queries, 1)

		expected_all = sorted(large_records, key=lambda record: record["name"])
		expected_all.sort(key=lambda record: independent_turkish_key(record["title"]))
		self.assertEqual(
			[(row["name"], row["title"]) for row in middle_page],
			[(row["name"], row["title"]) for row in expected_all[120:140]],
		)

		self.assertEqual(len(recorder.measurements), 1)
		measurement = recorder.measurements[0]
		# Cold-cache Frappe permission/schema lookups add a small O(1) number of metadata queries,
		# never O(N) queries across the 400-row table.
		self.assertGreaterEqual(measurement.query_count, 1)
		self.assertLessEqual(measurement.query_count, 10)
		self.assertEqual(measurement.rows_fetched, 20)
		self.assertTrue(measurement.pre_paginated_locale_order)
		self.assertFalse(measurement.post_pagination_fallback)
		self.assertGreaterEqual(measurement.duration_ms, 0.0)
		self.assertLessEqual(measurement.duration_ms, elapsed_ms + 50.0)

		# A warm repeat read executes no more queries than the cold read and still fetches 20 rows.
		warm_page = sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
			limit_start=120,
			limit_page_length=20,
		)
		self.assertEqual(warm_page, middle_page)
		self.assertEqual(len(recorder.measurements), 2)
		warm_measurement = recorder.measurements[1]
		self.assertGreaterEqual(warm_measurement.query_count, 1)
		self.assertLessEqual(warm_measurement.query_count, measurement.query_count)
		self.assertEqual(warm_measurement.rows_fetched, 20)

		# Hidden (`hidden=1`), higher-permlevel, masked, sensitivity-protected and export-only
		# fields must never open for sorting and must fail closed before executing any list query.
		privileged_user = (
			CCP403BenchSandbox.PRIVILEGED_USER if REAL_FRAPPE else CCP403StandInSandbox.PRIVILEGED_USER
		)
		reader_user = CCP403BenchSandbox.READER_USER if REAL_FRAPPE else CCP403StandInSandbox.READER_USER
		denied_before = recorder.denied_sort_count
		expected_denials = 0
		for forbidden_field in (
			"hidden_note",
			"internal_note",
			"masked_code",
			"tax_identity",
			"audit_only_tag",
		):
			for direction in ("asc", "desc"):
				with self.subTest(forbidden_field=forbidden_field, direction=direction):
					sandbox.reset_counters()
					expected_denials += 1
					with self.assertRaises(frappe_mod.PermissionError):
						sandbox.call_list_records(
							user=reader_user,
							observer=recorder,
							fields=json.dumps(["name", "title"]),
							order_by=f"{forbidden_field} {direction}",
							limit_start=0,
							limit_page_length=20,
						)
					self.assertEqual(sandbox.executed_queries, 0)
					self.assertEqual(sandbox.rows_materialized, 0)

		# Even a privileged role cannot sort by a `hidden=1` field.
		for direction in ("asc", "desc"):
			sandbox.reset_counters()
			expected_denials += 1
			with self.assertRaises(frappe_mod.PermissionError):
				sandbox.call_list_records(
					user=privileged_user,
					observer=recorder,
					fields=json.dumps(["name", "title"]),
					order_by=f"hidden_note {direction}",
					limit_start=0,
					limit_page_length=20,
				)
			self.assertEqual(sandbox.executed_queries, 0)
			self.assertEqual(sandbox.rows_materialized, 0)

		self.assertEqual(recorder.denied_sort_count - denied_before, expected_denials)

	def test_constructor_injection_decomposed_text_and_name_tie_break(self):
		"""OOP collaborators validate inputs, fold NFD text and omit unrequested `name` columns."""
		with self.assertRaises(ValueError):
			collection_mod.CollateExpression(pypika_mod.Table("tabSample")["title"], "utf8mb4_invalid")
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(locale_resolver="not-callable")
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(order_compiler=object())
		with self.assertRaises(TypeError):
			collection_mod.CollectionListReader(observer=object())
		with self.assertRaises(TypeError):
			collection_mod.ListPageMetricsRecorder().record("not-a-measurement")

		# NFD decomposed `I` + dot above and `c` + cedilla sort identically to composed NFC forms,
		# and omitted `name` in `fields` does not leak into returned dictionaries.
		nfd_records = [
			{
				"name": f"CCP403-D-{index:02d}",
				"title": (
					"I\u0307zmir NFD"
					if index == 0
					else ("c\u0327a\u011fla NFD" if index == 1 else f"Cem Sat\u0131r {index:02d}")
				),
				"department": "Operasyon",
				"access_scope": "public",
			}
			for index in range(25)
		]
		sandbox = _make_sandbox(self, nfd_records)
		combined_titles: list[str] = []
		for start in (0, 20):
			page = sandbox.call_list_records(
				fields=json.dumps(["title"]),
				order_by="title asc",
				limit_start=start,
				limit_page_length=20,
			)
			for row in page:
				self.assertEqual(list(row.keys()), ["title"])
				combined_titles.append(row["title"])

		self.assertEqual(len(combined_titles), 25)
		# All 23 `Cem Satir ..` entries must come before `c-cedilla` NFD, which comes before `I-dot` NFD.
		self.assertEqual(combined_titles[-2:], ["c\u0327a\u011fla NFD", "I\u0307zmir NFD"])

	def test_hidden_autoname_measured_sql_count_bounded_recorder_and_multi_column_sort(self):
		"""Verify hidden autoname protection, real SQL counting, bounded metrics and multi-column sorts."""
		# 1. `autoname` derived from a `hidden=1` field refuses `order_by="name asc|desc"` and falls
		# back to `creation` tie-breaking instead of exposing hidden order.
		autoname_rows = [
			{
				"name": "Z-HIDDEN-9",
				"title": "Ayn\u0131 Ba\u015fl\u0131k",
				"hidden_note": "Z-HIDDEN-9",
				"creation": "2026-12-27 09:00:00",
			},
			{
				"name": "A-HIDDEN-1",
				"title": "Ayn\u0131 Ba\u015fl\u0131k",
				"hidden_note": "A-HIDDEN-1",
				"creation": "2026-12-27 10:00:00",
			},
		]
		hidden_id_sandbox = CCP403StandInSandbox(autoname_rows, autoname="field:hidden_note")
		recorder = collection_mod.ListPageMetricsRecorder(max_samples=3)
		for direction in ("asc", "desc"):
			hidden_id_sandbox.reset_counters()
			with self.assertRaises(PermissionDeniedError):
				hidden_id_sandbox.call_list_records(
					observer=recorder,
					fields=json.dumps(["title"]),
					order_by=f"name {direction}",
				)
			self.assertEqual(hidden_id_sandbox.executed_queries, 0)
		self.assertEqual(recorder.denied_sort_count, 2)

		# Allowed sort on `title` succeeds and breaks ties by `creation asc` rather than hidden `name`.
		safe_rows = hidden_id_sandbox.call_list_records(
			observer=recorder,
			fields=json.dumps(["name", "title"]),
			order_by="title asc",
		)
		self.assertEqual([row["name"] for row in safe_rows], ["Z-HIDDEN-9", "A-HIDDEN-1"])

		# 2. Bounded capacity + company isolation on `ListPageMetricsRecorder`.
		with self.assertRaises(ValueError):
			collection_mod.ListPageMetricsRecorder(max_samples=0)
		with self.assertRaises(ValueError):
			collection_mod.ListPageMetricsRecorder(max_samples=True)
		with self.assertRaises(TypeError):
			collection_mod.ListPageMetricsRecorder(company_reader="invalid")

		active_company = ["company-alpha"]
		isolated_recorder = collection_mod.ListPageMetricsRecorder(
			max_samples=3,
			company_reader=lambda: active_company[0],
		)
		for idx in range(5):
			isolated_recorder.record(
				collection_mod.ListPageMeasurement(
					query_count=idx + 1,
					duration_ms=float(idx),
					rows_fetched=20,
					pre_paginated_locale_order=True,
				)
			)
		active_company[0] = "company-beta"
		isolated_recorder.record_denied_sort()
		self.assertEqual(
			[m.query_count for m in isolated_recorder.measurements_for("company-alpha")],
			[3, 4, 5],
		)
		self.assertEqual(isolated_recorder.denied_sort_count_for("company-alpha"), 0)
		self.assertEqual(isolated_recorder.measurements_for("company-beta"), ())
		self.assertEqual(isolated_recorder.denied_sort_count_for("company-beta"), 1)

		# 3. `query_count` dynamically counts actual `db.sql(...)` executions (never hardcoded to 1).
		sql_calls = []

		def fake_sql(statement, *_args, **_kwargs):
			sql_calls.append(statement)
			return [{"name": "R-1"}]

		fake_db = SimpleNamespace(
			db_type="sqlite",
			exists=lambda *_a, **_k: "Note",
			sql=fake_sql,
			get_value=lambda *_a, **_k: "tr-TR",
		)

		def two_query_get_list(*_args, **_kwargs):
			fake_frappe.db.sql("SELECT 1")
			return fake_frappe.db.sql("SELECT name FROM tabNote LIMIT 20")

		fake_meta = _FakeMeta("Note", [{"fieldname": "title", "fieldtype": "Data", "label": "Title"}])
		fake_frappe = SimpleNamespace(
			conf={},
			local=SimpleNamespace(site="cc-p403.localhost"),
			db=fake_db,
			get_meta=lambda _dt: fake_meta,
			get_roles=lambda *_a, **_k: ["CC P403 Reader"],
			get_hooks=lambda *_a, **_k: {},
			has_permission=lambda *_a, **_k: True,
			get_list=two_query_get_list,
			PermissionError=PermissionDeniedError,
		)
		dynamic_recorder = collection_mod.ListPageMetricsRecorder()
		masker = SimpleNamespace(
			name_exposes_masked_view_field=lambda *_a, **_k: False,
			should_mask_in_view=lambda *_a, **_k: False,
			mask_row_for_view=lambda _dt, row, *_a, **_k: row,
		)
		with (
			patch.object(collection_mod, "frappe", fake_frappe),
			patch.object(
				collection_mod,
				"get_permitted_fields",
				lambda *_a, **_k: ["name", "creation", "title"],
			),
			patch.object(list_export_mod, "list_rules_cover_record_rules", return_value=True),
		):
			reader = collection_mod.CollectionListReader(
				view_masker=masker,
				locale_resolver=lambda _u: "tr-TR",
				observer=dynamic_recorder,
			)
			reader.read(
				collection_mod.ListQuery(doctype="Note", order_by="title asc", limit_start=0),
				"cc-p403-reader@example.test",
			)
		self.assertEqual(len(dynamic_recorder.measurements), 1)
		measured_two = dynamic_recorder.measurements[0]
		self.assertEqual(measured_two.query_count, 2)
		self.assertFalse(measured_two.pre_paginated_locale_order)
		self.assertTrue(measured_two.post_pagination_fallback)

		# 4. Multi-column Turkish text sort (`department asc, title desc`) across 20-row pages.
		multi_rows = []
		departments = (
			"C\u0131haz",
			"\u00c7a\u011fr\u0131",
			"I\u011fd\u0131r",
			"\u0130zmir",
			"Samsun",
			"\u015eube",
		)
		names_pool = ("Cem", "\u00c7a\u011fla", "I\u015f\u0131k", "\u0130pek", "Selim", "\u015eahin")
		for idx in range(36):
			multi_rows.append(
				{
					"name": f"CCP403-M-{idx:02d}",
					"department": departments[idx % len(departments)],
					"title": f"{names_pool[(idx // 6) % len(names_pool)]} {idx:02d}",
					"access_scope": "public",
				}
			)
		multi_sandbox = _make_sandbox(self, multi_rows)
		multi_combined: list[dict] = []
		for start in (0, 20):
			multi_combined.extend(
				multi_sandbox.call_list_records(
					fields=json.dumps(["name", "department", "title"]),
					order_by="department asc, title desc",
					limit_start=start,
					limit_page_length=20,
				)
			)
		self.assertEqual(len(multi_combined), 36)
		expected_multi = sorted(multi_rows, key=lambda record: record["name"])
		expected_multi.sort(key=lambda record: independent_turkish_key(record["title"]), reverse=True)
		expected_multi.sort(key=lambda record: independent_turkish_key(record["department"]))
		self.assertEqual(
			[(r["name"], r["department"], r["title"]) for r in multi_combined],
			[(r["name"], r["department"], r["title"]) for r in expected_multi],
		)


if __name__ == "__main__":
	unittest.main()
