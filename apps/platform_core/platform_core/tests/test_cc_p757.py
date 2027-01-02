# SPDX-License-Identifier: MIT
"""CC-P757 (Utopia HYB-GEN04): safely derive model change events and AI action schemas."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import sys
import unittest
from contextlib import ExitStack, suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
if str(PACKAGE_ROOT) not in sys.path:
	sys.path.insert(0, str(PACKAGE_ROOT))

from platform_core import hooks
from platform_core.sdk import Module, Registry, model_event_tools
from platform_core.sdk.model_event_tools import (
	ModelContractSource,
	ModelFieldSpec,
	ModelSchemaPermissionError,
	TenantScopeError,
	UnregisteredEventError,
	build_change_event,
	derive_event_and_tool_schemas,
	suggest_action_proposal,
)
from platform_core.sdk.model_event_tools_frappe import (
	PERMITTED_ROLE,
	TRIAL_APP,
	TRIAL_DOCTYPE,
	TRIAL_MODULE_KEY,
	UNPERMITTED_ROLE,
	IncompatibleTrialProfileError,
	ProductionTrialRefusedError,
	derive_site_schemas,
	ensure_gen04_trial_profile,
	on_committed_record_change,
	suggest_site_action,
	verify_gen04_trial_profile,
)
from platform_core.tests.test_cc_p710 import _AttrDict, _BenchlessFinder, _CallbackQueue, _StubModule

TENANT_A, TENANT_B = "gen04-a.localhost", "gen04-b.localhost"
STUB_ROOTS = {"frappe", "werkzeug", "requests", "pydantic", "babel", "phonenumbers", "redis"}


def _raise_error(exc: Exception):
	raise exc


def _f(fieldname: str, fieldtype: str = "Data", **extra) -> dict:
	return {"fieldname": fieldname, "fieldtype": fieldtype, "label": fieldname.title(), **extra}


BASE_FIELDS = (
	_f("title", reqd=1),
	_f("amount", "Int"),
	_f("api_secret", "Password"),
	_f("contact_email", options="Email"),
	_f("iban", mask=1),
)


class _Gen04Finder(_BenchlessFinder):
	def find_spec(self, fullname: str, _path, _target=None):
		if fullname.split(".")[0] in STUB_ROOTS:
			return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
		return None


class _Gen04OrdersModule(Module):
	actions = ("schedule_dispatch",)

	def permitted(self, action: str) -> bool:
		import frappe

		return action == "schedule_dispatch" and PERMITTED_ROLE in frappe.get_roles()

	def schedule_dispatch(self, record: str) -> dict[str, str]:
		return {"scheduled": record}

	def recalculate_raw_ledger(self, record: str) -> str:
		return f"unsafe:{record}"

	def _private_sync(self) -> str:
		return "internal"


class _FakePort:
	def __init__(self) -> None:
		self.fields = [
			ModelFieldSpec("title", "Data", reqd=True, writable=True),
			ModelFieldSpec("amount", "Int", reqd=False, writable=True),
			ModelFieldSpec("status_code", "Data", reqd=False, writable=False),
			ModelFieldSpec("api_secret", "Password", reqd=False, writable=False, sensitive=True),
		]
		self.event_key: str | None = "gen04.order_changed"
		self.permitted = ("schedule_dispatch",)
		self.changed = ("title", "api_secret")

	def read_model(self, tenant_id: str, doctype: str, _module_key: str) -> ModelContractSource:
		if tenant_id != TENANT_A:
			raise TenantScopeError("Cross-tenant access denied.")
		sig = "|".join(f"{f.fieldname}:{f.fieldtype}:{int(f.reqd)}:{int(f.writable)}" for f in self.fields)
		return ModelContractSource(
			TENANT_A,
			doctype,
			f"v-{hash(sig) & 0xFFFF:04x}",
			self.event_key,
			tuple(self.fields),
			("schedule_dispatch",),
			self.permitted,
		)

	def changed_fields(self, _tenant_id: str, _doctype: str, _record_name: str) -> tuple[str, ...]:
		return self.changed


class _FieldRow(dict):
	def __getattr__(self, key: str):
		try:
			return self[key]
		except KeyError:
			raise AttributeError(key) from None


class _FakeMeta:
	istable = issingle = is_submittable = False
	custom = True
	module = "Gen04"
	description = "Trial order model."
	title_field = "title"

	def __init__(self, fields: tuple[dict, ...] | list[dict]) -> None:
		self.name = TRIAL_DOCTYPE
		defaults = {
			"permlevel": 0,
			"reqd": 0,
			"read_only": 0,
			"hidden": 0,
			"options": None,
			"description": "Field.",
		}
		self.fields = [_FieldRow({**defaults, **row}) for row in fields]

	def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
		return [0]

	def get_permitted_fieldnames(self, parenttype=None, user=None, permission_type="read", **_kw):
		return [f.fieldname for f in self.fields if f.permlevel == 0]

	def get_masked_fields(self, parenttype=None):
		return [f for f in self.fields if f.get("mask")]

	def get_table_fields(self):
		return []

	def get_field(self, fieldname: str):
		return next((f for f in self.fields if f.fieldname == fieldname), None)


class TestGen04DomainContract(unittest.TestCase):
	def test_cc_p757_a_domain_purity_and_co_evolving_event_and_tool_schemas(self) -> None:
		tree = ast.parse(Path(model_event_tools.__file__).read_text(encoding="utf-8"))
		imports = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
			n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
		}
		self.assertFalse(any(name == "frappe" or name.startswith("frappe.") for name in imports))
		port = _FakePort()
		before = derive_event_and_tool_schemas(TENANT_A, TRIAL_DOCTYPE, TRIAL_MODULE_KEY, port=port)
		port.fields[1] = ModelFieldSpec("amount", "Currency", reqd=True, writable=True)
		port.fields.insert(2, ModelFieldSpec("due_date", "Date", reqd=True, writable=True))
		port.changed = ("amount", "due_date", "api_secret")
		after = derive_event_and_tool_schemas(TENANT_A, TRIAL_DOCTYPE, TRIAL_MODULE_KEY, port=port)
		event = build_change_event(TENANT_A, TRIAL_DOCTYPE, "ORD-1", TRIAL_MODULE_KEY, port=port)
		self.assertNotEqual(before["event_schema"]["schema_version"], after["event_schema"]["schema_version"])
		self.assertEqual(after["event_schema"]["schema_version"], after["tool_schemas"][0]["schema_version"])
		self.assertEqual(
			[f["fieldname"] for f in after["event_schema"]["fields"]],
			["title", "amount", "due_date", "status_code"],
		)
		props = after["tool_schemas"][0]["input_schema"]["properties"]["fields"]
		self.assertEqual(
			(set(props["properties"]), set(props["required"])),
			({"title", "amount", "due_date"}, {"title", "amount", "due_date"}),
		)
		self.assertEqual(
			(event["changed_fields"], event["schema_version"]),
			(["amount", "due_date"], after["event_schema"]["schema_version"]),
		)

	def test_cc_p757_b_domain_blocks_unpermitted_tools_sensitive_fields_and_outages(self) -> None:
		port = _FakePort()
		for bad in (
			{"action": "recalculate_raw_ledger", "fields": []},
			{"action": "schedule_dispatch", "fields": ["api_secret"]},
			{"action": "schedule_dispatch", "fields": ["title"], "confirm": True},
		):
			with self.assertRaises(ValueError):
				advisor = SimpleNamespace(propose_action=lambda *_a, reply=bad: reply)
				suggest_action_proposal(
					TENANT_A, TRIAL_DOCTYPE, TRIAL_MODULE_KEY, "Ship order", port=port, advisor=advisor
				)
		down = SimpleNamespace(propose_action=lambda *_a: _raise_error(TimeoutError("down")))
		pending = suggest_action_proposal(
			TENANT_A, TRIAL_DOCTYPE, TRIAL_MODULE_KEY, "Ship order", port=port, advisor=down
		)
		self.assertEqual((pending["status"], pending["needs_human_approval"]), ("ai_pending", True))
		port.event_key = None
		with self.assertRaises(UnregisteredEventError):
			build_change_event(TENANT_A, TRIAL_DOCTYPE, "ORD-1", TRIAL_MODULE_KEY, port=port)


class TestGen04FrappeTrialIntegration(unittest.TestCase):
	_added: tuple[str, ...] = ()

	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		if importlib.util.find_spec("frappe") is not None:
			return
		before, finder = set(sys.modules), _Gen04Finder()
		base_model = type("ToolArguments", (), {"model_config": {"extra": "forbid"}})
		no_val = frozenset(
			{"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table", "Table MultiSelect"}
		)
		sys.meta_path.append(finder)
		try:
			sys.modules["frappe.utils"] = _StubModule(
				"frappe.utils", CallbackManager=_CallbackQueue, cint=int, flt=float, cstr=str
			)
			sys.modules["frappe.model"] = _StubModule("frappe.model", NO_VALUE_FIELDS=no_val)
			sys.modules["frappe.mcp.tools"] = _StubModule(
				"frappe.mcp.tools", ToolArguments=base_model, CompactJsonSchema=object
			)
			sys.modules["frappe.permissions"] = _StubModule(
				"frappe.permissions",
				has_permission=lambda *_a, **_k: True,
				is_system_user=lambda *_a, **_k: True,
			)
			sys.modules["pydantic"] = _StubModule(
				"pydantic", BaseModel=base_model, ConfigDict=dict, Field=lambda *_a, **_k: None
			)
			sys.modules["frappe"] = _StubModule(
				"frappe",
				_=lambda m, **_k: m,
				whitelist=lambda **_k: lambda fn: fn,
				_dict=_AttrDict,
				PermissionError=PermissionError,
				ValidationError=ValueError,
				DoesNotExistError=LookupError,
				local=SimpleNamespace(db=None, flags=_AttrDict(), conf=_AttrDict(), site=TENANT_A, lang="en"),
				session=_AttrDict(user="operator@gen04.test"),
				conf=_AttrDict(),
				utils=sys.modules["frappe.utils"],
				model=sys.modules["frappe.model"],
				permissions=sys.modules["frappe.permissions"],
			)
			import platform_core.ai.tools.definition
			import platform_core.sdk.automation
			import platform_core.shell.api

			cls._added = tuple(set(sys.modules) - before)
		finally:
			sys.meta_path.remove(finder)

	@classmethod
	def tearDownClass(cls) -> None:
		for mod_name in cls._added:
			sys.modules.pop(mod_name, None)
			parent, _dot, attr = mod_name.rpartition(".")
			if parent in sys.modules:
				with suppress(AttributeError):
					delattr(sys.modules[parent], attr)
		super().tearDownClass()

	def _enter_site(
		self,
		site_name: str,
		fields=BASE_FIELDS,
		*,
		role: str = PERMITTED_ROLE,
		conf: dict | None = None,
		gateway_reply=None,
	):
		import frappe

		from platform_core.ai.tools import definition, envelope
		from platform_core.sdk import automation
		from platform_core.shell import metadata

		meta, delivered, prompts = _FakeMeta(fields), [], []
		changed = ("title", "due_date", "api_secret", "contact_email", "iban")
		records = {
			"ORD-1": _AttrDict(
				doctype=TRIAL_DOCTYPE, name="ORD-1", company="Gen04 Co", _changed_fields=changed
			)
		}
		tx = SimpleNamespace(
			before_commit=_CallbackQueue(),
			after_commit=_CallbackQueue(),
			after_rollback=_CallbackQueue(),
			exists=lambda dt, nm, cache=False: (
				nm
				if (dt == "DocType" and nm == TRIAL_DOCTYPE) or (dt == TRIAL_DOCTYPE and nm in records)
				else None
			),
		)
		tx.commit = lambda: (tx.after_rollback.reset(), tx.before_commit.run(), tx.after_commit.run())
		tx.rollback = lambda: (tx.before_commit.reset(), tx.after_commit.reset(), tx.after_rollback.run())
		site_conf = _AttrDict({"site_environment": "trial", "sdk_enabled_apps": [TRIAL_APP], **(conf or {})})

		def listener(ev) -> None:
			delivered.append(on_committed_record_change(ev, module_key=TRIAL_MODULE_KEY))

		listener.__module__ = f"{TRIAL_APP}.listeners"
		mod_path, list_path = (
			f"{TRIAL_APP}.orders.Gen04OrdersModule",
			f"{TRIAL_APP}.listeners.on_order_changed",
		)
		hook_map = {
			"app_license": {"frappe": ["MIT"], "platform_core": ["MIT"], TRIAL_APP: ["MIT"]},
			"sdk_modules": {
				TRIAL_APP: [
					{
						"name": "orders",
						"version": "1.0.0",
						"actions": ["schedule_dispatch"],
						"module_class": mod_path,
					}
				]
			},
			automation.RECORD_EVENTS_HOOK: {TRIAL_APP: {TRIAL_DOCTYPE: ["order_changed"]}},
			"module_event_listeners": {TRIAL_APP: {f"{TRIAL_APP}.order_changed": [list_path]}},
		}
		attrs = {mod_path: _Gen04OrdersModule, list_path: listener}
		permitted = role == PERMITTED_ROLE

		def complete_stub(_route, messages, schema=None, limit=256):
			prompts.append(json.dumps(messages))
			if isinstance(gateway_reply, Exception):
				raise gateway_reply
			return {
				"text": json.dumps(
					gateway_reply or {"action": "schedule_dispatch", "fields": ["title"], "reason": "Ready"}
				)
			}

		def load_doc(_dt, nm):
			check = lambda p="read": None if permitted else _raise_error(PermissionError(p))  # noqa: E731
			return _AttrDict({**records[nm], "check_permission": check})

		stack = ExitStack()
		flags, session = (
			_AttrDict(in_test=True),
			_AttrDict(user=f"{role.lower().replace(' ', '.')}@{site_name}"),
		)
		local_attrs = {
			"site": site_name,
			"lang": "en",
			"db": tx,
			"flags": flags,
			"conf": site_conf,
			"session": session,
			"module_app": {"gen04": TRIAL_APP},
		}
		for attr, replacement in local_attrs.items():
			stack.enter_context(patch.object(frappe.local, attr, replacement, create=True))
		frappe_attrs = {
			"__version__": "16.68.0",
			"db": tx,
			"flags": flags,
			"conf": site_conf,
			"session": session,
			"get_installed_apps": lambda **_kw: ["frappe", "platform_core", TRIAL_APP],
			"get_hooks": lambda h, app_name=None: hook_map.get(h, {}).get(app_name, []) if app_name else [],
			"get_attr": attrs.__getitem__,
			"get_roles": lambda _u=None: [role],
			"get_meta": lambda _dt: meta,
			"get_doctype_app": lambda dt: TRIAL_APP if dt == TRIAL_DOCTYPE else "frappe",
			"get_system_settings": lambda _k: "yyyy-mm-dd",
			"get_doc": load_doc,
			"log_error": lambda **_kw: None,
			"has_permission": lambda _dt, ptype="read", **_kw: (
				permitted and ptype in {"read", "write", "create"}
			),
		}
		for attr, replacement in frappe_attrs.items():
			stack.enter_context(patch.object(frappe, attr, replacement, create=True))
		stack.enter_context(patch.object(metadata, "has_permission", lambda *_a, **_kw: permitted))
		stack.enter_context(patch.object(metadata, "is_system_user", lambda _u=None: False))
		stack.enter_context(patch.object(envelope.timestamps, "now_iso", lambda: "2027-01-02T00:00:00Z"))
		stack.enter_context(
			patch.object(metadata, "IdentityViewMasker")
		).return_value.masked_fields_for_view.return_value = set()
		stack.enter_context(
			patch("platform_core.sdk.model_event_tools_frappe._gateway_complete", complete_stub)
		)
		self.addCleanup(stack.close)
		return SimpleNamespace(
			tx=tx,
			records=records,
			delivered=delivered,
			prompts=prompts,
			definition=definition,
			automation=automation,
		)

	def test_cc_p757_a_trial_profile_and_field_change_reflects_in_events_and_ai_definitions(self) -> None:
		self.assertIn(
			"platform_core.sdk.automation.publish_record_change", hooks.doc_events["*"]["on_change"]
		)
		self._enter_site(TENANT_A)
		profile = ensure_gen04_trial_profile()
		self.assertEqual(
			(profile["trial"], profile["compatible"], profile["license"]), ("gen04", True, "MIT")
		)
		before = derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY)

		evolved = (
			BASE_FIELDS[0],
			_f("amount", "Currency", reqd=1),
			_f("due_date", "Date", reqd=1),
			*BASE_FIELDS[2:],
		)
		site_a = self._enter_site(TENANT_A, evolved)
		ai_def = site_a.definition.get_doctype_schema(TRIAL_DOCTYPE)
		after = derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY)
		site_a.automation.publish_record_change(site_a.records["ORD-1"], "on_change")
		site_a.tx.commit()
		proposal = suggest_site_action(TRIAL_DOCTYPE, TRIAL_MODULE_KEY, "Prioritize confirmed order")

		self.assertNotEqual(before["event_schema"]["schema_version"], after["event_schema"]["schema_version"])
		self.assertIn("due_date", {f["fieldname"] for f in ai_def["fields"]})
		self.assertEqual(
			[f["fieldname"] for f in after["event_schema"]["fields"]], ["title", "amount", "due_date"]
		)
		self.assertEqual(
			set(after["tool_schemas"][0]["input_schema"]["properties"]["fields"]["properties"]),
			{"title", "amount", "due_date"},
		)
		self.assertEqual(
			(site_a.delivered[0]["changed_fields"], site_a.delivered[0]["schema_version"]),
			(["title", "due_date"], after["event_schema"]["schema_version"]),
		)
		self.assertEqual(
			(proposal["status"], proposal["action"], proposal["needs_human_approval"]),
			("proposal", "schedule_dispatch", True),
		)

		site_b = self._enter_site(
			TENANT_B, evolved, conf={"shell_restricted_fields": {TRIAL_DOCTYPE: ["due_date"]}}
		)
		after_b = derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY)
		site_b.automation.publish_record_change(site_b.records["ORD-1"], "on_change")
		site_b.tx.commit()
		self.assertEqual([f["fieldname"] for f in after_b["event_schema"]["fields"]], ["title", "amount"])
		self.assertEqual(site_b.delivered[0]["changed_fields"], ["title"])
		with self.assertRaises(TenantScopeError):
			derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY, tenant_id=TENANT_A)

	def test_cc_p757_b_boundaries_roles_no_sensitive_or_rollback_event_and_outage_resilience(self) -> None:
		site = self._enter_site(TENANT_A, gateway_reply=TimeoutError("gateway timeout"))
		derived = derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY)
		self.assertEqual([t["action"] for t in derived["tool_schemas"]], ["schedule_dispatch"])
		self.assertFalse(derived["tool_schemas"][0]["executable"])
		with self.assertRaises(PermissionError):
			Registry.current().check_permission(TRIAL_MODULE_KEY, "recalculate_raw_ledger")
		for secret in ("api_secret", "contact_email", "iban"):
			self.assertNotIn(secret, json.dumps(derived))

		site.automation.publish_record_change(site.records["ORD-1"], "on_change")
		site.tx.rollback()
		self.assertEqual(site.delivered, [])
		pending = suggest_site_action(TRIAL_DOCTYPE, TRIAL_MODULE_KEY, "Dispatch order")
		self.assertEqual(pending["status"], "ai_pending")
		self.assertNotIn("api_secret", site.prompts[0])
		self.assertEqual(
			Registry.current().check_permission(TRIAL_MODULE_KEY, "schedule_dispatch")("ORD-1"),
			{"scheduled": "ORD-1"},
		)
		site.automation.publish_record_change(site.records["ORD-1"], "on_change")
		site.tx.commit()
		self.assertEqual(len(site.delivered), 1)

		self._enter_site(TENANT_A, role=UNPERMITTED_ROLE)
		with self.assertRaises(ModelSchemaPermissionError):
			derive_site_schemas(TRIAL_DOCTYPE, TRIAL_MODULE_KEY)
		with self.assertRaises(PermissionError):
			Registry.current().check_permission(TRIAL_MODULE_KEY, "schedule_dispatch")
		with self.assertRaises(ProductionTrialRefusedError):
			self._enter_site(TENANT_A, conf={"site_environment": "production"})
			ensure_gen04_trial_profile()
		with self.assertRaises(IncompatibleTrialProfileError):
			verify_gen04_trial_profile(
				SimpleNamespace(__version__="15.0.0", get_hooks=lambda *_a, **_k: ["MIT"]),
				ensure_compatible=True,
			)


if __name__ == "__main__":
	unittest.main()
