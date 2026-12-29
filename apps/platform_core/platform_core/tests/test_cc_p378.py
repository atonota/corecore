# SPDX-License-Identifier: MIT
"""CC-P378: save new and edited documents with child table rows through `save_record`.

Expected behaviour comes from task CC-P378 and `contracts/platform_core-collection.openapi.yaml`:

- CC-P378-A: saving a three-line quotation stores all three child rows in sequence (`idx` 1, 2, 3),
  both on a new record save and on a versioned edit that separates row addition, row modification
  and row deletion.
- CC-P378-B: when a member submits a child row field without write permission (or protected by a
  field mask or identity view mask), the save is refused with HTTP 403 and no row changes.
- CC-P378-C: when two members edit the same quotation concurrently, the second save receives an
  HTTP 409 `VersionConflictError` conflict warning and overwrites nothing, including child-row
  edits.
- Boundary guard: referencing a child row `name` from another document (or on a new document) is
  refused with HTTP 400 and changes neither document.

Each test builds its own isolated `cc-p378` trial site with invented quotation data and calls the
real product entry point `platform_core.api.collection.save_record`.
"""

from __future__ import annotations

import copy
import html
import importlib
import importlib.util
import json
import sys
import types
import unittest
from datetime import datetime, timedelta
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None

QUOTATION_DOCTYPE = "CC378 Quotation"
LINE_DOCTYPE = "CC378 Quotation Line"
FIRST_EDITOR = "editor-one@cc-p378.example.test"
SECOND_EDITOR = "editor-two@cc-p378.example.test"
EDIT_ONLY_MEMBER = "edit-only@cc-p378.example.test"
APPROVER_MEMBER = "approver@cc-p378.example.test"
READ_ONLY_MEMBER = "viewer@cc-p378.example.test"


def _build_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


class _StandInPermissionError(PermissionError):
	http_status_code = 403


class _StandInValidationError(Exception):
	http_status_code = 417


class _StandInTimestampMismatchError(_StandInValidationError):
	pass


def _stand_in_modules() -> dict[str, types.ModuleType]:
	def passthrough_decorator(*_args, **_kwargs):
		return lambda wrapped: wrapped

	frappe_utils = _build_module(
		"frappe.utils",
		cstr=lambda raw: "" if raw is None else str(raw),
		sbool=bool,
		escape_html=html.escape,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: datetime(2026, 12, 27, 12, 0, 0),
		get_datetime=lambda raw: raw,
		add_to_date=lambda base, **_kw: base,
	)
	frappe_stub = _build_module(
		"frappe",
		conf={},
		whitelist=passthrough_decorator,
		has_permission=lambda *_args, **_kwargs: True,
		get_hooks=lambda _hook_name: [],
		get_roles=lambda _user=None: ["CC378 Sales Editor"],
		_=lambda text, lang=None, context=None: text,
		PermissionError=_StandInPermissionError,
		ValidationError=_StandInValidationError,
		DoesNotExistError=LookupError,
		TimestampMismatchError=_StandInTimestampMismatchError,
		UniqueValidationError=type("UniqueValidationError", (_StandInValidationError,), {}),
		local=SimpleNamespace(
			site="cc-p378.example.test",
			response={},
			response_headers={},
			session=SimpleNamespace(user="Guest"),
		),
		db=SimpleNamespace(
			exists=lambda *_args, **_kwargs: False,
			get_value=lambda *_args, **_kwargs: None,
			get_single_value=lambda *_args, **_kwargs: None,
		),
		utils=frappe_utils,
		clear_messages=lambda: None,
		log_error=lambda *_args, **_kwargs: None,
		only_for=lambda *_args, **_kwargs: None,
	)
	frappe_stub.__path__ = []
	api_pkg = _build_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": frappe_stub,
		"frappe.utils": frappe_utils,
		"frappe.rate_limiter": _build_module("frappe.rate_limiter", rate_limit=passthrough_decorator),
		"frappe.model": _build_module(
			"frappe.model",
			NO_VALUE_FIELDS=frozenset(
				{
					"Section Break",
					"Column Break",
					"Tab Break",
					"HTML",
					"Button",
					"Heading",
					"Fold",
					"Image",
					"Attachment Gallery",
					"Table",
					"Table MultiSelect",
				}
			),
			get_permitted_fields=None,
		),
		"frappe.permissions": _build_module(
			"frappe.permissions",
			has_permission=lambda *_args, **_kwargs: True,
			is_system_user=lambda _user: True,
		),
		"requests": _build_module("requests", post=None, RequestException=OSError),
		"platform_core.api": api_pkg,
		"platform_core.shell.http": _build_module(
			"platform_core.shell.http",
			conditional_response=None,
			no_store=lambda: None,
			require_session=lambda: FIRST_EDITOR,
		),
		"platform_core.shell.collection": _build_module(
			"platform_core.shell.collection",
			read_list=None,
			read_list_query=None,
			read_query=None,
			read_summary=None,
		),
		"platform_core.shell.list_export": _build_module(
			"platform_core.shell.list_export",
			export_list=None,
			read_query=None,
		),
		"platform_core.subscription": _build_module(
			"platform_core.subscription",
			require_export=lambda *_args, **_kwargs: None,
		),
	}


