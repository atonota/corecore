# SPDX-License-Identifier: MIT
"""CC-88: restrict field reading by operation purpose separately from record access.

Expected behaviour comes from task CC-88:

- Allowed read operations come from the field policy (`shell_field_purposes` and `read_purposes`).
- Operation purpose (`display` vs `export`) is checked separately from record access.
- CC-88-A: the "screen display permission" example runs in its own isolated site sandbox.
  The permitted field value is read on screen through the product entry points.
- CC-88-B: the "export request" example runs in a separate isolated site sandbox.
  The export-forbidden field does not appear in the exported output.

The invented DocTypes and sample records live only in this test file.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
import re
import sys
import types
import typing
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from platform_core.site_guard import InMemorySessionSiteStore, RequestSiteContext, SiteGuard

PACKAGE = Path(__file__).resolve().parents[1]
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None


def _make_module(module_name: str, **attributes) -> types.ModuleType:
	created = types.ModuleType(module_name)
	created.__dict__.update(attributes)
	return created


def _pydantic_stand_in() -> types.ModuleType:
	"""Minimal Pydantic v2 stand-in when pydantic is not installed locally."""
	sentinel = object()

	class StandInValidationError(ValueError):
		pass

	class StringConstraints:
		def __init__(
			self,
			*,
			strip_whitespace: bool = False,
			min_length: int | None = None,
			max_length: int | None = None,
			pattern: str | None = None,
		) -> None:
			self.strip_whitespace = strip_whitespace
			self.min_length = min_length
			self.max_length = max_length
			self.pattern = pattern

	def field_spec(default=sentinel, **constraints):
		return SimpleNamespace(default=default, constraints=constraints)

	def config_dict(**entries) -> dict:
		return dict(entries)

	def _validate_single(raw_input, annotation, constraints: dict):
		origin = typing.get_origin(annotation)
		if origin is typing.Union or isinstance(annotation, types.UnionType):
			branches = typing.get_args(annotation)
			if raw_input is None and type(None) in branches:
				return None
			non_none = [branch for branch in branches if branch is not type(None)]
			for branch in non_none:
				try:
					return _validate_single(raw_input, branch, constraints)
				except StandInValidationError:
					continue
			raise StandInValidationError("Value did not match union branches.")
		if origin is typing.Annotated:
			args = typing.get_args(annotation)
			base_type = args[0]
			candidate = _validate_single(raw_input, base_type, constraints)
			for meta_rule in args[1:]:
				if isinstance(meta_rule, StringConstraints):
					if not isinstance(candidate, str):
						raise StandInValidationError("Expected a string.")
					if meta_rule.strip_whitespace:
						candidate = candidate.strip()
					if meta_rule.min_length is not None and len(candidate) < meta_rule.min_length:
						raise StandInValidationError("String is shorter than min_length.")
					if meta_rule.max_length is not None and len(candidate) > meta_rule.max_length:
						raise StandInValidationError("String exceeds max_length.")
					if meta_rule.pattern is not None and not re.fullmatch(meta_rule.pattern, candidate):
						raise StandInValidationError("String failed pattern check.")
			return candidate
		if origin is typing.Literal:
			allowed_literals = typing.get_args(annotation)
			if raw_input not in allowed_literals or isinstance(raw_input, bool):
				raise StandInValidationError("Invalid literal choice.")
			return raw_input
		if annotation is str:
			if not isinstance(raw_input, str):
				raise StandInValidationError("Expected a string.")
			return raw_input
		if annotation is int:
			if isinstance(raw_input, bool):
				raise StandInValidationError("Boolean is not an integer.")
			if isinstance(raw_input, int):
				parsed_int = raw_input
			elif isinstance(raw_input, str) and raw_input.strip().lstrip("-").isdigit():
				parsed_int = int(raw_input.strip())
			else:
				raise StandInValidationError("Expected an integer.")
			if "ge" in constraints and parsed_int < constraints["ge"]:
				raise StandInValidationError("Integer below minimum.")
			if "le" in constraints and parsed_int > constraints["le"]:
				raise StandInValidationError("Integer above maximum.")
			return parsed_int
		return raw_input

	class StandInBaseModel:
		model_config: dict = {}

		def __init_subclass__(cls, **kwargs):
			super().__init_subclass__(**kwargs)
			declared = {}
			defaults = {}
			field_constraints = {}
			merged_config = {}
			for base in reversed(cls.__mro__[1:]):
				declared.update(getattr(base, "_declared_fields", {}))
				defaults.update(getattr(base, "_field_defaults", {}))
				field_constraints.update(getattr(base, "_field_constraints", {}))
				merged_config.update(getattr(base, "model_config", {}))
			merged_config.update(cls.__dict__.get("model_config", {}))
			cls.model_config = merged_config
			own_annotations = inspect.get_annotations(cls, eval_str=True)
			for key, annotation in own_annotations.items():
				declared[key] = annotation
				raw_default = cls.__dict__.get(key, sentinel)
				if isinstance(raw_default, SimpleNamespace) and hasattr(raw_default, "constraints"):
					field_constraints[key] = dict(raw_default.constraints)
					if raw_default.default is not sentinel:
						defaults[key] = raw_default.default
				else:
					field_constraints.setdefault(key, {})
					if raw_default is not sentinel:
						defaults[key] = raw_default
			cls._declared_fields = declared
			cls._field_defaults = defaults
			cls._field_constraints = field_constraints

		def __init__(self, **entries):
			for key, entry in entries.items():
				setattr(self, key, entry)

		@classmethod
		def model_validate(cls, payload):
			if not isinstance(payload, dict):
				raise StandInValidationError("Query must be a mapping.")
			if cls.model_config.get("extra") == "forbid":
				unknown = set(payload) - set(cls._declared_fields)
				if unknown:
					raise StandInValidationError(f"Unknown keys: {sorted(unknown)}")
			resolved = {}
			for key, annotation in cls._declared_fields.items():
				if key in payload:
					resolved[key] = _validate_single(
						payload[key], annotation, cls._field_constraints.get(key, {})
					)
				elif key in cls._field_defaults:
					resolved[key] = cls._field_defaults[key]
				else:
					raise StandInValidationError(f"Missing required field: {key}")
			return cls(**resolved)

	return _make_module(
		"pydantic",
		BaseModel=StandInBaseModel,
		ConfigDict=config_dict,
		Field=field_spec,
		StringConstraints=StringConstraints,
		ValidationError=StandInValidationError,
	)


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand-in framework modules when Frappe and bench packages are not installed."""

	def decorator(*_args, **_kwargs):
		return lambda function: function

	class ValidationError(Exception):
		pass

	class DoesNotExistError(Exception):
		pass

	class TimestampMismatchError(ValidationError):
		pass

	modules: dict[str, types.ModuleType] = {}
	if importlib.util.find_spec("pydantic") is None:
		modules["pydantic"] = _pydantic_stand_in()
	if importlib.util.find_spec("pypika") is None:
		pypika_terms = _make_module("pypika.terms", AnalyticFunction=object)
		modules["pypika"] = _make_module(
			"pypika",
			functions=SimpleNamespace(Count=None, Sum=None, Avg=None),
			terms=pypika_terms,
		)
		modules["pypika.terms"] = pypika_terms

	def stand_in_throw(message: str, exc=ValidationError):
		if isinstance(exc, type) and issubclass(exc, BaseException):
			raise exc(message)
		raise ValidationError(message)

	frappe = _make_module(
		"frappe",
		whitelist=decorator,
		_=lambda text, context=None: text,
		throw=stand_in_throw,
		PermissionError=PermissionError,
		ValidationError=ValidationError,
		DoesNotExistError=DoesNotExistError,
		TimestampMismatchError=TimestampMismatchError,
	)
	api_pkg = _make_module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	modules.update(
		{
			"frappe": frappe,
			"frappe.rate_limiter": _make_module("frappe.rate_limiter", rate_limit=decorator),
			"frappe.model": _make_module(
				"frappe.model",
				NO_VALUE_FIELDS=("Section Break", "Column Break", "Tab Break"),
				get_permitted_fields=None,
				numeric_fieldtypes=("Int", "Long Int", "Float", "Currency", "Percent"),
			),
			"frappe.model.document": _make_module("frappe.model.document", get_controller=lambda _dt: object),
			"frappe.permissions": _make_module(
				"frappe.permissions", has_permission=None, is_system_user=None
			),
			"frappe.utils": _make_module(
				"frappe.utils",
				cstr=lambda raw: "" if raw is None else str(raw),
			),
			"frappe.utils.csvutils": _make_module("frappe.utils.csvutils", build_csv_response=None),
			"requests": _make_module("requests", post=None, RequestException=OSError),
			"platform_core.api": api_pkg,
			"platform_core.shell.http": _make_module(
				"platform_core.shell.http",
				conditional_response=lambda payload, _user, _compact: payload,
				no_store=None,
				require_session=None,
			),
			"platform_core.shell.cache": _make_module(
				"platform_core.shell.cache", permission_version=lambda: "1"
			),
		}
	)
	return modules


