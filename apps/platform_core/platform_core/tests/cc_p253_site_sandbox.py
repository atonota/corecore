# SPDX-License-Identifier: MIT
"""CC-P253 test support: an isolated company site, framework stand-ins and a local Press stand-in.

`test_cc_p253.py` holds the acceptance tests. This module holds only the sandbox they run in.
Its name does not start with `test_`, so test discovery does not collect it.
No network request leaves the process and only invented sample records are used.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

PACKAGE = Path(__file__).resolve().parents[1]

SAMPLE_APP = "cc_p253_catalog"
SAMPLE_MODULE = "CC P253 Catalog"
SAMPLE_WORKSPACE = "CC P253 Catalog"
SAMPLE_DOCTYPE = "CC P253 Catalog Entry"
WORKSPACE_CAPABILITY = "catalog_workspace"
WRITE_CAPABILITY = "catalog_write"
PRESS_BASE_URL = "https://press.cc-p253.example.test"
PRESS_SUBSCRIPTION_PATH = "/api/method/press.api.developer.marketplace.get_subscription_info"
FIXED_INSTANT = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__") and getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class PermissionDeniedError(Exception):
	http_status_code = 403


class ValidationFailedError(Exception):
	http_status_code = 417


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)


def _build_stand_in(name: str, **attributes) -> types.ModuleType:
	stand_in = types.ModuleType(name)
	stand_in.__dict__.update(attributes)
	return stand_in


def _framework_stand_ins() -> dict[str, types.ModuleType]:
	"""Minimal Frappe stand-ins when running outside a Frappe bench."""

	def passthrough_decorator(*_args, **_kwargs):
		return lambda function: function

	class _DummyLock:
		def __init__(self, *_args, **_kwargs) -> None:
			pass

		def __enter__(self):
			return self

		def __exit__(self, *_exc) -> bool:
			return False

	frappe_utils_module = _build_stand_in(
		"frappe.utils",
		add_to_date=lambda instant, **_kw: instant,
		cint=lambda raw: int(bool(raw)) if isinstance(raw, bool) else int(raw or 0),
		flt=lambda raw: float(raw or 0.0),
		get_datetime=lambda raw: raw,
		get_system_timezone=lambda: "Europe/Istanbul",
		now_datetime=lambda: FIXED_INSTANT,
		sbool=lambda raw: str(raw).strip().lower() in {"1", "true", "yes"},
	)
	frappe_sync_module = _build_stand_in("frappe.utils.synchronization", filelock=_DummyLock)
	frappe_module = _build_stand_in(
		"frappe",
		whitelist=passthrough_decorator,
		PermissionError=PermissionDeniedError,
		ValidationError=ValidationFailedError,
		DoesNotExistError=LookupError,
		_dict=_AttrDict,
		_=lambda message, **_kwargs: message,
		as_json=json.dumps,
		parse_json=json.loads,
		local=SimpleNamespace(
			site="cc-p253-standin.example.test",
			conf=_AttrDict(),
			flags=_AttrDict(),
			session=_AttrDict(user="Guest", sid="Guest"),
			response_headers={},
		),
		conf=_AttrDict(),
		flags=_AttrDict(),
		session=_AttrDict(user="Guest", sid="Guest"),
		whitelisted=[],
		guest_methods=[],
		allowed_http_methods_for_whitelisted_func={},
		standard_USERS=("Guest", "Administrator"),
	)
	frappe_module.__path__ = []
	frappe_module.utils = frappe_utils_module
	frappe_model_doc = _build_stand_in("frappe.model.document", Document=object)
	frappe_model = _build_stand_in("frappe.model", document=frappe_model_doc)
	frappe_model.__path__ = []
	redis_exc = _build_stand_in(
		"redis.exceptions",
		ConnectionError=ConnectionError,
		TimeoutError=TimeoutError,
	)
	redis_pkg = _build_stand_in("redis", exceptions=redis_exc)
	return {
		"frappe": frappe_module,
		"frappe.utils": frappe_utils_module,
		"frappe.model": frappe_model,
		"frappe.model.document": frappe_model_doc,
		"frappe.utils.synchronization": frappe_sync_module,
		"frappe.custom.doctype.custom_field.custom_field": _build_stand_in(
			"frappe.custom.doctype.custom_field.custom_field",
			create_custom_field=lambda *_a, **_k: None,
		),
		"frappe.handler": _build_stand_in(
			"frappe.handler",
			is_valid_http_method=lambda *_a, **_k: True,
		),
		"frappe.installer": _build_stand_in(
			"frappe.installer",
			update_site_config=lambda *_a, **_k: None,
		),
		"frappe.rate_limiter": _build_stand_in(
			"frappe.rate_limiter",
			rate_limit=passthrough_decorator,
		),
		"frappe.permissions": _build_stand_in(
			"frappe.permissions",
			is_system_user=lambda: True,
		),
		"platform_core.shell.native_metadata": _build_stand_in(
			"platform_core.shell.native_metadata",
			website_method_allowed=lambda *_a, **_k: True,
		),
		"platform_core.shell.http": _build_stand_in(
			"platform_core.shell.http",
			require_session=lambda: "Guest",
		),
		"platform_core.ai.registry": _build_stand_in(
			"platform_core.ai.registry",
			app_tool_references=dict,
		),
		"platform_core.shell.core_compatibility": _build_stand_in(
			"platform_core.shell.core_compatibility",
			CoreCompatibility=object,
			core_compatibility=lambda: None,
		),
		"platform_core.shell.approved_extensions": _build_stand_in(
			"platform_core.shell.approved_extensions",
			ApprovedExtensions=object,
			approved_extensions=lambda: None,
		),
		"werkzeug": _build_stand_in("werkzeug"),
		"werkzeug.wrappers": _build_stand_in("werkzeug.wrappers", Response=object),
		"redis": redis_pkg,
		"redis.exceptions": redis_exc,
		"requests": _build_stand_in("requests", post=None, RequestException=OSError),
	}


def _load_product_modules():
	target_names = (
		"platform_core.subscription",
		"platform_core.sdk",
		"platform_core.shell.app_modules",
		"platform_core.api.app_modules",
	)
	if REAL_FRAPPE:
		return tuple(importlib.import_module(name) for name in target_names)
	stand_ins = _framework_stand_ins()
	if importlib.util.find_spec("redis") is not None:
		stand_ins.pop("redis", None)
		stand_ins.pop("redis.exceptions", None)
	if importlib.util.find_spec("werkzeug") is not None:
		stand_ins.pop("werkzeug", None)
		stand_ins.pop("werkzeug.wrappers", None)
	with patch.dict(sys.modules, stand_ins):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		api_pkg = _build_stand_in("platform_core.api")
		api_pkg.__path__ = [str(PACKAGE / "api")]
		sys.modules.setdefault("platform_core.api", api_pkg)
		return tuple(importlib.import_module(name) for name in target_names)


subscription, sdk_module, shell_app_modules, api_app_modules = _load_product_modules()


def _row_matches(row: Mapping, filters: dict | None) -> bool:
	for field_name, expected in (filters or {}).items():
		stored = row.get(field_name)
		if isinstance(expected, (list, tuple)) and len(expected) == 2 and expected[0] == "in":
			if stored not in expected[1]:
				return False
		elif stored != expected:
			return False
	return True


class PressSubscriptionStandIn:
	"""Local stand-in for Press's `get_subscription_info` endpoint. Never uses the network."""

	def __init__(self, *, site: str, app: str, secret_key: str, plan: str | None, enabled: int) -> None:
		self.site = site
		self.app = app
		self.secret_key = secret_key
		self.plan = plan
		self.enabled = enabled
		self.status_code = 200
		self.access_ends_at: float | None = None
		self.payment_due_at: float | None = None
		self.requests_log: list[dict[str, object]] = []

	def post(self, url: str, json: dict, timeout: int, allow_redirects: bool, headers: dict | None = None):
		self.requests_log.append(
			{
				"url": url,
				"json": dict(json),
				"timeout": timeout,
				"allow_redirects": allow_redirects,
			}
		)
		if url != PRESS_BASE_URL + PRESS_SUBSCRIPTION_PATH or json != {"secret_key": self.secret_key}:
			return SimpleNamespace(status_code=401, json=dict)
		if self.status_code != 200:
			return SimpleNamespace(status_code=self.status_code, json=dict)
		payload: dict[str, object] = {
			"site": self.site,
			"document_name": self.app,
			"plan": self.plan,
			"enabled": self.enabled,
		}
		if self.access_ends_at is not None:
			payload["access_ends_at"] = self.access_ends_at
		if self.payment_due_at is not None:
			payload["payment_due_at"] = self.payment_due_at
		return SimpleNamespace(status_code=200, json=lambda: {"message": payload})


