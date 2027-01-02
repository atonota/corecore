# SPDX-License-Identifier: MIT
"""MOD-01 (CC-P462): compare how SDK and application registries resolve the same module.

Expected behaviour:

- Active state: when an installed module is open on a company site, `sdk_modules`
  (`Registry.current()` and `call_action`) and `app_module_actions` (`get_manifest` and `call`)
  both resolve the module and return only that company's own records.
- Closed state: when the site closes the module (`set_module_state` / `closed_app_modules`) or its
  managed subscription grants no active capabilities, both `sdk_modules` (`Registry.current()` and
  `call_action`) and `app_module_actions` (`get_manifest` and `call`) treat the module as closed
  and execute no module code, without affecting other companies.
- Unauthorized state: `Guest`, a signed-in user with an unauthorized role, a user without active
  IDPass membership for the site's company, or an app not installed on that company's site are
  refused with `PermissionError` on both paths before any module handler runs.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from inspect import unwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SAMPLE_APP = "mod_01"
SAMPLE_SDK_KEY = "mod_01.items"
SAMPLE_CLASS_PATH = "mod_01.items.ItemsModule"
SAMPLE_ACTION_PATH = "mod_01.api.list_items"
SAMPLE_ACTION = "list_items"
SAMPLE_PERMISSION = "read"
SAMPLE_ROLE = f"{SAMPLE_APP}.{SAMPLE_PERMISSION}"
FIXED_INSTANT = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def _has_real_frappe() -> bool:
	loaded = sys.modules.get("frappe")
	if loaded is not None:
		return hasattr(loaded, "__path__") and getattr(loaded, "__file__", None) is not None
	return importlib.util.find_spec("frappe") is not None


REAL_FRAPPE = _has_real_frappe()


class StandInPermissionError(Exception):
	http_status_code = 403


class StandInValidationError(Exception):
	http_status_code = 417


class _AttrDict(dict):
	def __getattr__(self, key: str):
		return self.get(key)


def _build_stand_in(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


class _NoOpLock:
	def __init__(self, *_args, **_kwargs) -> None:
		pass

	def __enter__(self):
		return self

	def __exit__(self, *_exc) -> bool:
		return False


def _framework_stand_ins() -> dict[str, types.ModuleType]:
	"""Minimal stand-ins so product entry points load outside a bench."""

	def passthrough(*_args, **_kwargs):
		return lambda fn: fn

	def stand_in_throw(message: str = "", exc=StandInValidationError):
		raise exc(message)

	frappe_utils = _build_stand_in(
		"frappe.utils",
		add_to_date=lambda instant, **_kw: instant,
		cint=lambda raw: int(bool(raw)) if isinstance(raw, bool) else int(raw or 0),
		flt=lambda raw: float(raw or 0.0),
		get_datetime=lambda raw: raw,
		get_system_timezone=lambda: "UTC",
		now_datetime=lambda: FIXED_INSTANT,
		sbool=lambda raw: str(raw).strip().lower() in {"1", "true", "yes"},
	)
	frappe_sync = _build_stand_in("frappe.utils.synchronization", filelock=_NoOpLock)
	frappe_mod = _build_stand_in(
		"frappe",
		whitelist=passthrough,
		PermissionError=StandInPermissionError,
		ValidationError=StandInValidationError,
		DoesNotExistError=LookupError,
		_dict=_AttrDict,
		_=lambda message, **_kw: message,
		as_json=json.dumps,
		parse_json=json.loads,
		throw=stand_in_throw,
		local=SimpleNamespace(
			site="standin.mod01.example.test",
			conf=_AttrDict(),
			flags=_AttrDict(mute_messages=True),
			session=_AttrDict(user="Guest", sid="Guest"),
			response_headers={},
		),
		conf=_AttrDict(),
		flags=_AttrDict(mute_messages=True),
		session=_AttrDict(user="Guest", sid="Guest"),
		whitelisted=[],
		guest_methods=[],
		allowed_http_methods_for_whitelisted_func={},
	)
	frappe_mod.__path__ = []
	frappe_mod.utils = frappe_utils
	frappe_doc = _build_stand_in("frappe.model.document", Document=object)
	frappe_model = _build_stand_in("frappe.model", document=frappe_doc)
	frappe_model.__path__ = []
	redis_exc = _build_stand_in("redis.exceptions", ConnectionError=ConnectionError, TimeoutError=TimeoutError)
	redis_pkg = _build_stand_in("redis", exceptions=redis_exc)
	requests_mod = _build_stand_in("requests", RequestException=OSError, post=None)
	platform_api_pkg = _build_stand_in("platform_core.api")
	platform_api_pkg.__path__ = [str(PACKAGE_ROOT / "api")]

	return {
		"frappe": frappe_mod,
		"frappe.utils": frappe_utils,
		"frappe.utils.synchronization": frappe_sync,
		"frappe.model": frappe_model,
		"frappe.model.document": frappe_doc,
		"frappe.custom.doctype.custom_field.custom_field": _build_stand_in(
			"frappe.custom.doctype.custom_field.custom_field",
			create_custom_field=lambda *_a, **_k: None,
		),
		"frappe.handler": _build_stand_in("frappe.handler", is_valid_http_method=lambda *_a, **_k: True),
		"frappe.installer": _build_stand_in("frappe.installer", update_site_config=lambda *_a, **_k: None),
		"frappe.rate_limiter": _build_stand_in("frappe.rate_limiter", rate_limit=passthrough),
		"frappe.permissions": _build_stand_in("frappe.permissions", is_system_user=lambda: True),
		"platform_core.api": platform_api_pkg,
		"platform_core.shell.native_metadata": _build_stand_in(
			"platform_core.shell.native_metadata",
			website_method_allowed=lambda *_a, **_k: False,
		),
		"platform_core.shell.http": _build_stand_in("platform_core.shell.http", require_session=lambda: "Guest"),
		"platform_core.ai.registry": _build_stand_in("platform_core.ai.registry", app_tool_references=dict),
		"platform_core.marketplace": _build_stand_in(
			"platform_core.marketplace",
			FrappeMarketplaceController=object,
			marketplace_controller=lambda **_kw: None,
		),
		"platform_core.market_gate": _build_stand_in(
			"platform_core.market_gate",
			ModuleMarketGate=object,
			module_market_gate=lambda: SimpleNamespace(
				refusal=lambda _app: None,
				require_allowed=lambda _app: None,
			),
		),
		"platform_core.shell.approved_extensions": _build_stand_in(
			"platform_core.shell.approved_extensions",
			ApprovedExtensions=object,
			approved_extensions=lambda: None,
		),
		"platform_core.shell.core_compatibility": _build_stand_in(
			"platform_core.shell.core_compatibility",
			CoreCompatibility=object,
			core_compatibility=lambda: None,
		),
		"platform_core.idempotency.write_guard": _build_stand_in(
			"platform_core.idempotency.write_guard",
			WriteIdempotencyService=object,
			has_idempotency_header=lambda: False,
			merged_request_payload=lambda payload: payload,
			read_idempotency_header=lambda: "",
			site_write_idempotency_service=lambda: None,
		),
		"requests": requests_mod,
		"redis": redis_pkg,
		"redis.exceptions": redis_exc,
	}


def _load_product_modules():
	if REAL_FRAPPE:
		import frappe as active_frappe
		from platform_core import sdk as sdk_mod
		from platform_core import subscription as subscription_mod
		from platform_core.api import app_modules as api_mod
		from platform_core.shell import app_modules as shell_mod

		return active_frappe, sdk_mod, subscription_mod, shell_mod, api_mod

	with patch.dict(sys.modules, _framework_stand_ins()):
		sdk_mod = importlib.import_module("platform_core.sdk")
		subscription_mod = importlib.import_module("platform_core.subscription")
		shell_mod = importlib.import_module("platform_core.shell.app_modules")
		api_mod = importlib.import_module("platform_core.api.app_modules")
		return sys.modules["frappe"], sdk_mod, subscription_mod, shell_mod, api_mod


BASE_FRAPPE, sdk_module, subscription, shell_app_modules, api_app_modules = _load_product_modules()


class Mod01CompanySite:
	"""Isolated company site driving `mod_01` through both `sdk_modules` and `app_module_actions`."""

	def __init__(
		self,
		site: str,
		organization_id: str,
		items: list[dict[str, str]],
		*,
		installed_apps: tuple[str, ...] = ("frappe", "platform_core", SAMPLE_APP),
	) -> None:
		self.site = site
		self.cache: dict[str, int] = {}
		self.organization_id = organization_id
		self.installed_apps = list(installed_apps)
		self.items = [dict(entry) for entry in items]
		self.calls: list[str] = []
		self.memberships: dict[str, set[str]] = {
			f"member@{site}": {organization_id},
			f"admin@{site}": {organization_id},
			f"viewer@{site}": {organization_id},
		}
		self.user = f"member@{site}"
		self.roles: list[str] = ["Desk User", SAMPLE_ROLE]
		self.endpoints_open = True
		self.workspace_visible = True
		self.config = _AttrDict(
			{
				"keycloak_organization_id": organization_id,
				"sdk_enabled_apps": [SAMPLE_APP],
			}
		)
		self._build_handlers()

	def _has_active_membership(self, account: str) -> bool:
		site_org = str(self.config.get("keycloak_organization_id") or "")
		return bool(site_org and site_org in self.memberships.get(account, set()))

	def _build_handlers(self) -> None:
		sandbox = self

		def list_items() -> list[dict[str, str]]:
			active_user = sandbox.runtime_user()
			if not sandbox._has_active_membership(active_user):
				raise BASE_FRAPPE.PermissionError("No active company membership.")
			sandbox.calls.append("app_module_actions:list_items")
			return [dict(entry) for entry in sandbox.items]

		list_items.__module__ = f"{SAMPLE_APP}.api"

		class ItemsModule(sdk_module.Module):
			actions = (SAMPLE_ACTION,)

			def permitted(self, action: str) -> bool:
				active_user = sandbox.runtime_user()
				return (
					action == SAMPLE_ACTION
					and sandbox._has_active_membership(active_user)
					and SAMPLE_ROLE in sandbox.roles
				)

			def list_items(self) -> list[dict[str, str]]:
				sandbox.calls.append("sdk_modules:list_items")
				return [dict(entry) for entry in sandbox.items]

		ItemsModule.__module__ = f"{SAMPLE_APP}.items"

		self._attributes = {
			SAMPLE_ACTION_PATH: list_items,
			SAMPLE_CLASS_PATH: ItemsModule,
		}
		self._whitelisted = [list_items]
		self._allowed_methods = {list_items: ["POST"]}

	def runtime_user(self) -> str:
		return self.user

	def _hooks(self, hook_name: str, app_name: str | None = None):
		if app_name != SAMPLE_APP:
			return [] if hook_name in {"app_module_screens", "app_module_help_topics", "sdk_modules"} else {}
		if hook_name == "sdk_modules":
			return [
				{
					"name": "items",
					"version": "1.0.0",
					"actions": [SAMPLE_ACTION],
					"module_class": SAMPLE_CLASS_PATH,
				}
			]
		if hook_name == "app_module_actions":
			return {SAMPLE_ACTION: [SAMPLE_ACTION_PATH]}
		if hook_name == "app_module_action_permissions":
			return {SAMPLE_ACTION: [SAMPLE_PERMISSION]}
		if hook_name == "app_module_screens":
			return [{"id": "items", "title": "Items"}]
		if hook_name == "app_module_help_topics":
			return []
		return {}

	def _require_session(self) -> str:
		if self.user in ("", "Guest") or not self._has_active_membership(self.user):
			raise BASE_FRAPPE.PermissionError("Session or company membership is missing.")
		return self.user

	def _only_for(self, required_roles) -> None:
		allowed = {required_roles} if isinstance(required_roles, str) else set(required_roles)
		if not allowed.intersection(self.roles):
			raise BASE_FRAPPE.PermissionError("Role is not permitted.")

	def _update_site_config(self, key: str, updated_value, validate: bool = True) -> None:
		self.config[key] = updated_value

	def _run(self, callback):
		local_ns = SimpleNamespace(
			site=self.site,
			conf=self.config,
			flags=_AttrDict(in_migrate=False, in_install=False, in_patch=False, mute_messages=True),
			session=_AttrDict(user=self.user, sid="sid-mod-01"),
			request=SimpleNamespace(method="POST", path="/", headers={}),
			form_dict=_AttrDict(),
			response_headers={},
		)

		def check_whitelisted(fn) -> None:
			if fn not in self._whitelisted:
				raise BASE_FRAPPE.PermissionError("Not whitelisted.")

		def throw_error(message: str = "", exc_type=BASE_FRAPPE.ValidationError):
			raise exc_type(message)

		runtime_frappe = SimpleNamespace(
			cache=SimpleNamespace(
				get_value=self.cache.get,
				set_value=lambda key, count, **_kw: self.cache.update({key: count}),
				delete_value=lambda key: self.cache.pop(key, None),
			),
			conf=self.config,
			local=local_ns,
			session=local_ns.session,
			flags=local_ns.flags,
			form_dict=local_ns.form_dict,
			get_installed_apps=lambda **_kw: list(self.installed_apps),
			get_hooks=self._hooks,
			get_attr=self._attributes.__getitem__,
			get_roles=lambda *_u: list(self.roles),
			get_site_config=lambda **_kw: _AttrDict(self.config),
			get_newargs=lambda fn, kwargs: {
				k: v for k, v in kwargs.items() if k in fn.__code__.co_varnames[: fn.__code__.co_argcount]
			},
			is_whitelisted=check_whitelisted,
			only_for=self._only_for,
			throw=throw_error,
			parse_json=json.loads,
			as_json=json.dumps,
			PermissionError=BASE_FRAPPE.PermissionError,
			ValidationError=BASE_FRAPPE.ValidationError,
			DoesNotExistError=LookupError,
			_dict=_AttrDict,
			_=lambda message, **_kw: message,
			whitelisted=self._whitelisted,
			allowed_http_methods_for_whitelisted_func=self._allowed_methods,
		)
		gate_double = SimpleNamespace(
			refusal=lambda _app: None,
			require_allowed=lambda _app: None,
		)

		with ExitStack() as stack:
			stack.enter_context(patch.dict(sys.modules, {"frappe": runtime_frappe}))
			for target in (shell_app_modules, api_app_modules, subscription):
				stack.enter_context(patch.object(target, "frappe", runtime_frappe))
			stack.enter_context(patch.object(shell_app_modules, "_", lambda msg, **_kw: msg))
			stack.enter_context(patch.object(api_app_modules, "_", lambda msg, **_kw: msg))
			stack.enter_context(patch.object(shell_app_modules, "filelock", _NoOpLock))
			stack.enter_context(patch.object(shell_app_modules, "is_valid_http_method", lambda *_a, **_k: True))
			stack.enter_context(patch.object(shell_app_modules, "is_system_user", lambda: True))
			stack.enter_context(patch.object(shell_app_modules, "update_site_config", self._update_site_config))
			stack.enter_context(patch.object(shell_app_modules, "module_market_gate", return_value=gate_double))
			stack.enter_context(patch.object(api_app_modules, "market_gate", return_value=gate_double))
			stack.enter_context(patch.object(shell_app_modules.SystemClock, "now", return_value=FIXED_INSTANT))
			stack.enter_context(patch.object(api_app_modules, "require_session", side_effect=self._require_session))
			stack.enter_context(patch.object(api_app_modules, "app_tool_references", return_value={}))
			stack.enter_context(patch.object(api_app_modules, "has_idempotency_header", return_value=False))
			stack.enter_context(
				patch.object(
					subscription,
					"module_endpoints_open",
					side_effect=lambda app, action=None: self.endpoints_open if app == SAMPLE_APP else True,
				)
			)
			stack.enter_context(
				patch.object(
					subscription,
					"module_workspace_visible",
					side_effect=lambda app, workspace=None: self.workspace_visible if app == SAMPLE_APP else True,
				)
			)
			stack.enter_context(patch.object(subscription, "consume_module_action", lambda *_a, **_k: None))
			stack.enter_context(
				patch.object(
					api_app_modules,
					"module_endpoints_open",
					side_effect=lambda app, action=None: self.endpoints_open if app == SAMPLE_APP else True,
				)
			)
			return callback()

	def call_sdk(self, action: str = SAMPLE_ACTION, module: str = SAMPLE_SDK_KEY):
		return self._run(lambda: unwrap(api_app_modules.call_action)(module=module, action=action))

	def call_app(self, action: str = SAMPLE_ACTION, module: str = SAMPLE_APP):
		return self._run(lambda: unwrap(api_app_modules.call)(module=module, action=action))

	def manifest(self) -> dict:
		return self._run(lambda: unwrap(api_app_modules.get_manifest)())

	def registry(self) -> sdk_module.Registry:
		return self._run(sdk_module.Registry.current)

	def set_state(self, enabled: bool) -> dict:
		previous_user, previous_roles = self.user, list(self.roles)
		self.user = f"admin@{self.site}"
		self.roles = ["System Manager", SAMPLE_ROLE]
		try:
			return self._run(
				lambda: unwrap(api_app_modules.set_module_state)(module=SAMPLE_APP, enabled=enabled)
			)
		finally:
			self.user = previous_user
			self.roles = previous_roles


class TestMod01ModuleResolutionComparison(unittest.TestCase):
	"""Compare `sdk_modules` and `app_module_actions` on active, closed and unauthorized states."""

	def test_mod_01_a_active_module_resolves_identically_across_two_companies(self) -> None:
		alpha = Mod01CompanySite(
			"alpha.mod01.example.test",
			"org-mod01-alpha",
			[{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}],
		)
		beta = Mod01CompanySite(
			"beta.mod01.example.test",
			"org-mod01-beta",
			[{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}],
		)

		self.assertEqual(alpha.registry().apps(), (SAMPLE_APP,))
		self.assertIn(SAMPLE_APP, [entry["name"] for entry in alpha.manifest()["apps"]])
		self.assertEqual(alpha.call_sdk(), [{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}])
		self.assertEqual(alpha.call_app(), [{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}])
		self.assertEqual(alpha.calls, ["sdk_modules:list_items", "app_module_actions:list_items"])

		self.assertEqual(beta.call_sdk(), [{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}])
		self.assertEqual(beta.call_app(), [{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}])
		self.assertNotIn("org-mod01-alpha", repr(beta.call_sdk()))

	def test_mod_01_b_closed_module_is_refused_by_both_sdk_and_application_registries(self) -> None:
		alpha = Mod01CompanySite(
			"alpha-closed.mod01.example.test",
			"org-mod01-alpha",
			[{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}],
		)
		beta = Mod01CompanySite(
			"beta-open.mod01.example.test",
			"org-mod01-beta",
			[{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}],
		)

		self.assertEqual(alpha.set_state(False), {"module": SAMPLE_APP, "enabled": False})
		self.assertEqual(alpha.config["sdk_enabled_apps"], [SAMPLE_APP])
		self.assertEqual(alpha.config["closed_app_modules"], [SAMPLE_APP])

		# Both registries must agree that `mod_01` is closed on Company Alpha.
		manifest = alpha.manifest()
		self.assertNotIn(SAMPLE_APP, [entry["name"] for entry in manifest["apps"]])
		self.assertEqual(manifest["closed_apps"], [{"name": SAMPLE_APP, "reason": "closed_by_site"}])

		sdk_registry = alpha.registry()
		self.assertEqual(sdk_registry.apps(), ())
		self.assertEqual(sdk_registry.catalog(), ())
		with self.assertRaises(PermissionError):
			sdk_registry.resolve(SAMPLE_SDK_KEY, SAMPLE_ACTION, lambda *_args: True)
		with self.assertRaises(PermissionError):
			alpha._run(lambda: sdk_module.Registry.current().check_permission(SAMPLE_SDK_KEY, SAMPLE_ACTION))

		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_app()
		self.assertEqual(alpha.calls, [])

		# Company Beta remains open and isolated.
		self.assertEqual(beta.registry().apps(), (SAMPLE_APP,))
		self.assertEqual(beta.call_sdk(), [{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}])
		self.assertEqual(beta.call_app(), [{"id": "MOD01-BETA-1", "company": "org-mod01-beta"}])

		# Re-opening on Company Alpha restores both paths without losing records.
		self.assertEqual(alpha.set_state(True), {"module": SAMPLE_APP, "enabled": True})
		self.assertEqual(alpha.registry().apps(), (SAMPLE_APP,))
		self.assertEqual(alpha.call_sdk(), alpha.call_app())

	def test_mod_01_b_ended_subscription_and_core_apps_match_between_registries(self) -> None:
		alpha = Mod01CompanySite(
			"alpha-sub.mod01.example.test",
			"org-mod01-alpha",
			[{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}],
		)
		alpha.config["platform_subscriptions"] = {SAMPLE_APP: {"enabled": True, "plans": {}}}
		alpha.config["sdk_enabled_apps"] = ["frappe", "platform_core", SAMPLE_APP]
		alpha.endpoints_open = False
		alpha.workspace_visible = False

		self.assertNotIn(SAMPLE_APP, [entry["name"] for entry in alpha.manifest()["apps"]])
		self.assertEqual(alpha.registry().apps(), ())
		self.assertEqual(alpha.registry().catalog(), ())
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_app()
		self.assertEqual(alpha.calls, [])

	def test_mod_01_unauthorized_role_guest_and_foreign_company_are_refused_on_both_paths(self) -> None:
		alpha = Mod01CompanySite(
			"alpha-auth.mod01.example.test",
			"org-mod01-alpha",
			[{"id": "MOD01-ALPHA-1", "company": "org-mod01-alpha"}],
		)
		beta_without_module = Mod01CompanySite(
			"beta-bare.mod01.example.test",
			"org-mod01-beta",
			[],
			installed_apps=("frappe", "platform_core"),
		)

		# Signed-in company member with an unauthorized role (including another module's role).
		alpha.user = f"viewer@{alpha.site}"
		alpha.roles = ["Desk User", "other_mod.read"]
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_app()
		with self.assertRaises(PermissionError):
			alpha._run(lambda: sdk_module.Registry.current().check_permission(SAMPLE_SDK_KEY, SAMPLE_ACTION))

		# Unauthenticated Guest caller.
		alpha.user = "Guest"
		alpha.roles = ["Guest"]
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_app()

		# Account belonging only to Company Beta attempting to call Company Alpha's site.
		alpha.user = f"member@{beta_without_module.site}"
		alpha.roles = ["Desk User", SAMPLE_ROLE]
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			alpha.call_app()
		self.assertEqual(alpha.calls, [])

		# Company Beta where `mod_01` is not installed refuses both paths even if listed in sdk_enabled_apps.
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			beta_without_module.call_sdk()
		with self.assertRaises(BASE_FRAPPE.PermissionError):
			beta_without_module.call_app()
		self.assertEqual(beta_without_module.registry().apps(), ())


if __name__ == "__main__":
	unittest.main()
