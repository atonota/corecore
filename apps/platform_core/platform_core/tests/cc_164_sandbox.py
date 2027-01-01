# SPDX-License-Identifier: MIT
"""CC-164 test sandbox: Frappe stand-ins, product module loader, fake metadata and test doubles.

`test_cc_164.py` holds the CC-164-A and CC-164-B checks. This module holds the harness they share.
Without a real Frappe install, the product modules load against minimal stand-ins. Each check still
builds its own isolated `CC164Sandbox`, so no state is shared between checks.
"""

import csv
import importlib
import importlib.util
import io
import json
import re
import sys
import types
import typing
import unittest
from pathlib import Path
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
	"""Minimal pydantic boundary when no Frappe bench virtualenv is active."""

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

	def ConfigDict(**entries):
		return dict(entries)

	def Field(default=None, ge=None, le=None, max_length=None):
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
		ConfigDict=ConfigDict,
		Field=Field,
		StringConstraints=StringConstraints,
		ValidationError=StandInValidationError,
	)


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the external framework boundary when running outside a Frappe bench."""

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
			permission_version=lambda: "cc164-perm-v1",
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
		pypika_terms = _build_module("pypika.terms", AnalyticFunction=object)
		pypika_functions = _build_module("pypika.functions", Count=None, Sum=None, Avg=None)
		modules["pypika"] = _build_module("pypika", functions=pypika_functions, terms=pypika_terms)
		modules["pypika.terms"] = pypika_terms
		modules["pypika.functions"] = pypika_functions
	return modules


def _load_modules():
	target_names = (
		"platform_core.shell.session_locale",
		"platform_core.shell.api",
		"platform_core.shell.metadata_policy",
		"platform_core.shell.metadata",
		"platform_core.shell.collection",
		"platform_core.shell.list_export",
		"platform_core.shell.record_edit",
		"platform_core.version_check",
		"platform_core.subscription",
		"platform_core.api.collection",
		"platform_core.company_rate_limit",
	)
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in target_names]
	if str(PACKAGE.parent) not in sys.path:
		sys.path.insert(0, str(PACKAGE.parent))
	stand_in_map = _stand_ins()
	previous = {key: sys.modules[key] for key in stand_in_map if key in sys.modules}
	sys.modules.update(stand_in_map)
	try:
		return [importlib.import_module(name) for name in target_names]
	finally:
		for key in stand_in_map:
			if key in previous:
				sys.modules[key] = previous[key]
			else:
				sys.modules.pop(key, None)


(
	session_locale,
	shell_api,
	metadata_policy,
	metadata_mod,
	collection_mod,
	list_export_mod,
	record_edit_mod,
	version_check_mod,
	subscription_mod,
	collection_api,
	company_limit,
) = _load_modules()


class FakeField(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


class FakeMeta:
	"""Isolated DocType definition inside one cc-164 sandbox."""

	def __init__(
		self,
		doctype_name: str,
		field_defs: list[dict],
		*,
		title_field: str = "full_name",
		autoname: str = "hash",
		role_permissions: list[dict] | None = None,
	):
		self.name = doctype_name
		self.module = "CC164 Sandbox"
		self.istable = 0
		self.issingle = 0
		self.is_virtual = 0
		self.title_field = title_field
		self.autoname = autoname
		self._raw_fields = [dict(entry) for entry in field_defs]
		field_defaults = {
			"permlevel": 0,
			"read_only": 0,
			"hidden": 0,
			"in_list_view": 0,
			"in_standard_filter": 0,
			"options": None,
			"mask": 0,
		}
		self.fields = [FakeField(**{**field_defaults, **entry}) for entry in field_defs]
		self._permissions = [
			SimpleNamespace(
				role=perm["role"],
				permlevel=perm.get("permlevel", 0),
				read=perm.get("read", 1),
				write=perm.get("write", 0),
				if_owner=perm.get("if_owner", 0),
			)
			for perm in (
				role_permissions
				or [
					{"role": "CC164 Restricted Viewer", "read": 1, "write": 1},
					{"role": "CC164 Identity Auditor", "read": 1, "write": 1},
				]
			)
		]

	def as_dict(self) -> dict:
		return {
			"name": self.name,
			"module": self.module,
			"title_field": self.title_field,
			"fields": [dict(entry) for entry in self._raw_fields],
		}

	def get_field(self, fieldname: str):
		return next((field for field in self.fields if field.fieldname == fieldname), None)

	def get_valid_columns(self) -> list[str]:
		return ["name", "creation", "modified", *(field.fieldname for field in self.fields)]

	def get_permissions(self):
		return list(self._permissions)

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read"):
		return [field.fieldname for field in self.fields if not field.hidden or permission_type == "read"]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_masked_fields(self, parenttype=None):
		return [field for field in self.fields if field.get("mask")]


def _escape_csv_cell(cell_entry):
	if isinstance(cell_entry, str) and cell_entry[:1] in ("=", "+", "-", "@", "\t", "\r"):
		return "'" + cell_entry
	return cell_entry


class CC164Sandbox:
	"""Isolated cc-164 company site with its own DocType, policy, roles and records."""

	def __init__(
		self,
		site_name: str,
		meta: FakeMeta,
		records: list[dict],
		*,
		user_roles: dict[str, list[str]],
		sensitivity_policy: dict,
	):
		self.site_name = site_name
		self.meta = meta
		self.records = [dict(row) for row in records]
		self.user_roles = {account: list(roles) for account, roles in user_roles.items()}
		self.conf = {"shell_field_sensitivity": json.loads(json.dumps(sensitivity_policy))}
		self.response_headers: dict[str, str] = {}
		self.exported_csv_text = ""
		self.exported_filename = ""

	def _throw(self, message, exc_type=None):
		error_cls = exc_type or ValidationFailedError
		raise error_cls(message)

	def _build_frappe(self, active_user: str, form_params: dict):
		meta = self.meta

		def db_exists(doctype, target_name=None, cache=False):
			if doctype == "DocType" and target_name == meta.name:
				return meta.name
			if doctype == meta.name:
				return any(row["name"] == target_name for row in self.records)
			return None

		def has_perm(doctype, ptype="read", doc=None, user=None, throw=False, print_logs=False):
			account = user or active_user
			if account == "Guest" or account not in self.user_roles:
				if throw:
					raise PermissionDeniedError("Permission denied")
				return False
			if doctype in (meta.name, "User"):
				return True
			if throw:
				raise PermissionDeniedError("Permission denied")
			return False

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
		):
			if doctype != meta.name:
				raise MissingDocumentError(doctype)
			selected_fields = list(fields or ["name"])
			matched = []
			for stored_row in self.records:
				if not self._matches_filters(stored_row, filters or []):
					continue
				matched.append(stored_row)
			sliced = matched[limit_start : limit_start + limit_page_length]
			if as_list:
				return [tuple(row.get(col) for col in selected_fields) for row in sliced]
			return [{col: row.get(col) for col in selected_fields} for row in sliced]

		self.response_headers = {}
		return SimpleNamespace(
			conf=self.conf,
			session=SimpleNamespace(user=active_user),
			local=SimpleNamespace(site=self.site_name, response_headers=self.response_headers, response={}),
			form_dict=dict(form_params),
			db=SimpleNamespace(exists=db_exists),
			get_meta=lambda name: meta if name == meta.name else None,
			get_roles=lambda account=None: list(self.user_roles.get(account or active_user, ())),
			get_hooks=lambda *_args, **_kwargs: {},
			get_installed_apps=lambda **_kwargs: ["frappe", "platform_core"],
			has_permission=has_perm,
			get_list=get_list,
			_=lambda text, context=None: text,
			throw=self._throw,
			msgprint=lambda *_args, **_kwargs: None,
			clear_messages=lambda: None,
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			DoesNotExistError=MissingDocumentError,
		)

	@staticmethod
	def _matches_filters(stored_row: dict, conditions: list[tuple]) -> bool:
		for condition in conditions:
			fieldname, operator, operand = condition[-3:]
			cell_entry = stored_row.get(fieldname)
			if operator == "=" and cell_entry != operand:
				return False
			if operator == "!=" and cell_entry == operand:
				return False
			if operator == "in" and cell_entry not in operand:
				return False
			if operator == "like":
				pattern = "^" + re.escape(str(operand)).replace("%", ".*") + "$"
				if not re.match(pattern, str(cell_entry or "")):
					return False
		return True

	def _capture_csv(self, table: list[list], filename: str, _layout=None) -> None:
		buffer = io.StringIO()
		writer = csv.writer(buffer)
		for row in table:
			writer.writerow([_escape_csv_cell(col) for col in row])
		self.exported_csv_text = buffer.getvalue()
		self.exported_filename = filename

	def _permitted_fields(self, doctype, parenttype=None, user=None, permission_type="read", ignore_virtual=True):
		if doctype != self.meta.name:
			return []
		doc_fields = [
			field.fieldname for field in self.meta.fields if not field.hidden or permission_type == "read"
		]
		if permission_type == "read":
			return ["name", "creation", "modified", *doc_fields]
		return doc_fields

	def call_group_summary(self, user: str, **query_params) -> dict:
		params = {"doctype": self.meta.name, **query_params}
		fake_frappe = self._build_frappe(user, params)
		with (
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None),
			patch.object(collection_mod, "frappe", fake_frappe),
			patch.object(collection_mod, "get_permitted_fields", self._permitted_fields),
			patch.object(session_locale, "frappe", fake_frappe),
		):
			return collection_api.group_summary()

	def call_list_records(self, user: str, **query_params) -> list[dict]:
		params = {"doctype": self.meta.name, **query_params}
		fake_frappe = self._build_frappe(user, params)
		with (
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None),
			patch.object(collection_mod, "frappe", fake_frappe),
			patch.object(collection_mod, "get_permitted_fields", self._permitted_fields),
			patch.object(session_locale, "frappe", fake_frappe),
		):
			return collection_api.list_records()

	def call_export_list(self, user: str, **query_params) -> tuple[str, list[list[str]]]:
		params = {"doctype": self.meta.name, **query_params}
		fake_frappe = self._build_frappe(user, params)
		self.exported_csv_text = ""
		self.exported_filename = ""
		with (
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None),
			patch.object(subscription_mod, "frappe", fake_frappe),
			patch.object(list_export_mod, "frappe", fake_frappe),
			patch.object(list_export_mod, "send_csv_file", self._capture_csv),
			# The region of the file layout has its own test (CC-P276).
			patch.object(list_export_mod, "user_decimal_mark", lambda account: "."),
			patch.object(metadata_mod, "frappe", fake_frappe),
			patch.object(metadata_mod, "has_permission", fake_frappe.has_permission),
			patch.object(metadata_mod, "is_system_user", lambda account: False),
			patch.object(metadata_mod, "permission_version", lambda: "cc164-perm-v1"),
			# Label translation has its own test (CC-159). Here labels keep their source text.
			patch.object(metadata_mod, "label_translator", lambda account, **_options: lambda text, **_kwargs: text),
			patch.object(metadata_policy, "frappe", fake_frappe),
			patch.object(session_locale, "frappe", fake_frappe),
		):
			collection_api.export_list()
		parsed_rows = list(csv.reader(io.StringIO(self.exported_csv_text)))
		return self.exported_csv_text, parsed_rows

	def call_get_doctype(self, user: str) -> dict:
		fake_frappe = self._build_frappe(user, {"doctype": self.meta.name})
		with (
			patch.object(metadata_mod, "frappe", fake_frappe),
			patch.object(metadata_mod, "has_permission", fake_frappe.has_permission),
			patch.object(metadata_mod, "is_system_user", lambda account: False),
			patch.object(metadata_mod, "permission_version", lambda: "cc164-perm-v1"),
			# Label translation has its own test (CC-159). Here labels keep their source text.
			patch.object(metadata_mod, "label_translator", lambda account, **_options: lambda text, **_kwargs: text),
			patch.object(metadata_policy, "frappe", fake_frappe),
			patch.object(session_locale, "frappe", fake_frappe),
		):
			return metadata_mod.get_doctype(self.meta.name, user)

	def call_save_record(self, user: str, record_name: str, field_changes: dict) -> dict:
		stored = next(row for row in self.records if row["name"] == record_name)
		params = {
			"doctype": self.meta.name,
			"name": record_name,
			"version": stored["modified"],
			"values": field_changes,
		}
		fake_frappe = self._build_frappe(user, params)

		class RowDoc:
			doctype = self.meta.name
			name = record_name
			modified = stored["modified"]

			@staticmethod
			def check_permission(ptype):
				if ptype != "write":
					raise AssertionError(ptype)

			@staticmethod
			def update(changes):
				stored.update(changes)

			@staticmethod
			def save():
				stored["modified"] = "2026-12-25 14:10:00.000000"
				RowDoc.modified = stored["modified"]

		fake_frappe.get_doc = lambda doctype, name, for_update=False: RowDoc
		with (
			patch.object(collection_api, "frappe", fake_frappe),
			patch.object(collection_api, "require_session", return_value=user),
			patch.object(company_limit, "enforce", lambda *_args, **_kwargs: None),
			patch.object(record_edit_mod, "frappe", fake_frappe),
			patch.object(record_edit_mod, "get_permitted_fields", self._permitted_fields),
			patch.object(version_check_mod, "frappe", fake_frappe),
			patch.object(version_check_mod, "_", fake_frappe._),
			patch.object(session_locale, "frappe", fake_frappe),
		):
			return collection_api.save_record()


class RecordingSensitivityPolicy:
	"""Constructor-injected policy test double that records every lookup."""

	def __init__(self, rules_by_field: dict[tuple[str, str], object]):
		self._rules = dict(rules_by_field)
		self.lookups: list[tuple[str, str]] = []

	def rule_for(self, doctype: str, fieldname: str):
		self.lookups.append((doctype, fieldname))
		return self._rules.get((doctype, fieldname))


class StaticRoleService:
	"""Constructor-injected role reader test double."""

	def __init__(self, mapping: dict[str, set[str]]):
		self._mapping = {account: frozenset(roles) for account, roles in mapping.items()}
		self.queries: list[str] = []

	def roles_for(self, user: str) -> frozenset[str]:
		self.queries.append(user)
		return self._mapping.get(user, frozenset())