def _load_product_modules():
	module_names = (
		"platform_core.api.collection",
		"platform_core.shell.record_edit",
		"platform_core.shell.error_response",
		"platform_core.shell.session_locale",
		"platform_core.version_check",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(mod_name) for mod_name in module_names]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_ins = _stand_in_modules()
	saved_modules = {key: sys.modules[key] for key in stand_ins if key in sys.modules}
	sys.modules.update(stand_ins)
	try:
		return [importlib.import_module(mod_name) for mod_name in module_names]
	finally:
		for key in stand_ins:
			if key in saved_modules:
				sys.modules[key] = saved_modules[key]
			else:
				sys.modules.pop(key, None)


collection_api, record_edit, error_response, session_locale, version_check = _load_product_modules()
VersionConflictError = version_check.VersionConflictError


class _FieldDef(SimpleNamespace):
	def get(self, key: str, default=None):
		return getattr(self, key, default)


class _DocMeta:
	"""DocType metadata double mirroring Frappe 16 parent/child permission levels and masks."""

	def __init__(
		self,
		doctype_name: str,
		field_defs: list[dict],
		*,
		istable: int = 0,
		role_permissions: list[dict] | None = None,
		role_provider=None,
	) -> None:
		self.name = doctype_name
		self.istable = istable
		self.issingle = 0
		self.is_virtual = 0
		self._role_provider = role_provider or (lambda _user: [])
		defaults = {
			"permlevel": 0,
			"read_only": 0,
			"hidden": 0,
			"reqd": 0,
			"unique": 0,
			"mask": 0,
			"options": None,
			"length": None,
		}
		self.fields = [_FieldDef(**{**defaults, **entry}) for entry in field_defs]
		self._permissions = [
			SimpleNamespace(
				role=entry["role"],
				permlevel=entry.get("permlevel", 0),
				read=entry.get("read", 1),
				write=entry.get("write", 0),
				create=entry.get("create", 0),
				mask=entry.get("mask", 0),
			)
			for entry in (role_permissions or [])
		]
		self._parent_lookup = {}

	def bind_parent_lookup(self, metas_by_name: dict[str, _DocMeta]) -> None:
		self._parent_lookup = metas_by_name

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_table_fields(self) -> list[_FieldDef]:
		return [field for field in self.fields if field.fieldtype in {"Table", "Table MultiSelect"}]

	def get_permissions(self, parenttype: str | None = None):
		if self.istable and parenttype:
			return self._parent_lookup[parenttype].get_permissions()
		return list(self._permissions)

	def get_permlevel_access(
		self,
		permission_type: str = "read",
		parenttype: str | None = None,
		*,
		user: str | None = None,
	) -> list[int]:
		roles = set(self._role_provider(user))
		levels: list[int] = []
		for perm in self.get_permissions(parenttype):
			if perm.role in roles and getattr(perm, permission_type, 0):
				if perm.permlevel not in levels:
					levels.append(perm.permlevel)
		return levels

	def get_masked_fields(self, parenttype: str | None = None) -> list[_FieldDef]:
		if self._active_user() == "Administrator":
			return []
		unmask_levels = set(self.get_permlevel_access("mask", parenttype=parenttype, user=self._active_user()))
		return [
			field for field in self.fields if field.get("mask") and int(field.permlevel or 0) not in unmask_levels
		]

	def _active_user(self) -> str:
		return getattr(self, "current_session_user", "")


class _ChildRowDoc:
	"""In-memory child `Document` double tracking `name`, `idx`, `parent` and field mutations."""

	def __init__(
		self,
		doctype: str,
		*,
		parent: str | None,
		parenttype: str,
		parentfield: str,
		row_name: str | None = None,
		idx: int = 0,
		modified: datetime | None = None,
		fields: dict | None = None,
	) -> None:
		self.doctype = doctype
		self.name = row_name
		self.parent = parent
		self.parenttype = parenttype
		self.parentfield = parentfield
		self.idx = idx
		self.modified = modified
		self.__islocal = 1 if not row_name else 0
		for field_key, field_val in (fields or {}).items():
			setattr(self, field_key, field_val)

	def get(self, key: str, default=None):
		if key == "__islocal":
			return self.__islocal
		return getattr(self, key, default)

	def set(self, key: str, field_val) -> None:
		if key == "__islocal":
			self.__islocal = int(bool(field_val))
			return
		setattr(self, key, field_val)


class _StoredQuotation:
	"""Stored quotation row and its stored child table rows inside one `cc-p378` trial site."""

	def __init__(
		self,
		record_name: str,
		plain_fields: dict[str, object],
		lines: list[dict[str, object]],
		*,
		modified: datetime,
	) -> None:
		self.name = record_name
		self.plain_fields = copy.deepcopy(plain_fields)
		self.modified = modified
		self.saves = 0
		self.lines: list[dict[str, object]] = []
		for position, raw_line in enumerate(lines, start=1):
			stored_line = copy.deepcopy(raw_line)
			stored_line.setdefault("name", f"{record_name.lower()}-line-{position}")
			stored_line["idx"] = position
			stored_line["parent"] = record_name
			stored_line["parenttype"] = QUOTATION_DOCTYPE
			stored_line["parentfield"] = "items"
			stored_line.setdefault("modified", modified)
			self.lines.append(stored_line)

	def version(self) -> str:
		return str(self.modified)