def _load_product_modules():
	target_names = (
		"platform_core.api.meta",
		"platform_core.api.collection",
		"platform_core.shell.field_purpose",
		"platform_core.shell.metadata",
		"platform_core.shell.metadata_policy",
		"platform_core.shell.request_policy",
		"platform_core.shell.collection",
		"platform_core.shell.list_export",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in target_names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in target_names]


(
	meta_api,
	collection_api,
	field_purpose_mod,
	metadata_mod,
	metadata_policy_mod,
	request_policy_mod,
	collection_mod,
	list_export_mod,
	company_limit,
) = _load_product_modules()


class _FieldSpec(SimpleNamespace):
	def get(self, key: str, default=None):
		return getattr(self, key, default)


class _SandboxMeta:
	"""Isolated Frappe Meta representation for one synthetic DocType in a cc-88 sandbox."""

	def __init__(
		self,
		doctype_name: str,
		field_rows: list[dict],
		*,
		title_field: str | None = None,
		autoname: str = "",
	) -> None:
		self.name = doctype_name
		self.istable = 0
		self.issingle = 0
		self.is_virtual = 0
		self.autoname = autoname
		self.title_field = title_field
		self._field_rows = [dict(row) for row in field_rows]
		self.fields = [_FieldSpec(permlevel=0, **row) for row in self._field_rows]
		self._fields_by_name = {field.fieldname: field for field in self.fields}

	def as_dict(self) -> dict:
		return {
			"name": self.name,
			"module": "CC88 Trial",
			"title_field": self.title_field,
			"fields": [dict(row) for row in self._field_rows],
		}

	def get_field(self, fieldname: str):
		return self._fields_by_name.get(fieldname)

	def get_valid_columns(self) -> list[str]:
		return ["name", "creation", "modified", "idx", *self._fields_by_name.keys()]

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read") -> list[str]:
		return [field.fieldname for field in self.fields if int(field.permlevel or 0) == 0]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None) -> list[int]:
		return [0]

	def get_masked_fields(self, parenttype=None) -> list:
		return []

	def get_permissions(self) -> list:
		return [SimpleNamespace(role="CC88 Member", permlevel=0, read=1, write=0, if_owner=0)]