class CcP253SiteSandbox:
	"""Isolated cc-p253 company site with its own config, cache, workspace tables and module double."""

	def __init__(
		self,
		site: str,
		*,
		initial_plan: str | None = "growth",
		initial_enabled: int = 1,
		workspace_initially_hidden: int = 0,
		workspace_standard: int = 1,
	) -> None:
		self.site = site
		self.clock_seconds = 1_700_000_000.0
		self.secret_key = uuid4().hex
		self.cache_store: dict[str, tuple[object, float | None]] = {}
		self.entries: list[dict[str, str]] = [{"name": "CAT-0001", "title": "Sample Screw M6"}]
		self.invocation_log: list[str] = []
		self.user = f"member@{site}"
		self.user_roles: list[str] = ["Website User", f"{SAMPLE_APP}.catalog_member"]
		self.record_readable = True

		self.press = PressSubscriptionStandIn(
			site=site,
			app=SAMPLE_APP,
			secret_key=self.secret_key,
			plan=initial_plan,
			enabled=initial_enabled,
		)
		self.config = _AttrDict(
			{
				"press_subscription_url": PRESS_BASE_URL,
				f"sk_{SAMPLE_APP}": self.secret_key,
				"sdk_enabled_apps": [SAMPLE_APP],
				"platform_subscriptions": {
					SAMPLE_APP: {
						"enabled": True,
						"permission_doctype": SAMPLE_DOCTYPE,
						"doctypes": {SAMPLE_DOCTYPE: WRITE_CAPABILITY},
						"plans": {
							"growth": {"features": [WORKSPACE_CAPABILITY, WRITE_CAPABILITY]},
							"viewer": {"features": [WORKSPACE_CAPABILITY], "read_only": True},
							"empty": {"features": []},
						},
					}
				},
			}
		)
		self.tables: dict[str, list[_AttrDict]] = {
			"Module Def": [
				_AttrDict(name=SAMPLE_MODULE, app_name=SAMPLE_APP),
				_AttrDict(name="Core", app_name="frappe"),
			],
			"Workspace": [
				_AttrDict(
					name=SAMPLE_WORKSPACE,
					title=SAMPLE_WORKSPACE,
					module=SAMPLE_MODULE,
					public=1,
					standard=workspace_standard,
					is_hidden=workspace_initially_hidden,
					sequence_id=10.0,
				),
				_AttrDict(
					name="Core Home",
					title="Core Home",
					module="Core",
					public=1,
					standard=1,
					is_hidden=0,
					sequence_id=1.0,
				),
			],
			"Custom Workspace": [],
		}
		self._build_sample_module()

	def _build_sample_module(self) -> None:
		sandbox = self

		def list_entries():
			if not sandbox.record_readable:
				raise PermissionDeniedError("You cannot read catalog entries.")
			sandbox.invocation_log.append("call:list_entries")
			return list(sandbox.entries)

		def add_entry(title: str):
			if not sandbox.record_readable:
				raise PermissionDeniedError("You cannot write catalog entries.")
			sandbox.invocation_log.append("call:add_entry")
			created = {"name": f"CAT-{len(sandbox.entries) + 1:04d}", "title": title}
			sandbox.entries.append(created)
			return created

		list_entries.__module__ = f"{SAMPLE_APP}.api"
		add_entry.__module__ = f"{SAMPLE_APP}.api"

		class SampleCatalogModule(sdk_module.Module):
			actions = ("list_entries",)

			def permitted(self, action: str) -> bool:
				return bool(
					action == "list_entries"
					and sandbox.user not in ("", "Guest")
					and sandbox.record_readable
				)

			def list_entries(self):
				sandbox.invocation_log.append("sdk:list_entries")
				return list(sandbox.entries)

		SampleCatalogModule.__module__ = f"{SAMPLE_APP}.catalog"

		self._actions = {
			f"{SAMPLE_APP}.api.list_entries": list_entries,
			f"{SAMPLE_APP}.api.add_entry": add_entry,
			f"{SAMPLE_APP}.catalog.SampleCatalogModule": SampleCatalogModule,
		}
		self._whitelisted = [list_entries, add_entry]
		self._allowed_methods = {list_entries: ["POST"], add_entry: ["POST"]}

	def _hooks(self, hook_name: str, app_name: str | None = None):
		if hook_name == "override_whitelisted_methods":
			return {}
		if app_name != SAMPLE_APP:
			return [] if hook_name in {"app_module_screens", "app_module_help_topics", "sdk_modules"} else {}
		if hook_name == "app_module_screens":
			return [{"id": "catalog", "title": "Catalog Workspace"}]
		if hook_name == "app_module_help_topics":
			return [{"id": "catalog-guide", "title": "Catalog Guide"}]
		if hook_name == "app_module_actions":
			return {
				"list_entries": [f"{SAMPLE_APP}.api.list_entries"],
				"add_entry": [f"{SAMPLE_APP}.api.add_entry"],
			}
		if hook_name == "app_module_action_permissions":
			return {"list_entries": ["catalog_member"], "add_entry": ["catalog_member"]}
		if hook_name == "sdk_modules":
			return [
				{
					"name": "entries",
					"version": "1.0.0",
					"actions": ["list_entries"],
					"module_class": f"{SAMPLE_APP}.catalog.SampleCatalogModule",
				}
			]
		return {}

	def _cache_get(self, key: str, expires: bool = False, **_kwargs):
		stored, expires_at = self.cache_store.get(key, (None, None))
		if expires_at is not None and not self.clock_seconds < expires_at:
			return None
		return stored

	def _cache_set(self, key: str, payload, expires_in_sec: int | None = None, **_kwargs) -> None:
		deadline = None if expires_in_sec is None else self.clock_seconds + expires_in_sec
		self.cache_store[key] = (payload, deadline)

	def _cache_delete(self, key: str, **_kwargs) -> None:
		self.cache_store.pop(key, None)

	def _get_all(self, doctype: str, filters: dict | None = None, fields=None, pluck: str | None = None, **_kw):
		matched = [row for row in self.tables.get(doctype, []) if _row_matches(row, filters)]
		if pluck:
			return [row.get(pluck) for row in matched]
		if fields and fields != ["*"]:
			return [_AttrDict({col: row.get(col) for col in fields}) for row in matched]
		return [_AttrDict(row) for row in matched]

	def _db_exists(self, doctype: str, name_or_filters) -> bool:
		if isinstance(name_or_filters, str):
			return any(row.get("name") == name_or_filters for row in self.tables.get(doctype, []))
		return any(_row_matches(row, name_or_filters) for row in self.tables.get(doctype, []))

	def _db_get_value(self, doctype: str, filters, fieldname=None, as_dict: bool = False, **_kwargs):
		if isinstance(filters, str):
			matched = next((row for row in self.tables.get(doctype, []) if row.get("name") == filters), None)
		else:
			matched = next((row for row in self.tables.get(doctype, []) if _row_matches(row, filters)), None)
		if matched is None:
			return None
		if isinstance(fieldname, (list, tuple)):
			projected = _AttrDict({col: matched.get(col) for col in fieldname})
			return projected if as_dict else tuple(projected.values())
		if fieldname is None:
			return _AttrDict(matched)
		return matched.get(fieldname)

	def _db_set_value(self, doctype: str, name: str, fieldname, field_value=None, **_kwargs) -> None:
		target = next((row for row in self.tables.get(doctype, []) if row.get("name") == name), None)
		if target is None and doctype == "Custom Workspace":
			target = _AttrDict(name=name, workspace=name, visibility="Inherit", override_sequence=0)
			self.tables["Custom Workspace"].append(target)
		if target is None:
			raise LookupError(f"{doctype} {name} not found")
		if isinstance(fieldname, Mapping):
			target.update(fieldname)
		else:
			target[fieldname] = field_value

	def _get_doc(self, arg1, arg2=None, **_kwargs):
		if isinstance(arg1, Mapping):
			doctype = str(arg1["doctype"])
			doc_name = str(arg1.get("name") or arg1.get("workspace") or uuid4().hex)
			row = _AttrDict({"name": doc_name, **arg1})

			def save(**_save_kwargs):
				existing = next((r for r in self.tables.setdefault(doctype, []) if r.get("name") == doc_name), None)
				if existing is None:
					self.tables[doctype].append(_AttrDict(row))
				else:
					existing.update(row)
				return row

			row.save = save
			row.insert = save
			row.db_insert = save
			return row
		matched = next((r for r in self.tables.get(str(arg1), []) if r.get("name") == arg2), None)
		if matched is None:
			raise LookupError(f"{arg1} {arg2} not found")
		doc_copy = _AttrDict(matched)

		def save_existing(**_save_kwargs):
			matched.update(doc_copy)
			return matched

		doc_copy.save = save_existing
		return doc_copy

	def _require_session(self) -> str:
		if self.user in ("", "Guest"):
			raise PermissionDeniedError("Log in to access this resource.")
		return self.user

	def _update_site_config(self, key: str, updated, validate: bool = True) -> None:
		self.config[key] = updated

	def _enter(self, stack: ExitStack) -> None:
		installed = ["frappe", "platform_core", SAMPLE_APP]
		db_namespace = SimpleNamespace(
			exists=self._db_exists,
			get_value=self._db_get_value,
			set_value=self._db_set_value,
			get_all=self._get_all,
			after_commit=SimpleNamespace(add=lambda callback: None),
		)
		cache_namespace = SimpleNamespace(
			get_value=self._cache_get,
			set_value=self._cache_set,
			delete_value=self._cache_delete,
			delete_key=self._cache_delete,
		)
		local_namespace = SimpleNamespace(
			site=self.site,
			conf=self.config,
			flags=_AttrDict(in_migrate=False, in_install=False, in_patch=False, mute_messages=True),
			session=_AttrDict(user=self.user, sid="sid-cc-p253"),
			request=SimpleNamespace(method="POST", path="/", headers={}),
			form_dict=_AttrDict(),
			response_headers={},
		)

		def raise_error(message, exc_type=ValidationFailedError):
			raise exc_type(message)

		def check_whitelisted(fn) -> None:
			if fn not in self._whitelisted:
				raise PermissionDeniedError("Not whitelisted")

		def only_for(roles):
			allowed = {roles} if isinstance(roles, str) else set(roles)
			if not allowed.intersection(self.user_roles):
				raise PermissionDeniedError("Insufficient role")

		frappe_runtime = SimpleNamespace(
			conf=self.config,
			local=local_namespace,
			session=local_namespace.session,
			flags=local_namespace.flags,
			form_dict=local_namespace.form_dict,
			cache=cache_namespace,
			db=db_namespace,
			utils=SimpleNamespace(
				cint=lambda raw: int(bool(raw)) if isinstance(raw, bool) else int(raw or 0),
				flt=lambda raw: float(raw or 0.0),
				get_system_timezone=lambda: "Europe/Istanbul",
				sbool=lambda raw: str(raw).strip().lower() in {"1", "true", "yes"},
			),
			get_all=self._get_all,
			get_doc=self._get_doc,
			get_installed_apps=lambda **_kw: list(installed),
			get_hooks=self._hooks,
			get_attr=self._actions.__getitem__,
			get_roles=lambda *_u: list(self.user_roles),
			get_site_config=lambda **_kw: _AttrDict(self.config),
			get_newargs=lambda fn, kwargs: {
				k: v for k, v in kwargs.items() if k in fn.__code__.co_varnames[: fn.__code__.co_argcount]
			},
			get_doctype_app=lambda doctype: SAMPLE_APP if doctype == SAMPLE_DOCTYPE else "platform_core",
			override_whitelisted_method=lambda method_name: method_name,
			is_whitelisted=check_whitelisted,
			has_permission=lambda doctype, ptype="read", **_kw: (
				self.record_readable if doctype == SAMPLE_DOCTYPE else True
			),
			only_for=only_for,
			throw=raise_error,
			log_error=Mock(),
			parse_json=json.loads,
			as_json=json.dumps,
			PermissionError=PermissionDeniedError,
			ValidationError=ValidationFailedError,
			DoesNotExistError=LookupError,
			_dict=_AttrDict,
			_=lambda message, **_kw: message,
			whitelist=lambda **_kw: (lambda fn: fn),
			whitelisted=self._whitelisted,
			allowed_http_methods_for_whitelisted_func=self._allowed_methods,
		)

		for target_mod in (subscription, shell_app_modules, api_app_modules):
			stack.enter_context(patch.object(target_mod, "frappe", frappe_runtime))
		stack.enter_context(patch.dict(sys.modules, {"frappe": frappe_runtime}))
		stack.enter_context(
			patch.object(
				subscription,
				"requests",
				SimpleNamespace(post=self.press.post, RequestException=OSError),
			)
		)
		stack.enter_context(patch.object(subscription, "time", lambda: self.clock_seconds))
		stack.enter_context(patch.object(shell_app_modules, "_", lambda message, **_kw: message))
		stack.enter_context(patch.object(api_app_modules, "_", lambda message, **_kw: message))
		stack.enter_context(patch.object(shell_app_modules, "is_valid_http_method", lambda *_a, **_k: True))
		stack.enter_context(patch.object(shell_app_modules, "is_system_user", lambda: False))
		stack.enter_context(patch.object(shell_app_modules, "website_method_allowed", lambda *_a, **_k: True))
		stack.enter_context(patch.object(shell_app_modules, "update_site_config", self._update_site_config))
		stack.enter_context(
			patch.object(shell_app_modules.SystemClock, "now", return_value=FIXED_INSTANT)
		)
		stack.enter_context(patch.object(api_app_modules, "require_session", side_effect=self._require_session))
		stack.enter_context(
			patch.object(
				api_app_modules,
				"app_tool_references",
				return_value={SAMPLE_APP: [{"name": "catalog_search"}]},
			)
		)
		stack.enter_context(patch.object(api_app_modules, "has_idempotency_header", return_value=False))

	def run(self, callback):
		with ExitStack() as stack:
			self._enter(stack)
			return callback()

	def workspace_visible_in_site_table(self, workspace_name: str = SAMPLE_WORKSPACE) -> bool:
		"""Effective visibility of a shared workspace on the site, applying Custom Workspace layer."""
		base = next(row for row in self.tables["Workspace"] if row["name"] == workspace_name)
		if base.get("standard"):
			layer = next(
				(row for row in self.tables["Custom Workspace"] if row.get("workspace") == workspace_name),
				None,
			)
			if layer is not None:
				if layer.get("visibility") == "Hidden":
					return False
				if layer.get("visibility") == "Visible":
					return True
		return not bool(base.get("is_hidden"))

	def force_workspace_layer_visibility(self, visibility: str, workspace_name: str = SAMPLE_WORKSPACE) -> None:
		self._db_set_value("Custom Workspace", workspace_name, "visibility", visibility)

	def send_payment_notice(self, *, plan: str | None, enabled: int) -> dict:
		return self.run(
			lambda: unwrap(subscription.payment_notice)(app=SAMPLE_APP, plan=plan, enabled=enabled)
		)

	def trigger_update_hook(self) -> None:
		self.run(subscription.subscription_update_hook)

	def read_manifest(self) -> dict:
		return self.run(lambda: unwrap(api_app_modules.get_manifest)())

	def call_module(self, action: str, params: dict | None = None):
		return self.run(
			lambda: unwrap(api_app_modules.call)(module=SAMPLE_APP, action=action, params=params)
		)

	def call_sdk_action(self, action: str = "list_entries"):
		return self.run(
			lambda: unwrap(api_app_modules.call_action)(module=f"{SAMPLE_APP}.entries", action=action)
		)

	def guard_direct_route(self, route_path: str) -> None:
		def check_route():
			active_frappe = sys.modules["frappe"]
			active_frappe.local.request = SimpleNamespace(method="POST", path=route_path, headers={})
			shell_app_modules.guard_closed_module_request()

		self.run(check_route)

	def insert_module_record(self) -> None:
		record_doc = SimpleNamespace(doctype=SAMPLE_DOCTYPE)

		def run_insert_hooks():
			shell_app_modules.refuse_closed_module_insert(record_doc)
			subscription.guard_document(record_doc, "before_validate")

		self.run(run_insert_hooks)