class _QuotationDoc:
	"""Parent `Document` double executing `append`, `set`, `update`, `insert` and `save`."""

	def __init__(
		self,
		site: CC378TrialSite,
		stored: _StoredQuotation | None,
		*,
		active_user: str,
	) -> None:
		self._site = site
		self._stored = stored
		self._active_user = active_user
		self.doctype = QUOTATION_DOCTYPE
		self.meta = site.metas[QUOTATION_DOCTYPE]
		if stored is None:
			self.name = None
			self.modified = None
			self._is_local = True
			for field in self.meta.fields:
				if field.fieldtype not in {"Table", "Table MultiSelect"}:
					setattr(self, field.fieldname, None)
			self.items: list[_ChildRowDoc] = []
		else:
			self.name = stored.name
			self.modified = stored.modified
			self._is_local = False
			for field_key, field_val in stored.plain_fields.items():
				setattr(self, field_key, copy.deepcopy(field_val))
			self.items = [
				_ChildRowDoc(
					LINE_DOCTYPE,
					parent=stored.name,
					parenttype=QUOTATION_DOCTYPE,
					parentfield="items",
					row_name=str(line["name"]),
					idx=int(line["idx"]),
					modified=line["modified"],
					fields={
						key: copy.deepcopy(line[key])
						for key in line
						if key not in {"name", "idx", "parent", "parenttype", "parentfield", "modified"}
					},
				)
				for line in stored.lines
			]

	def check_permission(self, permission_type: str) -> None:
		if not self._site.has_doctype_permission(QUOTATION_DOCTYPE, permission_type, self._active_user):
			raise self._site.permission_error("Permission denied")

	def get(self, fieldname: str, default=None):
		if fieldname == "__islocal":
			return 1 if self._is_local else 0
		return getattr(self, fieldname, default)

	def set(self, fieldname: str, assigned) -> None:
		if fieldname == "items":
			self.items = []
			for entry in assigned or ():
				self.append("items", entry)
			return
		setattr(self, fieldname, assigned)

	def append(self, fieldname: str, row_input=None) -> _ChildRowDoc:
		if fieldname != "items":
			raise AttributeError(fieldname)
		if isinstance(row_input, _ChildRowDoc):
			child = row_input
		else:
			incoming = dict(row_input or {})
			row_name = incoming.pop("name", None)
			row_idx = incoming.pop("idx", 0)
			child = _ChildRowDoc(
				LINE_DOCTYPE,
				parent=self.name,
				parenttype=QUOTATION_DOCTYPE,
				parentfield="items",
				row_name=row_name,
				idx=row_idx,
				modified=self.modified,
				fields=incoming,
			)
		self.items.append(child)
		if not getattr(child, "idx", 0):
			child.idx = len(self.items)
		return child

	def update(self, values: dict[str, object]) -> None:
		for key, assigned in values.items():
			if key == "items":
				self.set("items", assigned)
			else:
				setattr(self, key, assigned)

	def get_all_children(self) -> list[_ChildRowDoc]:
		return list(self.items)

	def insert(self):
		self.check_permission("create")
		assigned_name = self._site.allocate_quotation_name()
		timestamp = self._site.advance_clock()
		self.name = assigned_name
		self.modified = timestamp
		self._is_local = False
		plain_snapshot = self._collect_plain_fields()
		stored_lines = self._persist_children(assigned_name, timestamp, existing_by_name={})
		created = _StoredQuotation(assigned_name, plain_snapshot, [], modified=timestamp)
		created.lines = stored_lines
		created.saves = 1
		self._site.quotations[assigned_name] = created
		self._stored = created
		return self

	def save(self):
		if self._is_local or self._stored is None:
			return self.insert()
		self.check_permission("write")
		timestamp = self._site.advance_clock()
		self.modified = timestamp
		existing_by_name = {str(line["name"]): line for line in self._stored.lines}
		self._stored.plain_fields = self._collect_plain_fields()
		self._stored.lines = self._persist_children(self.name, timestamp, existing_by_name=existing_by_name)
		self._stored.modified = timestamp
		self._stored.saves += 1
		return self

	def _collect_plain_fields(self) -> dict[str, object]:
		return {
			field.fieldname: getattr(self, field.fieldname, None)
			for field in self.meta.fields
			if field.fieldtype not in {"Table", "Table MultiSelect"}
		}

	def _persist_children(
		self,
		parent_name: str,
		timestamp: datetime,
		*,
		existing_by_name: dict[str, dict[str, object]],
	) -> list[dict[str, object]]:
		child_meta = self._site.metas[LINE_DOCTYPE]
		persisted: list[dict[str, object]] = []
		for position, child in enumerate(self.items, start=1):
			if not child.name:
				child.name = self._site.allocate_line_name()
			child.parent = parent_name
			child.parenttype = QUOTATION_DOCTYPE
			child.parentfield = "items"
			child.idx = position
			child.modified = timestamp
			row_snapshot: dict[str, object] = {
				"name": child.name,
				"idx": child.idx,
				"parent": parent_name,
				"parenttype": QUOTATION_DOCTYPE,
				"parentfield": "items",
				"modified": timestamp,
			}
			previous = existing_by_name.get(child.name, {})
			for child_field in child_meta.fields:
				fname = child_field.fieldname
				if hasattr(child, fname):
					row_snapshot[fname] = getattr(child, fname)
				elif fname in previous:
					row_snapshot[fname] = copy.deepcopy(previous[fname])
				else:
					row_snapshot[fname] = None
			persisted.append(row_snapshot)
		return persisted