class _CC88SiteSandbox:
	"""Self-contained tenant site sandbox with its own records, permissions and field policies."""

	def __init__(
		self,
		*,
		site_name: str,
		user: str,
		meta: _SandboxMeta,
		site_config: dict | None = None,
	) -> None:
		self.site_name = site_name
		self.user = user
		self.meta = meta
		self.site_config = dict(site_config or {})
		self.records: list[dict] = []
		self.readable_records: dict[str, set[str]] = {}
		self.doctype_readers: set[str] = {user}
		self.exported_tables: list[tuple[list[list], str]] = []
		self.response_headers: dict[str, str] = {}

	def add_record(self, record_id: str, *, readers: tuple[str, ...], **field_values) -> None:
		stored_row = {
			"name": record_id,
			"creation": "2026-12-25 09:00:00",
			"modified": "2026-12-25 09:30:00",
			**field_values,
		}
		self.records.append(stored_row)
		self.readable_records[record_id] = set(readers)

	def _has_permission(self, doctype: str, ptype: str = "read", doc=None, user: str | None = None, **kwargs):
		actor = user or self.user
		if doctype == "User":
			return ptype == "read" and doc == actor
		if doctype != self.meta.name or ptype != "read":
			return False
		if actor not in self.doctype_readers:
			return False
		if doc is not None:
			record_id = doc if isinstance(doc, str) else getattr(doc, "name", None)
			if record_id not in self.readable_records or actor not in self.readable_records[record_id]:
				if kwargs.get("throw"):
					raise PermissionError("Record access denied.")
				return False
		return True

	def _get_list(
		self,
		doctype: str,
		*,
		fields: list[str],
		filters=None,
		order_by: str | None = None,
		limit_start: int = 0,
		limit_page_length: int = 20,
		parent_doctype: str | None = None,
		user: str | None = None,
		as_list: bool = False,
	):
		actor = user or self.user
		if not self._has_permission(doctype, "read", user=actor):
			raise PermissionError("DocType access denied.")
		visible_rows = []
		for stored_row in self.records:
			if actor not in self.readable_records.get(stored_row["name"], set()):
				continue
			if not self._matches_filters(stored_row, filters or []):
				continue
			if as_list:
				visible_rows.append([stored_row.get(column_name) for column_name in fields])
			else:
				visible_rows.append({column_name: stored_row.get(column_name) for column_name in fields})
		return visible_rows[limit_start : limit_start + limit_page_length]

	@staticmethod
	def _matches_filters(stored_row: dict, conditions: list[tuple]) -> bool:
		for fieldname, operator, operand in conditions:
			cell_value = stored_row.get(fieldname)
			if operator == "=" and cell_value != operand:
				return False
			if operator == "!=" and cell_value == operand:
				return False
			if operator == "in" and cell_value not in operand:
				return False
		return True

	def _build_frappe(self, form_dict: dict):
		self.response_headers = {}
		validation_error_cls = request_policy_mod.frappe.ValidationError
		does_not_exist_cls = getattr(collection_mod.frappe, "DoesNotExistError", LookupError)

		def throw(message: str, exc=validation_error_cls):
			if isinstance(exc, type) and issubclass(exc, BaseException):
				raise exc(message)
			raise RuntimeError(message)

		return SimpleNamespace(
			session=SimpleNamespace(user=self.user),
			local=SimpleNamespace(
				site=self.site_name,
				response_headers=self.response_headers,
				response={},
			),
			conf=self.site_config,
			form_dict=form_dict,
			db=SimpleNamespace(
				exists=lambda kind, target_name, cache=False: (
					target_name if kind == "DocType" and target_name == self.meta.name else None
				)
			),
			get_meta=lambda target_name: self.meta,
			get_roles=lambda _account: ["CC88 Member"],
			get_hooks=lambda _hook_name: {},
			get_list=self._get_list,
			has_permission=self._has_permission,
			_=lambda text, context=None: text,
			throw=throw,
			msgprint=lambda *_args, **_kwargs: None,
			PermissionError=PermissionError,
			ValidationError=validation_error_cls,
			DoesNotExistError=does_not_exist_cls,
		)

	def _guarded_session(self, route_path: str, session_site: str | None = None):
		bound_site = session_site or self.site_name
		store = InMemorySessionSiteStore()
		store.bind_site("sid-" + bound_site, bound_site)
		context = RequestSiteContext(
			active_site=self.site_name,
			initialised=True,
			method="GET",
			path=route_path,
			command="",
			host_site=self.site_name,
			header_site="",
			query_site="",
			edge_forwarded=False,
			has_authorization_header=False,
			raw_session_id="sid-" + bound_site,
			session_id="sid-" + bound_site,
			session_user=self.user,
			session_site=bound_site,
		)
		def deny_site() -> None:
			raise PermissionError("Cross-site request denied.")

		runtime = SimpleNamespace(
			active_site=lambda: self.site_name,
			current_session=lambda: ("sid-" + self.site_name, self.user),
			request_context=lambda: context,
			clear_untrusted_session=lambda: None,
			deny=deny_site,
		)
		guard = SiteGuard(runtime, store)

		def require_session() -> str:
			guard.verify_request(after_auth=True)
			if not self.user or self.user == "Guest":
				raise PermissionError("Guest session denied.")
			return self.user

		return require_session

	def call_list_records(
		self,
		*,
		fields: list[str],
		filters: dict | list | None = None,
		session_site: str | None = None,
	):
		form_params = {"doctype": self.meta.name, "fields": json.dumps(fields)}
		if filters is not None:
			form_params["filters"] = json.dumps(filters)
		fake_frappe = self._build_frappe(form_params)
		session_fn = self._guarded_session(
			"/api/method/platform_core.api.collection.list_records", session_site
		)
		permitted = self.meta.get_permitted_fieldnames()
		with self._active_patches(fake_frappe, session_fn, permitted):
			return collection_api.list_records()

	def call_export_list(self, *, fields: list[str] | None = None, filters=None, sort: str = "modified"):
		form_params: dict[str, object] = {"doctype": self.meta.name, "sort": sort}
		if fields is not None:
			form_params["fields"] = json.dumps(fields)
		if filters is not None:
			form_params["filters"] = json.dumps(filters)
		fake_frappe = self._build_frappe(form_params)
		session_fn = self._guarded_session("/api/method/platform_core.api.collection.export_list")
		permitted = self.meta.get_permitted_fieldnames()
		self.exported_tables.clear()
		with self._active_patches(fake_frappe, session_fn, permitted):
			collection_api.export_list()
		return self.exported_tables[-1]

	def call_get_schema(self, *, purpose: str = "display") -> dict:
		form_params = {"doctype": self.meta.name, "purpose": purpose}
		fake_frappe = self._build_frappe(form_params)
		session_fn = self._guarded_session("/api/method/platform_core.api.meta.get_schema")
		permitted = self.meta.get_permitted_fieldnames()
		with self._active_patches(fake_frappe, session_fn, permitted):
			return meta_api.get_schema(doctype=self.meta.name, purpose=purpose)

	def call_get_doctype(self, *, purpose: str = "display") -> dict:
		form_params = {"doctype": self.meta.name, "purpose": purpose}
		fake_frappe = self._build_frappe(form_params)
		session_fn = self._guarded_session("/api/method/platform_core.api.meta.get_doctype")
		permitted = self.meta.get_permitted_fieldnames()
		with self._active_patches(fake_frappe, session_fn, permitted):
			return meta_api.get_doctype(doctype=self.meta.name, purpose=purpose)

	def call_validate_policy(self) -> dict:
		fake_frappe = self._build_frappe({})
		fake_frappe.only_for = lambda *_args, **_kwargs: None
		session_fn = self._guarded_session("/api/method/platform_core.api.meta.validate_mobile_policy")
		permitted = self.meta.get_permitted_fieldnames()
		with self._active_patches(fake_frappe, session_fn, permitted):
			return meta_api.validate_mobile_policy()

	def _active_patches(self, fake_frappe, session_fn, permitted_fields: list[str]):
		from contextlib import ExitStack

		stack = ExitStack()
		if not REAL_FRAPPE:
			stack.enter_context(
				patch.dict(
					sys.modules,
					{
						"frappe": fake_frappe,
						"platform_core.api.meta": meta_api,
						"platform_core.api.collection": collection_api,
						"platform_core.shell.field_purpose": field_purpose_mod,
						"platform_core.shell.metadata": metadata_mod,
						"platform_core.shell.metadata_policy": metadata_policy_mod,
						"platform_core.shell.request_policy": request_policy_mod,
						"platform_core.shell.collection": collection_mod,
						"platform_core.shell.list_export": list_export_mod,
					},
				)
			)
		for target_mod in (
			meta_api,
			collection_api,
			field_purpose_mod,
			metadata_mod,
			metadata_policy_mod,
			request_policy_mod,
			collection_mod,
			list_export_mod,
		):
			stack.enter_context(patch.object(target_mod, "frappe", fake_frappe))
		stack.enter_context(patch.object(meta_api, "require_session", session_fn))
		stack.enter_context(
			patch.object(meta_api, "conditional_response", lambda payload, _user, _compact: payload)
		)
		stack.enter_context(patch.object(collection_api, "require_session", session_fn))
		# CC-P199 has its own company limit test. Here the company counter is left out.
		stack.enter_context(patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None))
		stack.enter_context(
			patch.object(
				metadata_mod,
				"has_permission",
				lambda dt, ptype="read", user=None, print_logs=False: self._has_permission(
					dt, ptype, user=user
				),
			)
		)
		stack.enter_context(patch.object(metadata_mod, "is_system_user", return_value=False))
		stack.enter_context(patch.object(metadata_mod, "verified_mobile_request", return_value=False))
		stack.enter_context(patch.object(metadata_mod, "permission_version", return_value="1"))
		# Label translation (CC-159) and the subscription export gate have their own tests.
		stack.enter_context(
			patch.object(metadata_mod, "label_translator", return_value=lambda text, **_kwargs: text)
		)
		stack.enter_context(patch.object(collection_api, "require_export", lambda _doctype: None))
		stack.enter_context(
			patch.object(
				collection_mod,
				"get_permitted_fields",
				lambda *_args, **_kwargs: ["name", "creation", "modified", "idx", *permitted_fields],
			)
		)
		stack.enter_context(
			patch.object(
				list_export_mod,
				"send_csv_file",
				lambda rows, filename, _layout: self.exported_tables.append((rows, filename)),
			)
		)
		# The region of the file layout has its own test (CC-P276).
		stack.enter_context(patch.object(list_export_mod, "user_language_region", lambda account: None))
		return stack


