# SPDX-License-Identifier: MIT
"""CC-P403: in-memory collation evaluator and company site sandbox for bench-free runs."""

from __future__ import annotations

import re
import unicodedata
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.tests.cc_p403_runtime import (
	MissingDocumentError,
	PermissionDeniedError,
	ValidationFailedError,
	collection_api,
	collection_mod,
	company_limit_mod,
	field_purpose_mod,
	list_export_mod,
	pypika_mod,
	session_locale_mod,
)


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