class CC378TrialSite:
	"""Isolated `cc-p378` tenant trial site with its own quotation DocType, roles and records."""

	def __init__(self, site_slug: str = "cc-p378", *, sensitivity_policy: dict | None = None) -> None:
		self.site_name = f"{site_slug}.example.test"
		self.clock = datetime(2026, 12, 27, 10, 0, 0, 100000)
		self._quotation_seq = 0
		self._line_seq = 0
		self.quotations: dict[str, _StoredQuotation] = {}
		self.conf: dict[str, object] = {}
		if sensitivity_policy is not None:
			self.conf["shell_field_sensitivity"] = copy.deepcopy(sensitivity_policy)
		self.user_roles: dict[str, list[str]] = {
			FIRST_EDITOR: ["CC378 Sales Editor"],
			SECOND_EDITOR: ["CC378 Sales Editor"],
			EDIT_ONLY_MEMBER: ["CC378 Existing Only Editor"],
			APPROVER_MEMBER: ["CC378 Sales Approver"],
			READ_ONLY_MEMBER: ["CC378 Viewer"],
		}
		self.permission_error = record_edit.frappe.PermissionError
		self.validation_error = record_edit.frappe.ValidationError

		parent_meta = _DocMeta(
			QUOTATION_DOCTYPE,
			[
				{"fieldname": "customer_name", "fieldtype": "Data", "label": "Customer Name", "reqd": 1},
				{"fieldname": "currency", "fieldtype": "Data", "label": "Currency"},
				{
					"fieldname": "items",
					"fieldtype": "Table",
					"label": "Items",
					"options": LINE_DOCTYPE,
				},
				{
					"fieldname": "approval_note",
					"fieldtype": "Data",
					"label": "Approval Note",
					"permlevel": 1,
				},
			],
			istable=0,
			role_permissions=[
				{"role": "CC378 Sales Editor", "permlevel": 0, "read": 1, "write": 1, "create": 1},
				{"role": "CC378 Existing Only Editor", "permlevel": 0, "read": 1, "write": 1, "create": 0},
				{"role": "CC378 Sales Approver", "permlevel": 0, "read": 1, "write": 1, "create": 1},
				{"role": "CC378 Sales Approver", "permlevel": 1, "read": 1, "write": 1, "mask": 1},
				{"role": "CC378 Viewer", "permlevel": 0, "read": 1, "write": 0, "create": 0},
			],
			role_provider=lambda user: self.user_roles.get(user or "", []),
		)
		child_meta = _DocMeta(
			LINE_DOCTYPE,
			[
				{"fieldname": "description", "fieldtype": "Data", "label": "Description", "reqd": 1},
				{"fieldname": "quantity", "fieldtype": "Int", "label": "Quantity", "min_value": 1},
				{"fieldname": "unit_price", "fieldtype": "Currency", "label": "Unit Price", "min_value": 0},
				{
					"fieldname": "approved_discount",
					"fieldtype": "Percent",
					"label": "Approved Discount",
					"permlevel": 1,
				},
				{
					"fieldname": "supplier_code",
					"fieldtype": "Data",
					"label": "Supplier Code",
					"mask": 1,
				},
				{
					"fieldname": "tax_identity",
					"fieldtype": "Data",
					"label": "Tax Identity",
				},
				{
					"fieldname": "line_total",
					"fieldtype": "Currency",
					"label": "Line Total",
					"read_only": 1,
				},
			],
			istable=1,
			role_provider=lambda user: self.user_roles.get(user or "", []),
		)
		self.metas: dict[str, _DocMeta] = {
			QUOTATION_DOCTYPE: parent_meta,
			LINE_DOCTYPE: child_meta,
		}
		parent_meta.bind_parent_lookup(self.metas)
		child_meta.bind_parent_lookup(self.metas)

	def advance_clock(self) -> datetime:
		self.clock = self.clock + timedelta(seconds=5)
		return self.clock

	def allocate_quotation_name(self) -> str:
		self._quotation_seq += 1
		return f"CC378-QTN-{self._quotation_seq:04d}"

	def allocate_line_name(self) -> str:
		self._line_seq += 1
		return f"cc378-row-{self._line_seq:04d}"

	def seed_quotation(
		self,
		plain_fields: dict[str, object],
		lines: list[dict[str, object]],
		*,
		record_name: str | None = None,
	) -> _StoredQuotation:
		chosen_name = record_name or self.allocate_quotation_name()
		timestamp = self.advance_clock()
		seeded_lines = []
		for raw_line in lines:
			copied = copy.deepcopy(raw_line)
			if "name" not in copied:
				copied["name"] = self.allocate_line_name()
			seeded_lines.append(copied)
		stored = _StoredQuotation(chosen_name, plain_fields, seeded_lines, modified=timestamp)
		stored.lines = [
			{
				**{field.fieldname: None for field in self.metas[LINE_DOCTYPE].fields},
				**line,
			}
			for line in stored.lines
		]
		self.quotations[chosen_name] = stored
		return stored

	def has_doctype_permission(self, doctype: str, permission_type: str, user: str) -> bool:
		if doctype == "User":
			return permission_type == "read"
		meta = self.metas.get(doctype)
		if meta is None or meta.istable:
			return False
		return 0 in meta.get_permlevel_access(permission_type=permission_type, user=user)

	def permitted_columns(
		self,
		doctype: str,
		parenttype: str | None = None,
		user: str | None = None,
		permission_type: str | None = None,
		ignore_virtual: bool = False,
	) -> list[str]:
		"""Mirror Frappe 16 `get_permitted_fields`: table fields hold no column, so they are omitted."""
		meta = self.metas[doctype]
		if meta.istable and not parenttype:
			return []
		levels = set(
			meta.get_permlevel_access(
				permission_type=permission_type or "read",
				parenttype=parenttype,
				user=user,
			)
		)
		if not levels:
			return ["name", "owner", "modified"]
		columns = ["name", "owner", "modified", "idx"]
		if meta.istable:
			columns.extend(["parent", "parenttype", "parentfield"])
		for field in meta.fields:
			if field.fieldtype in record_edit.NO_VALUE_FIELDS or field.fieldtype in {"Table", "Table MultiSelect"}:
				continue
			if int(field.permlevel or 0) in levels:
				columns.append(field.fieldname)
		return columns

	def call_save_record(
		self,
		user: str,
		values: dict | str,
		*,
		record_name: object = ...,
		version: object = ...,
		schema_version: str | None = None,
	) -> tuple[dict[str, str], dict[str, object]]:
		"""Invoke the product HTTP entry point `platform_core.api.collection.save_record`."""
		for meta in self.metas.values():
			meta.current_session_user = user
		form: dict[str, object] = {"doctype": QUOTATION_DOCTYPE, "values": values}
		if record_name is not ...:
			form["name"] = record_name
		if version is not ...:
			form["version"] = version
		if schema_version is not None:
			form["schema_version"] = schema_version

		response_store: dict[str, object] = {}
		self.last_response = response_store

		def throw(message: str, exc_type=None):
			chosen = exc_type or self.validation_error
			raise chosen(message)

		def get_meta(doctype: str):
			if doctype not in self.metas:
				raise LookupError(doctype)
			return self.metas[doctype]

		def new_doc(doctype: str):
			if doctype != QUOTATION_DOCTYPE:
				raise AssertionError(doctype)
			return _QuotationDoc(self, None, active_user=user)

		def get_doc(doctype_or_mapping, doc_name: str | None = None, for_update: bool = False):
			if isinstance(doctype_or_mapping, dict):
				if doctype_or_mapping.get("doctype") != QUOTATION_DOCTYPE:
					raise AssertionError(doctype_or_mapping)
				return _QuotationDoc(self, None, active_user=user)
			if doctype_or_mapping != QUOTATION_DOCTYPE or not for_update:
				raise AssertionError((doctype_or_mapping, doc_name, for_update))
			stored = self.quotations.get(doc_name or "")
			if stored is None:
				raise LookupError(doc_name)
			return _QuotationDoc(self, stored, active_user=user)

		def has_permission(doctype: str, ptype: str = "read", doc=None, user: str | None = None, **_kw):
			effective_user = user or ""
			if doctype == "User":
				return ptype == "read" and doc == effective_user
			return self.has_doctype_permission(doctype, ptype, effective_user)

		runtime = SimpleNamespace(
			conf=self.conf,
			flags=SimpleNamespace(in_install=False, in_migrate=False, in_patch=False),
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(site=self.site_name, response=response_store, response_headers={}),
			form_dict=form,
			db=SimpleNamespace(
				exists=lambda doctype, target=None, **_kw: (
					doctype in self.metas if target is None else target in self.quotations
				),
			),
			get_meta=get_meta,
			new_doc=new_doc,
			get_doc=get_doc,
			get_roles=lambda account=None: list(self.user_roles.get(account or user, [])),
			get_hooks=lambda _hook: [],
			has_permission=has_permission,
			_=lambda text, lang=None, context=None: text,
			throw=throw,
			clear_messages=lambda: None,
			log_error=lambda *_args, **_kwargs: None,
			PermissionError=self.permission_error,
			ValidationError=self.validation_error,
			DoesNotExistError=LookupError,
			TimestampMismatchError=record_edit.frappe.TimestampMismatchError,
			UniqueValidationError=getattr(
				record_edit.frappe,
				"UniqueValidationError",
				type("UniqueValidationError", (self.validation_error,), {}),
			),
		)
		endpoint = unwrap(collection_api.save_record)
		with (
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(collection_api, "frappe", runtime),
			patch.object(record_edit, "frappe", runtime),
			patch.object(record_edit, "get_permitted_fields", self.permitted_columns),
			patch.object(record_edit.number_bounds, "frappe", runtime),
			patch.object(error_response, "frappe", runtime),
			patch.object(session_locale, "frappe", runtime),
			patch.object(version_check, "frappe", runtime),
			patch.object(version_check, "_", runtime._),
		):
			saved = endpoint()
		return saved, response_store