class TestCC88ScreenDisplayPermission(unittest.TestCase):
	"""CC-88-A: isolated sandbox for the screen display permission example."""

	SITE = "screen-a.cc-88.test"
	READER = "reader-a@cc-88.test"
	OTHER_MEMBER = "other-a@cc-88.test"
	DOCTYPE = "CC88 Screen Trial"

	def setUp(self) -> None:
		self.meta = _SandboxMeta(
			self.DOCTYPE,
			[
				{"fieldname": "subject", "fieldtype": "Data", "label": "Subject", "in_list_view": 1},
				{
					"fieldname": "screen_only_note",
					"fieldtype": "Data",
					"label": "Screen Note",
					"in_list_view": 1,
				},
				{
					"fieldname": "closed_audit_code",
					"fieldtype": "Data",
					"label": "Closed Audit Code",
				},
			],
			title_field="subject",
		)
		self.sandbox = _CC88SiteSandbox(
			site_name=self.SITE,
			user=self.READER,
			meta=self.meta,
			site_config={
				"shell_field_purposes": {
					self.DOCTYPE: {
						"subject": ["display", "export"],
						"screen_only_note": ["display"],
						"closed_audit_code": [],
					}
				}
			},
		)
		self.sandbox.add_record(
			"CC88-A-0001",
			readers=(self.READER,),
			subject="Visible card",
			screen_only_note="Permitted screen value A1",
			closed_audit_code="Closed code A1",
		)
		self.sandbox.add_record(
			"CC88-A-0002",
			readers=(self.OTHER_MEMBER,),
			subject="Foreign card",
			screen_only_note="Foreign screen value A2",
			closed_audit_code="Closed code A2",
		)

	def test_cc_88_a_permitted_value_is_read_on_screen(self) -> None:
		rows = self.sandbox.call_list_records(fields=["subject", "screen_only_note"])

		self.assertEqual(
			rows,
			[{"subject": "Visible card", "screen_only_note": "Permitted screen value A1"}],
		)
		screen_schema = self.sandbox.call_get_schema(purpose="display")
		self.assertEqual(
			[entry["fieldname"] for entry in screen_schema["fields"]],
			["subject", "screen_only_note"],
		)

	def test_cc_88_a_purpose_is_checked_separately_from_record_access(self) -> None:
		# The reader can read record CC88-A-0001, yet closed_audit_code grants no display purpose.
		with self.assertRaises(PermissionError):
			self.sandbox.call_list_records(fields=["subject", "closed_audit_code"])

		# Even when display purpose is granted on screen_only_note, lack of record access hides the row.
		self.sandbox.readable_records["CC88-A-0001"] = {self.OTHER_MEMBER}
		self.assertEqual(self.sandbox.call_list_records(fields=["subject", "screen_only_note"]), [])

		# Without DocType read access, display is denied before any field value can be read.
		self.sandbox.doctype_readers.clear()
		with self.assertRaises(PermissionError):
			self.sandbox.call_list_records(fields=["subject", "screen_only_note"])


