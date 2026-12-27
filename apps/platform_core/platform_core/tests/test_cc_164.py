# SPDX-License-Identifier: MIT
"""CC-164: mask identity values in views and keep raw identity values out of list exports.

Expected behaviour comes from task CC-164:

- Field sensitivity and permitted trailing digits are read through a policy service.
- Services are structured with object-oriented classes and constructor injection.
- CC-164-A ("synthetic identity value" sample): running the view read for a restricted role
  returns only the permitted last two digits of the synthetic identity.
- CC-164-B ("exporting list to file" sample): tested in its own isolated cc-164 sandbox;
  raw identity never enters the exported CSV output.

Each test builds its own isolated cc-164 sandbox (separate site, DocType, users, roles,
policy configuration and records), so CC-164-A and CC-164-B share no state. Both behaviours
are exercised from the product HTTP entry points `platform_core.api.collection.list_records`
and `platform_core.api.collection.export_list`.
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
			patch.object(list_export_mod, "user_language_region", lambda account: None),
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


class TestCC164ViewMasking(unittest.TestCase):
	"""CC-164-A runs in its own isolated cc-164 view sandbox."""

	SYNTHETIC_IDENTITY_ONE = "90000000142"
	SYNTHETIC_IDENTITY_TWO = "90000000789"
	RESTRICTED_USER = "cc164a-restricted@example.test"
	AUDITOR_USER = "cc164a-auditor@example.test"
	DOCTYPE = "CC164 View Profile"

	def _make_view_sandbox(self, *, visible_tail_digits: int = 2) -> CC164Sandbox:
		meta = FakeMeta(
			self.DOCTYPE,
			[
				{"fieldname": "full_name", "fieldtype": "Data", "label": "Full Name", "in_list_view": 1},
				{
					"fieldname": "identity_number",
					"fieldtype": "Data",
					"label": "Identity Number",
					"in_list_view": 1,
				},
				{"fieldname": "department", "fieldtype": "Data", "label": "Department", "in_list_view": 1},
			],
		)
		records = [
			{
				"name": "CC164-VIEW-0001",
				"full_name": "Deneme Katilimcisi Bir",
				"identity_number": self.SYNTHETIC_IDENTITY_ONE,
				"department": "Operasyon",
				"creation": "2026-12-25 10:00:00.000000",
				"modified": "2026-12-25 10:05:00.000000",
			},
			{
				"name": "CC164-VIEW-0002",
				"full_name": "Deneme Katilimcisi Iki",
				"identity_number": self.SYNTHETIC_IDENTITY_TWO,
				"department": "Destek",
				"creation": "2026-12-25 10:01:00.000000",
				"modified": "2026-12-25 10:06:00.000000",
			},
		]
		return CC164Sandbox(
			"cc164-a.example.test",
			meta,
			records,
			user_roles={
				self.RESTRICTED_USER: ["CC164 Restricted Viewer"],
				self.AUDITOR_USER: ["CC164 Identity Auditor"],
			},
			sensitivity_policy={
				self.DOCTYPE: {
					"identity_number": {
						"visible_tail_digits": visible_tail_digits,
						"unmasked_roles": ["CC164 Identity Auditor"],
					}
				}
			},
		)

	def test_cc_164_a_restricted_role_sees_only_last_two_digits_in_view(self):
		"""CC-164-A: with a synthetic identity sample, a restricted role sees only the last two digits."""
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		rows = sandbox.call_list_records(
			self.RESTRICTED_USER,
			fields=json.dumps(["name", "full_name", "identity_number", "department"]),
		)

		self.assertEqual(
			rows,
			[
				{
					"name": "CC164-VIEW-0001",
					"full_name": "Deneme Katilimcisi Bir",
					"identity_number": "*********42",
					"department": "Operasyon",
				},
				{
					"name": "CC164-VIEW-0002",
					"full_name": "Deneme Katilimcisi Iki",
					"identity_number": "*********89",
					"department": "Destek",
				},
			],
		)
		serialized = json.dumps(rows)
		self.assertNotIn(self.SYNTHETIC_IDENTITY_ONE, serialized)
		self.assertNotIn(self.SYNTHETIC_IDENTITY_TWO, serialized)
		self.assertNotIn("900000001", serialized)
		self.assertNotIn("900000007", serialized)
		self.assertEqual([ch for ch in rows[0]["identity_number"] if ch.isdigit()], ["4", "2"])
		self.assertEqual([ch for ch in rows[1]["identity_number"] if ch.isdigit()], ["8", "9"])

	def test_cc_164_a_authorized_role_in_policy_sees_full_identity_in_view(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		rows = sandbox.call_list_records(
			self.AUDITOR_USER,
			fields=json.dumps(["name", "identity_number"]),
		)

		self.assertEqual(
			rows,
			[
				{"name": "CC164-VIEW-0001", "identity_number": self.SYNTHETIC_IDENTITY_ONE},
				{"name": "CC164-VIEW-0002", "identity_number": self.SYNTHETIC_IDENTITY_TWO},
			],
		)

	def test_cc_164_a_policy_controls_permitted_trailing_digits(self):
		for tail_count, expected_first in ((0, "***********"), (2, "*********42"), (4, "*******0142")):
			sandbox = self._make_view_sandbox(visible_tail_digits=tail_count)
			with self.subTest(tail_count=tail_count):
				rows = sandbox.call_list_records(
					self.RESTRICTED_USER,
					fields=json.dumps(["identity_number"]),
				)
				self.assertEqual(rows[0]["identity_number"], expected_first)

	def test_cc_164_a_restricted_role_cannot_probe_raw_identity_via_filter_or_sort(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		for forbidden_params in (
			{"fields": json.dumps(["full_name"]), "filters": json.dumps({"identity_number": self.SYNTHETIC_IDENTITY_ONE})},
			{"fields": json.dumps(["full_name"]), "filters": json.dumps([["identity_number", "like", "900%"]])},
			{"fields": json.dumps(["full_name"]), "order_by": "identity_number asc"},
		):
			with self.subTest(forbidden_params=forbidden_params), self.assertRaises(PermissionDeniedError):
				sandbox.call_list_records(self.RESTRICTED_USER, **forbidden_params)

		with self.assertRaises(PermissionDeniedError):
			sandbox.call_group_summary(self.RESTRICTED_USER, group_by="identity_number")
		with self.assertRaises(PermissionDeniedError):
			sandbox.call_group_summary(
				self.RESTRICTED_USER,
				group_by="department",
				filters=json.dumps([["identity_number", "like", "900%"]]),
			)

	def test_cc_164_a_restricted_role_gets_read_only_schema_and_cannot_overwrite_masked_field(self):
		sandbox = self._make_view_sandbox(visible_tail_digits=2)

		restricted_schema = sandbox.call_get_doctype(self.RESTRICTED_USER)["schema"]
		fields_by_name = {entry["fieldname"]: entry for entry in restricted_schema["fields"]}
		self.assertTrue(fields_by_name["identity_number"]["read_only"])

		with self.assertRaises(PermissionDeniedError):
			sandbox.call_save_record(
				self.RESTRICTED_USER,
				"CC164-VIEW-0001",
				{"identity_number": "90000000999"},
			)
		with self.assertRaises(ValidationFailedError):
			sandbox.call_save_record(
				self.AUDITOR_USER,
				"CC164-VIEW-0001",
				{"identity_number": "*********42"},
			)
		self.assertEqual(sandbox.records[0]["identity_number"], self.SYNTHETIC_IDENTITY_ONE)


class TestCC164ListExportIsolation(unittest.TestCase):
	"""CC-164-B runs in its own separate cc-164 export sandbox, isolated from CC-164-A."""

	EXPORT_SYNTHETIC_ID_FIRST = "88000000317"
	EXPORT_SYNTHETIC_ID_SECOND = "88000000654"
	RESTRICTED_EXPORTER = "cc164b-restricted@example.test"
	AUDITOR_EXPORTER = "cc164b-auditor@example.test"
	EXPORT_DOCTYPE = "CC164 Export Directory"

	def _make_export_sandbox(self, *, autoname: str = "hash", export_tail_digits: int | None = None) -> CC164Sandbox:
		rule_entry: dict[str, object] = {
			"visible_tail_digits": 2,
			"unmasked_roles": ["CC164 Identity Auditor"],
		}
		if export_tail_digits is not None:
			rule_entry["export_tail_digits"] = export_tail_digits
		meta = FakeMeta(
			self.EXPORT_DOCTYPE,
			[
				{"fieldname": "full_name", "fieldtype": "Data", "label": "Full Name", "in_list_view": 1},
				{
					"fieldname": "national_identifier",
					"fieldtype": "Data",
					"label": "National Identifier",
					"in_list_view": 1,
				},
				{"fieldname": "city", "fieldtype": "Data", "label": "City", "in_list_view": 1},
			],
			autoname=autoname,
		)
		first_record_id = (
			self.EXPORT_SYNTHETIC_ID_FIRST if autoname == "field:national_identifier" else "CC164-EXP-0001"
		)
		second_record_id = (
			self.EXPORT_SYNTHETIC_ID_SECOND if autoname == "field:national_identifier" else "CC164-EXP-0002"
		)
		records = [
			{
				"name": first_record_id,
				"full_name": "Aktarim Kaydi Bir",
				"national_identifier": self.EXPORT_SYNTHETIC_ID_FIRST,
				"city": "Ankara",
				"creation": "2026-12-25 11:00:00.000000",
				"modified": "2026-12-25 11:05:00.000000",
			},
			{
				"name": second_record_id,
				"full_name": "Aktarim Kaydi Iki",
				"national_identifier": self.EXPORT_SYNTHETIC_ID_SECOND,
				"city": "Izmir",
				"creation": "2026-12-25 11:01:00.000000",
				"modified": "2026-12-25 11:06:00.000000",
			},
		]
		return CC164Sandbox(
			"cc164-b.example.test",
			meta,
			records,
			user_roles={
				self.RESTRICTED_EXPORTER: ["CC164 Restricted Viewer"],
				self.AUDITOR_EXPORTER: ["CC164 Identity Auditor"],
			},
			sensitivity_policy={
				self.EXPORT_DOCTYPE: {
					"national_identifier": rule_entry,
				}
			},
		)

	def test_cc_164_b_list_export_never_writes_raw_identity_into_file(self):
		"""CC-164-B: exporting the list to a file never puts the raw identity into the CSV output."""
		sandbox = self._make_export_sandbox()

		for account in (self.RESTRICTED_EXPORTER, self.AUDITOR_EXPORTER):
			with self.subTest(account=account):
				csv_text, csv_rows = sandbox.call_export_list(account)
				self.assertEqual(csv_rows[0], ["ID", "Full Name", "National Identifier", "City"])
				self.assertEqual(
					csv_rows[1:],
					[
						["CC164-EXP-0001", "Aktarim Kaydi Bir", "*********17", "Ankara"],
						["CC164-EXP-0002", "Aktarim Kaydi Iki", "*********54", "Izmir"],
					],
				)
				self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
				self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)
				self.assertNotIn("880000003", csv_text)
				self.assertNotIn("880000006", csv_text)

	def test_cc_164_b_explicit_fields_export_still_masks_identity_and_blocks_filter_or_sort(self):
		sandbox = self._make_export_sandbox(export_tail_digits=0)

		csv_text, csv_rows = sandbox.call_export_list(
			self.RESTRICTED_EXPORTER,
			fields=json.dumps(["full_name", "national_identifier"]),
		)
		self.assertEqual(
			csv_rows,
			[
				["Full Name", "National Identifier"],
				["Aktarim Kaydi Bir", "***********"],
				["Aktarim Kaydi Iki", "***********"],
			],
		)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)

		for forbidden_export in (
			{"filters": json.dumps([["national_identifier", "like", "880%"]])},
			{"sort": "national_identifier"},
		):
			with self.subTest(forbidden_export=forbidden_export), self.assertRaises(PermissionDeniedError):
				sandbox.call_export_list(self.RESTRICTED_EXPORTER, **forbidden_export)

	def test_cc_164_b_record_id_built_from_sensitive_field_never_leaks_raw_identity_in_export(self):
		sandbox = self._make_export_sandbox(autoname="field:national_identifier")

		csv_text, csv_rows = sandbox.call_export_list(self.RESTRICTED_EXPORTER)

		self.assertEqual(csv_rows[0], ["Full Name", "National Identifier", "City"])
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_FIRST, csv_text)
		self.assertNotIn(self.EXPORT_SYNTHETIC_ID_SECOND, csv_text)
		with self.assertRaises(PermissionDeniedError):
			sandbox.call_export_list(
				self.RESTRICTED_EXPORTER,
				fields=json.dumps(["name", "full_name"]),
			)


class TestCC164ConstructorServicesAndEdgeCases(unittest.TestCase):
	"""OOP constructor injection, fail-closed policy parsing and short/formatted value tests."""

	def test_constructor_injected_services_drive_masking_decisions(self):
		rule = shell_api.FieldSensitivityRule(
			visible_tail_digits=2,
			unmasked_roles=frozenset({"CC164 Identity Auditor"}),
		)
		policy_double = RecordingSensitivityPolicy({("CC164 Member", "identity_code"): rule})
		role_double = StaticRoleService(
			{
				"restricted@example.test": {"CC164 Restricted Viewer"},
				"auditor@example.test": {"CC164 Identity Auditor"},
			}
		)
		formatter = shell_api.IdentityTailFormatter(mask_char="*")
		masker = shell_api.IdentityViewMasker(
			policy=policy_double,
			role_reader=role_double,
			formatter=formatter,
		)

		masked_for_restricted = masker.mask_field_for_view(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"restricted@example.test",
		)
		unmasked_for_auditor = masker.mask_field_for_view(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"auditor@example.test",
		)
		masked_in_export_for_auditor = masker.mask_field_for_export(
			"CC164 Member",
			"identity_code",
			"ID-7700-0035",
			"auditor@example.test",
		)

		self.assertEqual(masked_for_restricted, "********35")
		self.assertEqual(unmasked_for_auditor, "ID-7700-0035")
		self.assertEqual(masked_in_export_for_auditor, "********35")
		self.assertIn(("CC164 Member", "identity_code"), policy_double.lookups)
		self.assertEqual(role_double.queries, ["restricted@example.test", "auditor@example.test"])

	def test_short_empty_and_malformed_policy_values_fail_closed(self):
		formatter = shell_api.IdentityTailFormatter()
		self.assertIsNone(formatter.mask(None, 2))
		self.assertEqual(formatter.mask("", 2), "")
		self.assertEqual(formatter.mask("   ", 2), "")
		# Short values at or below visible_tail_digits never reveal themselves unmasked.
		self.assertEqual(formatter.mask("42", 2), "**")
		self.assertEqual(formatter.mask("7", 2), "*")
		self.assertEqual(formatter.mask(90000000142, 2), "*********42")

		# Out-of-range policy configuration fails closed to zero visible digits instead of leaking raw text.
		policy = shell_api.StaticFieldSensitivityPolicy(
			{
				"CC164 Sample": {
					"bad_tail": {"visible_tail_digits": 11},
					"shorthand_list_like": True,
					"explicit_plain": False,
				}
			}
		)
		masker = shell_api.IdentityViewMasker(
			policy=policy,
			role_reader=StaticRoleService({"restricted@example.test": {"Viewer"}}),
		)
		self.assertEqual(
			masker.mask_field_for_view("CC164 Sample", "bad_tail", "90000000142", "restricted@example.test"),
			"***********",
		)
		self.assertEqual(
			masker.mask_field_for_view(
				"CC164 Sample", "shorthand_list_like", "90000000142", "restricted@example.test"
			),
			"*********42",
		)
		self.assertEqual(
			masker.mask_field_for_view(
				"CC164 Sample", "explicit_plain", "ORD-2026-01", "restricted@example.test"
			),
			"ORD-2026-01",
		)

	def test_site_module_hook_applies_only_when_module_is_enabled_on_site(self):
		hook_policy = {"CC164 Plugin Record": {"identity_code": {"visible_tail_digits": 2}}}
		enabled_site_frappe = SimpleNamespace(
			conf={"sdk_enabled_apps": ["cc164_plugin"]},
			get_installed_apps=lambda: ["frappe", "platform_core", "cc164_plugin"],
			get_hooks=lambda hook_name, app_name=None: (
				hook_policy if hook_name == "shell_field_sensitivity" and app_name == "cc164_plugin" else []
			),
			get_roles=lambda account: ["CC164 Restricted Viewer"],
		)
		disabled_site_frappe = SimpleNamespace(
			conf={"sdk_enabled_apps": []},
			get_installed_apps=lambda: ["frappe", "platform_core", "cc164_plugin"],
			get_hooks=enabled_site_frappe.get_hooks,
			get_roles=lambda account: ["CC164 Restricted Viewer"],
		)

		with patch.object(session_locale, "frappe", enabled_site_frappe):
			masker = shell_api.IdentityViewMasker()
			self.assertEqual(
				masker.mask_field_for_view(
					"CC164 Plugin Record", "identity_code", "90000000142", "viewer@example.test"
				),
				"*********42",
			)

		with patch.object(session_locale, "frappe", disabled_site_frappe):
			masker = shell_api.IdentityViewMasker()
			self.assertEqual(
				masker.mask_field_for_view(
					"CC164 Plugin Record", "identity_code", "90000000142", "viewer@example.test"
				),
				"90000000142",
			)

	def test_constructors_reject_invalid_collaborators(self):
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(policy="not-a-policy")
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(role_reader="not-a-role-reader")
		with self.assertRaises(TypeError):
			shell_api.IdentityViewMasker(formatter="not-a-formatter")
		with self.assertRaises(ValueError):
			shell_api.FieldSensitivityRule(visible_tail_digits=9)
		with self.assertRaises(ValueError):
			shell_api.FieldSensitivityRule(visible_tail_digits=-1)


if __name__ == "__main__":
	unittest.main()