def _three_quotation_lines() -> list[dict[str, object]]:
	return [
		{"description": "Bulut Sunucu Paketi", "quantity": 2, "unit_price": 1500.0},
		{"description": "Yedekleme Alanı", "quantity": 1, "unit_price": 450.0},
		{"description": "Kurulum Desteği", "quantity": 3, "unit_price": 800.0},
	]


class TestCCP378ChildTableSave(unittest.TestCase):
	def test_cc_p378_a_new_three_line_quotation_stores_all_three_rows_in_order(self):
		"""CC-P378-A (new record): saving a three-line quotation stores all three rows in order."""
		site = CC378TrialSite("cc-p378-a-create")

		saved, _response = site.call_save_record(
			FIRST_EDITOR,
			{
				"customer_name": "Anadolu Tekstil A.Ş.",
				"currency": "TRY",
				"items": _three_quotation_lines(),
			},
		)

		self.assertIn(saved["name"], site.quotations)
		stored = site.quotations[saved["name"]]
		self.assertEqual(saved["version"], stored.version())
		self.assertEqual(stored.plain_fields["customer_name"], "Anadolu Tekstil A.Ş.")
		self.assertEqual(len(stored.lines), 3)
		self.assertEqual([line["idx"] for line in stored.lines], [1, 2, 3])
		self.assertEqual(
			[(line["description"], line["quantity"], line["unit_price"]) for line in stored.lines],
			[
				("Bulut Sunucu Paketi", 2, 1500.0),
				("Yedekleme Alanı", 1, 450.0),
				("Kurulum Desteği", 3, 800.0),
			],
		)
		self.assertTrue(all(line["parent"] == saved["name"] for line in stored.lines))
		self.assertEqual(len({line["name"] for line in stored.lines}), 3)

	def test_cc_p378_a_edit_separates_row_update_deletion_and_addition_in_order(self):
		"""CC-P378-A (edit): row update preserves protected fields, omitted row deletes, new row appends."""
		site = CC378TrialSite("cc-p378-a-edit")
		seeded = site.seed_quotation(
			{"customer_name": "Marmara Lojistik A.Ş.", "currency": "TRY"},
			[
				{
					"description": "İlk Kalem",
					"quantity": 2,
					"unit_price": 100.0,
					"approved_discount": 15.0,
					"supplier_code": "SUP-SECRET-1",
				},
				{"description": "Silinecek Kalem", "quantity": 1, "unit_price": 250.0},
				{"description": "Üçüncü Kalem", "quantity": 4, "unit_price": 75.0},
			],
		)
		first_row_name = str(seeded.lines[0]["name"])
		deleted_row_name = str(seeded.lines[1]["name"])
		third_row_name = str(seeded.lines[2]["name"])
		opened_version = seeded.version()

		saved, _response = site.call_save_record(
			FIRST_EDITOR,
			json.dumps(
				{
					"items": [
						{"name": first_row_name, "quantity": 5},
						{"name": third_row_name, "description": "Güncellenen Üçüncü Kalem", "quantity": 6},
						{"description": "Yeni Eklenen Kalem", "quantity": 1, "unit_price": 900.0},
					]
				}
			),
			record_name=seeded.name,
			version=opened_version,
		)

		self.assertNotEqual(saved["version"], opened_version)
		self.assertEqual([line["idx"] for line in seeded.lines], [1, 2, 3])
		self.assertEqual(seeded.lines[0]["name"], first_row_name)
		self.assertEqual(seeded.lines[0]["description"], "İlk Kalem")
		self.assertEqual(seeded.lines[0]["quantity"], 5)
		# Protected higher-permlevel and masked values on the updated row stay intact.
		self.assertEqual(seeded.lines[0]["approved_discount"], 15.0)
		self.assertEqual(seeded.lines[0]["supplier_code"], "SUP-SECRET-1")
		self.assertEqual(seeded.lines[1]["name"], third_row_name)
		self.assertEqual(seeded.lines[1]["description"], "Güncellenen Üçüncü Kalem")
		self.assertNotIn(deleted_row_name, {line["name"] for line in seeded.lines})
		self.assertEqual(seeded.lines[2]["description"], "Yeni Eklenen Kalem")
		self.assertNotIn(seeded.lines[2]["name"], {first_row_name, deleted_row_name, third_row_name})

	def test_cc_p378_b_unwritable_or_masked_child_field_is_refused_and_changes_no_row(self):
		"""CC-P378-B: sending a child field without write permission (or masked) refuses the whole save."""
		site = CC378TrialSite(
			"cc-p378-b",
			sensitivity_policy={
				LINE_DOCTYPE: {
					"tax_identity": {
						"masked": True,
						"visible_trailing_digits": 2,
						"unmasked_roles": ["CC378 Sales Approver"],
					}
				}
			},
		)
		seeded = site.seed_quotation(
			{"customer_name": "Ege Gıda A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		before_lines = copy.deepcopy(seeded.lines)
		before_plain = copy.deepcopy(seeded.plain_fields)
		opened_version = seeded.version()
		first_row_name = str(seeded.lines[0]["name"])

		for forbidden_patch in (
			{"approved_discount": 10.0},
			{"supplier_code": "SUP-NEW"},
			{"tax_identity": "1234567890"},
		):
			with self.subTest(forbidden=forbidden_patch):
				with self.assertRaises(site.permission_error):
					site.call_save_record(
						FIRST_EDITOR,
						{
							"customer_name": "Değişmemeli",
							"items": [
								{"name": first_row_name, "quantity": 99, **forbidden_patch},
								{"name": str(seeded.lines[1]["name"]), "quantity": 1},
								{"name": str(seeded.lines[2]["name"]), "quantity": 3},
							],
						},
						record_name=seeded.name,
						version=opened_version,
					)
				self.assertEqual(seeded.lines, before_lines)
				self.assertEqual(seeded.plain_fields, before_plain)
				self.assertEqual(seeded.saves, 0)

		# The same check blocks a new quotation save before any document or row is inserted.
		with self.assertRaises(site.permission_error):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"customer_name": "Yeni Yetkisiz Teklif",
					"items": [
						{"description": "Kalem 1", "quantity": 1, "unit_price": 100.0},
						{"description": "Kalem 2", "quantity": 2, "approved_discount": 25.0},
						{"description": "Kalem 3", "quantity": 1, "unit_price": 50.0},
					],
				},
			)
		self.assertEqual(list(site.quotations), [seeded.name])

	def test_cc_p378_c_concurrent_edits_by_two_members_return_conflict_on_second_save(self):
		"""CC-P378-C: two members open the same quotation; the second save gets HTTP 409 conflict."""
		site = CC378TrialSite("cc-p378-c")
		seeded = site.seed_quotation(
			{"customer_name": "Karadeniz Denizcilik A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		shared_version = seeded.version()
		row_names = [str(line["name"]) for line in seeded.lines]

		first_saved, _first_resp = site.call_save_record(
			FIRST_EDITOR,
			{
				"items": [
					{"name": row_names[0], "quantity": 10},
					{"name": row_names[1], "quantity": 1},
					{"name": row_names[2], "quantity": 3},
				]
			},
			record_name=seeded.name,
			version=shared_version,
		)
		after_first_lines = copy.deepcopy(seeded.lines)

		with self.assertRaises(VersionConflictError) as conflict_ctx:
			site.call_save_record(
				SECOND_EDITOR,
				{
					"items": [
						{"name": row_names[0], "quantity": 2},
						{"name": row_names[1], "quantity": 8},
					]
				},
				record_name=seeded.name,
				version=shared_version,
			)

		self.assertEqual(conflict_ctx.exception.http_status_code, 409)
		self.assertEqual(seeded.lines, after_first_lines)
		self.assertEqual(seeded.version(), first_saved["version"])
		self.assertEqual(seeded.saves, 1)

		# Out-of-band child row timestamp newer than the opened version also triggers conflict.
		latest_parent_version = seeded.version()
		newer_row_stamp = site.advance_clock()
		seeded.lines[1]["modified"] = newer_row_stamp
		with self.assertRaises(VersionConflictError) as row_conflict_ctx:
			site.call_save_record(
				SECOND_EDITOR,
				{"items": [{"name": row_names[1], "quantity": 77}]},
				record_name=seeded.name,
				version=latest_parent_version,
			)
		self.assertEqual(row_conflict_ctx.exception.http_status_code, 409)
		self.assertEqual(seeded.lines[1]["quantity"], 1)
		conflict_payload = site.last_response.get("conflict")
		self.assertEqual(
			conflict_payload,
			{
				"code": "VersionConflictError",
				"doctype": QUOTATION_DOCTYPE,
				"name": seeded.name,
				"current_version": str(newer_row_stamp),
			},
		)

		# Reloading the reported current_version allows the member to save cleanly without deadlock.
		recovered_save, _recovered_resp = site.call_save_record(
			SECOND_EDITOR,
			{
				"items": [
					{"name": row_names[0], "quantity": 10},
					{"name": row_names[1], "quantity": 77},
					{"name": row_names[2], "quantity": 3},
				]
			},
			record_name=seeded.name,
			version=str(newer_row_stamp),
		)
		self.assertGreater(recovered_save["version"], str(newer_row_stamp))
		self.assertEqual(seeded.lines[1]["quantity"], 77)

	def test_foreign_document_row_name_is_refused_on_edit_and_create(self):
		"""Boundary: a child row `name` from another quotation cannot be modified or hijacked."""
		site = CC378TrialSite("cc-p378-foreign-row")
		first_quotation = site.seed_quotation(
			{"customer_name": "Birinci Müşteri", "currency": "TRY"},
			_three_quotation_lines(),
		)
		other_quotation = site.seed_quotation(
			{"customer_name": "İkinci Müşteri", "currency": "TRY"},
			[{"description": "Başka Belge Kalemi", "quantity": 1, "unit_price": 500.0}],
		)
		foreign_row_name = str(other_quotation.lines[0]["name"])
		first_before = copy.deepcopy(first_quotation.lines)
		other_before = copy.deepcopy(other_quotation.lines)

		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"items": [
						{"name": str(first_quotation.lines[0]["name"]), "quantity": 2},
						{"name": foreign_row_name, "quantity": 999},
					]
				},
				record_name=first_quotation.name,
				version=first_quotation.version(),
			)

		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"customer_name": "Yeni Teklif",
					"items": [{"name": foreign_row_name, "description": "Sızma", "quantity": 1}],
				},
			)

		self.assertEqual(first_quotation.lines, first_before)
		self.assertEqual(other_quotation.lines, other_before)
		self.assertEqual(set(site.quotations), {first_quotation.name, other_quotation.name})

	def test_viewer_without_create_permission_cannot_create_quotation(self):
		"""Creating a new quotation requires `create` permission even when `write` is granted."""
		site = CC378TrialSite("cc-p378-no-create")
		for member in (READ_ONLY_MEMBER, EDIT_ONLY_MEMBER):
			with self.subTest(member=member), self.assertRaises(site.permission_error):
				site.call_save_record(
					member,
					{"customer_name": "Yetkisiz Kayıt", "items": _three_quotation_lines()},
				)
		self.assertEqual(site.quotations, {})

	def test_child_row_validation_nfc_masks_bounds_and_per_row_version(self):
		"""Child rows enforce masked placeholder refusal, NFC normalization, number bounds and row version."""
		site = CC378TrialSite(
			"cc-p378-row-guards",
			sensitivity_policy={
				LINE_DOCTYPE: {
					"tax_identity": {
						"masked": True,
						"visible_trailing_digits": 2,
						"unmasked_roles": ["CC378 Sales Approver"],
					}
				}
			},
		)
		seeded = site.seed_quotation(
			{"customer_name": "Akdeniz Enerji A.Ş.", "currency": "TRY"},
			_three_quotation_lines(),
		)
		first_row_name = str(seeded.lines[0]["name"])
		second_row_name = str(seeded.lines[1]["name"])

		# Even an unmasked approver cannot overwrite a sensitive child field with masked display text.
		with self.assertRaises(record_edit.InvalidSaveRequest):
			site.call_save_record(
				APPROVER_MEMBER,
				{"items": [{"name": first_row_name, "tax_identity": "********90"}]},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Partial name/version pairs, duplicate row names, read-only child fields and system columns fail 400.
		for bad_form in (
			({"customer_name": "Eksik Sürüm"}, seeded.name, None),
			({"customer_name": "Eksik Ad"}, None, seeded.version()),
			(
				{"items": [{"name": first_row_name, "quantity": 1}, {"name": first_row_name, "quantity": 2}]},
				seeded.name,
				seeded.version(),
			),
			({"items": [{"name": first_row_name, "line_total": 999.0}]}, seeded.name, seeded.version()),
			({"items": [{"name": first_row_name, "parent": "OTHER"}]}, seeded.name, seeded.version()),
		):
			payload, target_name, target_version = bad_form
			with self.subTest(payload=payload), self.assertRaises(record_edit.InvalidSaveRequest):
				site.call_save_record(
					FIRST_EDITOR,
					payload,
					record_name=target_name,
					version=target_version,
				)

		# Child number bounds run after write permission checks and refuse quantity < 1 with HTTP 417.
		with self.assertRaises(record_edit.number_bounds.NumberOutOfRange):
			site.call_save_record(
				FIRST_EDITOR,
				{"items": [{"name": first_row_name, "quantity": 0}]},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Per-row version mismatch raises VersionConflictError (409).
		with self.assertRaises(VersionConflictError):
			site.call_save_record(
				FIRST_EDITOR,
				{
					"items": [
						{
							"name": first_row_name,
							"version": "2026-01-01 00:00:00.000000",
							"quantity": 3,
						}
					]
				},
				record_name=seeded.name,
				version=seeded.version(),
			)

		# Decomposed NFD text in a child row is normalized to NFC, and clearing all rows deletes them.
		decomposed_text = "Kafe\u0301 Hizmeti"
		site.call_save_record(
			FIRST_EDITOR,
			{"items": [{"name": second_row_name, "description": decomposed_text, "quantity": 4}]},
			record_name=seeded.name,
			version=seeded.version(),
		)
		self.assertEqual(len(seeded.lines), 1)
		self.assertEqual(seeded.lines[0]["name"], second_row_name)
		self.assertEqual(seeded.lines[0]["description"], "Kaf\u00e9 Hizmeti")

		site.call_save_record(
			FIRST_EDITOR,
			{"items": []},
			record_name=seeded.name,
			version=seeded.version(),
		)
		self.assertEqual(seeded.lines, [])

	def test_explicit_user_mask_and_shared_write_level_on_table_field(self):
		"""Direct `check_writable` enforces `user` masks and shared write access on table fields."""
		site = CC378TrialSite("cc-p378-explicit-mask")
		for meta in site.metas.values():
			meta.current_session_user = "Administrator"
		shared_writers: set[str] = set()

		def admin_throw(message: str, exc_type=None):
			chosen = exc_type or site.validation_error
			raise chosen(message)

		def get_shared(doctype: str, target_user: str, rights=None, limit: int = 1):
			if doctype == QUOTATION_DOCTYPE and "write" in (rights or ()) and target_user in shared_writers:
				return ["CC378-QTN-0001"]
			return []

		admin_runtime = SimpleNamespace(
			conf=site.conf,
			session=SimpleNamespace(user="Administrator"),
			local=SimpleNamespace(site=site.site_name, response={}, response_headers={}),
			share=SimpleNamespace(get_shared=get_shared),
			get_meta=lambda doctype: site.metas[doctype],
			get_roles=lambda account=None: list(site.user_roles.get(account or "", [])),
			_=lambda text, lang=None, context=None: text,
			throw=admin_throw,
			PermissionError=site.permission_error,
			ValidationError=site.validation_error,
		)
		with (
			patch.object(record_edit, "frappe", admin_runtime),
			patch.object(record_edit, "get_permitted_fields", site.permitted_columns),
			patch.object(record_edit.number_bounds, "frappe", admin_runtime),
			patch.object(session_locale, "frappe", admin_runtime),
		):
			with self.assertRaises(site.permission_error):
				record_edit.check_writable(
					QUOTATION_DOCTYPE,
					FIRST_EDITOR,
					{"items": [{"description": "Kalem", "supplier_code": "SUP-HIDDEN"}]},
					creating=True,
				)
			with self.assertRaises(site.permission_error):
				record_edit.check_writable(
					QUOTATION_DOCTYPE,
					READ_ONLY_MEMBER,
					{"items": []},
				)
			shared_writers.add(READ_ONLY_MEMBER)
			record_edit.check_writable(
				QUOTATION_DOCTYPE,
				READ_ONLY_MEMBER,
				{"items": []},
			)


if __name__ == "__main__":
	unittest.main()