class TestCC88ExportRestriction(unittest.TestCase):
	"""CC-88-B: separate isolated sandbox for the export request example."""

	SITE = "export-b.cc-88.test"
	EXPORTER = "exporter-b@cc-88.test"
	DOCTYPE = "CC88 Export Trial"
	FORBIDDEN_EXPORT_VALUE = "Display-only internal note B1"

	def setUp(self) -> None:
		self.meta = _SandboxMeta(
			self.DOCTYPE,
			[
				{
					"fieldname": "reference_title",
					"fieldtype": "Data",
					"label": "Reference Title",
					"in_list_view": 1,
				},
				{
					"fieldname": "internal_review_note",
					"fieldtype": "Data",
					"label": "Internal Review Note",
					"in_list_view": 1,
				},
			],
			title_field="reference_title",
		)
		self.sandbox = _CC88SiteSandbox(
			site_name=self.SITE,
			user=self.EXPORTER,
			meta=self.meta,
			site_config={
				"shell_field_purposes": {
					self.DOCTYPE: {
						"reference_title": ["display", "export"],
						"internal_review_note": ["display"],
					}
				}
			},
		)
		self.sandbox.add_record(
			"CC88-B-0001",
			readers=(self.EXPORTER,),
			reference_title="Exportable row title",
			internal_review_note=self.FORBIDDEN_EXPORT_VALUE,
		)

	def test_cc_88_b_forbidden_field_is_omitted_from_export_output(self) -> None:
		exported_table, filename = self.sandbox.call_export_list()

		self.assertEqual(filename, "CC88-Export-Trial")
		self.assertEqual(
			exported_table,
			[
				["ID", "Reference Title"],
				["CC88-B-0001", "Exportable row title"],
			],
		)
		serialized = json.dumps(exported_table)
		self.assertNotIn("Internal Review Note", serialized)
		self.assertNotIn("internal_review_note", serialized)
		self.assertNotIn(self.FORBIDDEN_EXPORT_VALUE, serialized)

		export_schema = self.sandbox.call_get_schema(purpose="export")
		self.assertEqual(
			[entry["fieldname"] for entry in export_schema["fields"]],
			["reference_title"],
		)

	def test_cc_88_b_explicit_export_filter_or_sort_on_forbidden_field_is_refused(self) -> None:
		with self.assertRaises(PermissionError):
			self.sandbox.call_export_list(fields=["reference_title", "internal_review_note"])
		with self.assertRaises(PermissionError):
			self.sandbox.call_export_list(filters=[["internal_review_note", "=", self.FORBIDDEN_EXPORT_VALUE]])
		with self.assertRaises(PermissionError):
			self.sandbox.call_export_list(sort="internal_review_note")
		self.assertEqual(self.sandbox.exported_tables, [])


