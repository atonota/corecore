# SPDX-License-Identifier: MIT
"""CC-P757 (Utopia HYB-GEN04): Frappe adapter connecting field policy, SDK registry, events and model gateway."""

from __future__ import annotations

import json

from platform_core.sdk import SDK_VERSION, Module, Registry
from platform_core.sdk import frappe_repository as profile_check
from platform_core.sdk.genui import _model_unreachable
from platform_core.sdk.model_event_tools import (
	ModelContractSource,
	ModelFieldSpec,
	ModelGatewayUnavailableError,
	ModelSchemaPermissionError,
	TenantScopeError,
	build_change_event,
	derive_event_and_tool_schemas,
	suggest_action_proposal,
)

TRIAL_ID = "gen04"
TRIAL_APP = "gen04"
TRIAL_DOCTYPE = "GEN04 Order"
TRIAL_MODULE_KEY = "gen04.orders"
PERMITTED_ROLE = "GEN04 Operator"
UNPERMITTED_ROLE = "GEN04 Viewer"
SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["action", "fields", "reason"],
	"properties": {
		"action": {"type": "string", "maxLength": 140},
		"fields": {"type": "array", "items": {"type": "string", "maxLength": 140}},
		"reason": {"type": "string", "maxLength": 500},
	},
}


class IncompatibleTrialProfileError(ValueError):
	"""Installed version or licence is outside the supported gen04 trial range."""


class ProductionTrialRefusedError(RuntimeError):
	"""The gen04 trial profile is refused on production sites."""


def verify_gen04_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict[str, object]:
	"""Verify installed Frappe and SDK versions, supported ranges and MIT licences."""
	runtime = profile_check._frappe(frappe_module)
	frappe_version = getattr(runtime, "__version__", None)
	licenses = [profile_check._declared_license(runtime, app) for app in ("frappe", "platform_core")]
	licenses_ok = all(
		isinstance(lic, str) and lic.lower() in profile_check.ACCEPTED_LICENSES for lic in licenses
	)
	compatible = (
		profile_check._version_in_range(frappe_version, profile_check.FRAPPE_RANGE)
		and profile_check._version_in_range(SDK_VERSION, profile_check.SDK_RANGE)
		and licenses_ok
	)
	report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_version,
		"frappe_range": profile_check.FRAPPE_RANGE,
		"sdk_version": SDK_VERSION,
		"sdk_range": profile_check.SDK_RANGE,
		"license": "MIT" if licenses_ok else "incompatible",
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError("gen04 requires Frappe v16, SDK v1 and MIT licence.")
	return report


def ensure_gen04_trial_profile(frappe_module=None) -> dict[str, object]:
	"""Refuse production sites and verify version, range and licence compatibility for gen04."""
	runtime = profile_check._frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(
		conf.get("allow_tests")
	)
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("gen04 trial profile cannot run on a production site.")
	return verify_gen04_trial_profile(runtime, ensure_compatible=True)


def _gateway_complete(route: str, messages: list[dict], *, schema: dict, limit: int = 256) -> dict:
	from platform_core.model_gateway import api

	return api.complete(route, messages, schema=schema, limit=limit)


