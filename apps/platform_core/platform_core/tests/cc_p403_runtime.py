# SPDX-License-Identifier: MIT
"""CC-P403: module loader and stand-in framework boundaries for bench-free test runs."""

from __future__ import annotations

import importlib
import importlib.util
import re
import sys
import types
import typing
from pathlib import Path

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