class TestCC88PurposeServiceAndIsolation(unittest.TestCase):
	"""Constructor injection, policy validation and company site isolation tests."""

	def test_constructor_requires_injected_collaborators(self) -> None:
		valid_policy = field_purpose_mod.SiteFieldPurposePolicy(config_reader=dict)
		valid_access = field_purpose_mod.FrappeRecordReadAccess()

		for invalid_policy in (None, object()):
			with self.subTest(policy=invalid_policy), self.assertRaises(TypeError):
				field_purpose_mod.FieldPurposeGuard(invalid_policy, valid_access)

		for invalid_access in (None, object()):
			with self.subTest(access=invalid_access), self.assertRaises(TypeError):
				field_purpose_mod.FieldPurposeGuard(valid_policy, invalid_access)

	def test_guard_evaluates_record_access_and_field_policy_independently(self) -> None:
		class StaticPolicy:
			def __init__(self, mapping: dict[str, frozenset[str]]) -> None:
				self._mapping = mapping

			def allowed_purposes(self, _doctype: str, field: object) -> frozenset[str]:
				fieldname = getattr(field, "fieldname", "")
				return self._mapping.get(fieldname, frozenset())

		class RecordingAccess:
			def __init__(self, permitted: bool) -> None:
				self.permitted = permitted
				self.calls: list[tuple[str, str, object]] = []

			def can_read_record(self, doctype: str, user: str, record: object = None) -> bool:
				self.calls.append((doctype, user, record))
				return self.permitted

		meta = _SandboxMeta(
			"CC88 Unit Trial",
			[
				{"fieldname": "public_title", "fieldtype": "Data", "label": "Public Title"},
				{"fieldname": "screen_memo", "fieldtype": "Data", "label": "Screen Memo"},
			],
		)
		policy = StaticPolicy(
			{
				"public_title": frozenset({"display", "export"}),
				"screen_memo": frozenset({"display"}),
			}
		)
		allowed_access = RecordingAccess(permitted=True)
		guard = field_purpose_mod.FieldPurposeGuard(policy, allowed_access)

		raw_record = {
			"name": "UNIT-1",
			"public_title": "Title 1",
			"screen_memo": "Memo 1",
		}
		readable = {"name", "public_title", "screen_memo"}
		self.assertEqual(
			guard.project_record(
				meta, raw_record, readable, "member@cc-88.test", purpose="display", record="UNIT-1"
			),
			{"name": "UNIT-1", "public_title": "Title 1", "screen_memo": "Memo 1"},
		)
		self.assertEqual(
			guard.project_record(
				meta, raw_record, readable, "member@cc-88.test", purpose="export", record="UNIT-1"
			),
			{"name": "UNIT-1", "public_title": "Title 1"},
		)
		self.assertEqual(len(allowed_access.calls), 2)

		denied_guard = field_purpose_mod.FieldPurposeGuard(policy, RecordingAccess(permitted=False))
		with self.assertRaises(PermissionError):
			denied_guard.project_record(
				meta, raw_record, readable, "member@cc-88.test", purpose="display", record="UNIT-1"
			)

	def test_docfield_purpose_declaration_and_unknown_purpose_rejection(self) -> None:
		meta = _SandboxMeta(
			"CC88 Field Policy Trial",
			[
				{
					"fieldname": "summary_heading",
					"fieldtype": "Data",
					"label": "Summary Heading",
					"in_list_view": 1,
				},
				{
					"fieldname": "desk_only_hint",
					"fieldtype": "Data",
					"label": "Desk Hint",
					"in_list_view": 1,
					"read_purposes": ("display",),
				},
			],
			title_field="summary_heading",
		)
		sandbox = _CC88SiteSandbox(
			site_name="field-rule.cc-88.test",
			user="reader-field@cc-88.test",
			meta=meta,
		)
		sandbox.add_record(
			"CC88-F-1",
			readers=("reader-field@cc-88.test",),
			summary_heading="Heading 1",
			desk_only_hint="Hint on screen only",
		)
		self.assertEqual(
			sandbox.call_list_records(fields=["summary_heading", "desk_only_hint"]),
			[{"summary_heading": "Heading 1", "desk_only_hint": "Hint on screen only"}],
		)
		exported_table, _filename = sandbox.call_export_list()
		self.assertEqual(exported_table, [["ID", "Summary Heading"], ["CC88-F-1", "Heading 1"]])
		with self.assertRaises(request_policy_mod.frappe.ValidationError):
			sandbox.call_get_schema(purpose="bulk_sync")

	def test_invalid_purpose_policy_fails_closed_and_reports_diagnostics(self) -> None:
		meta = _SandboxMeta(
			"CC88 Policy Check",
			[{"fieldname": "note", "fieldtype": "Data", "label": "Note"}],
		)
		sandbox = _CC88SiteSandbox(
			site_name="policy.cc-88.test",
			user="admin@cc-88.test",
			meta=meta,
			site_config={"shell_field_purposes": {"CC88 Policy Check": {"note": ["unsupported"]}}},
		)
		validation = sandbox.call_validate_policy()
		self.assertFalse(validation["valid"])
		self.assertTrue(validation["errors"])
		with self.assertRaises(PermissionError):
			sandbox.call_get_doctype(purpose="display")

	def test_cross_site_session_is_refused(self) -> None:
		meta = _SandboxMeta(
			"CC88 Site Check",
			[{"fieldname": "title", "fieldtype": "Data", "label": "Title"}],
		)
		sandbox = _CC88SiteSandbox(
			site_name="own.cc-88.test",
			user="reader@cc-88.test",
			meta=meta,
		)
		sandbox.add_record("SITE-1", readers=("reader@cc-88.test",), title="Own site title")
		with self.assertRaises(PermissionError):
			sandbox.call_list_records(fields=["title"], session_site="foreign.cc-88.test")


if __name__ == "__main__":
	unittest.main()