class FrappeModelContractPort:
	"""Adapter reading live DocType metadata, shared field policy, SDK registry and change events."""

	def __init__(self, frappe_module=None) -> None:
		self._runtime = profile_check._frappe(frappe_module)

	def _check_tenant(self, tenant_id: str) -> str:
		active_site = getattr(getattr(self._runtime, "local", None), "site", None)
		if not active_site or tenant_id != active_site:
			raise TenantScopeError("Tenant does not match the active Frappe site.")
		return str(active_site)

	def read_model(self, tenant_id: str, doctype: str, module_key: str) -> ModelContractSource:
		from platform_core.ai import fields as ai_fields
		from platform_core.ai import policy as ai_policy
		from platform_core.ai.errors import ToolDenied
		from platform_core.ai.tools import definition
		from platform_core.sdk import automation
		from platform_core.shell.metadata import user_shown_fieldnames, user_writable_fieldnames
		from platform_core.shell.schema_version import schema_version

		bound_site = self._check_tenant(tenant_id)
		if not self._runtime.has_permission(doctype, "read"):
			raise ModelSchemaPermissionError(f"Missing read permission on {doctype}.")
		try:
			ai_schema = definition.get_doctype_schema(doctype)
		except ToolDenied as denied:
			raise ModelSchemaPermissionError(str(denied)) from denied
		meta, user = self._runtime.get_meta(doctype), self._runtime.session.user
		shown = user_shown_fieldnames(meta, user)
		writable_set = (
			user_writable_fieldnames(meta, user) if self._runtime.has_permission(doctype, "write") else set()
		)
		ai_by_name = {entry["fieldname"]: entry for entry in ai_schema["fields"]}
		specs = []
		for field in meta.fields:
			if field.fieldname not in shown or field.fieldname not in ai_by_name:
				continue
			ai_entry = ai_by_name[field.fieldname]
			sensitive = (
				bool(ai_entry.get("secret"))
				or not bool(ai_entry.get("outbound_allowed"))
				or bool(getattr(field, "mask", False))
				or ai_policy.is_secret_field(field)
				or ai_fields.is_personal(field)
			)
			specs.append(
				ModelFieldSpec(
					fieldname=field.fieldname,
					fieldtype=field.fieldtype,
					reqd=bool(field.reqd),
					writable=not sensitive
					and bool(ai_entry.get("writable"))
					and field.fieldname in writable_set,
					sensitive=sensitive,
				)
			)
		registry = Registry.current()
		owner_app = self._runtime.get_doctype_app(doctype)
		event_name = automation._event_name(owner_app, doctype) if owner_app in registry.apps() else None
		event_key = (
			f"{owner_app}.{event_name}"
			if event_name and automation.EVENT_NAME.fullmatch(event_name)
			else None
		)
		entry = next((ext for ext in registry.catalog() if f"{ext.app}.{ext.name}" == module_key), None)
		cls = self._runtime.get_attr(entry.module_class) if entry and entry.module_class else None
		declared = cls.interface() if isinstance(cls, type) and issubclass(cls, Module) else frozenset()
		public_actions = tuple(act for act in (entry.actions if entry else ()) if act in declared)
		permitted_actions = []
		for act in public_actions:
			try:
				registry.check_permission(module_key, act)
			except PermissionError:
				continue
			permitted_actions.append(act)
		return ModelContractSource(
			bound_site,
			doctype,
			schema_version(meta),
			event_key,
			tuple(specs),
			public_actions,
			tuple(permitted_actions),
		)

	def changed_fields(self, tenant_id: str, doctype: str, record_name: str) -> tuple[str, ...]:
		self._check_tenant(tenant_id)
		denied_type = getattr(self._runtime, "PermissionError", PermissionError)
		try:
			doc = self._runtime.get_doc(doctype, record_name)
			doc.check_permission("read")
		except denied_type as denied:
			raise ModelSchemaPermissionError(f"Missing read permission on {doctype}.") from denied
		tracked = doc.get("_changed_fields")
		if isinstance(tracked, (list, tuple)):
			return tuple(str(name) for name in tracked)
		before_fn = getattr(doc, "get_doc_before_save", None)
		previous = before_fn() if callable(before_fn) else None
		meta = self._runtime.get_meta(doctype)
		if previous is not None:
			return tuple(
				f.fieldname for f in meta.fields if doc.get(f.fieldname) != previous.get(f.fieldname)
			)
		return tuple(f.fieldname for f in meta.fields if doc.get(f.fieldname) is not None)


class ModelGatewayActionAdvisor:
	"""Adapter calling the shared model gateway without direct provider dependencies."""

	def __init__(self, route: str = "sdk_action_suggestion") -> None:
		self._route = route

	def propose_action(
		self, doctype: str, permitted_actions: tuple[str, ...], writable_fields: tuple[str, ...], summary: str
	) -> dict[str, object]:
		messages = [
			{
				"role": "system",
				"content": "Propose one permitted module action and editable field names for human review.",
			},
			{
				"role": "user",
				"content": json.dumps(
					{
						"doctype": doctype,
						"actions": list(permitted_actions),
						"fields": list(writable_fields),
						"summary": summary,
					}
				),
			},
		]
		try:
			answer = _gateway_complete(self._route, messages, schema=SUGGESTION_SCHEMA, limit=256)
		except Exception as exc:
			if _model_unreachable(exc) or getattr(exc, "reason", None) in {
				"ai_disabled",
				"provider_unavailable",
				"endpoint_unavailable",
			}:
				raise ModelGatewayUnavailableError(str(exc)) from exc
			raise
		return json.loads(answer["text"])


def derive_site_schemas(
	doctype: str, module_key: str, *, tenant_id: str | None = None, frappe_module=None
) -> dict[str, object]:
	runtime = profile_check._frappe(frappe_module)
	site = str(runtime.local.site) if tenant_id is None else tenant_id
	return derive_event_and_tool_schemas(site, doctype, module_key, port=FrappeModelContractPort(runtime))


def on_committed_record_change(event, *, module_key: str, frappe_module=None) -> dict[str, object]:
	runtime = profile_check._frappe(frappe_module)
	return build_change_event(
		str(runtime.local.site),
		str(event.payload["doctype"]),
		str(event.payload["name"]),
		module_key,
		port=FrappeModelContractPort(runtime),
	)


def suggest_site_action(
	doctype: str,
	module_key: str,
	summary: str,
	*,
	route: str = "sdk_action_suggestion",
	tenant_id: str | None = None,
	frappe_module=None,
) -> dict[str, object]:
	runtime = profile_check._frappe(frappe_module)
	site = str(runtime.local.site) if tenant_id is None else tenant_id
	return suggest_action_proposal(
		site,
		doctype,
		module_key,
		summary,
		port=FrappeModelContractPort(runtime),
		advisor=ModelGatewayActionAdvisor(route),
	)
