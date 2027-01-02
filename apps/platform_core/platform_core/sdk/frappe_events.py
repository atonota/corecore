# SPDX-License-Identifier: MIT
"""CC-P740 (HYB-DDD04): Frappe webhook/event adapter, ddd04 trial profile and source-table guard.

Source inspection (`frappe/integrations/doctype/integration_request/integration_request.json` at
`1e59ebb8121933131de8bea83d58e8e6c80ac43b`): `Integration Request` stores `request_id` (line 113),
`integration_request_service` (line 29), `status` (line 41) and untyped `data` (`Code`, line 47)
without producer ownership, SemVer compatibility, tenant scope or source-table write protection.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import contextmanager, nullcontext

from platform_core.sdk import SDK_VERSION
from platform_core.sdk.event_contracts import (
	DEFAULT_PERMITTED_ROLE,
	BusinessEventEnvelope,
	EventConsumerContract,
	EventContractRegistry,
	EventPermissionError,
	EventProducerContract,
	SourceTableWriteError,
	TenantMismatchError,
	version_matches_range,
)

TRIAL_ID = "ddd04"
SOURCE_DOCTYPE = "DDD04 Shipment"
PROJECTION_DOCTYPE = "DDD04 Shipment Projection"
PERMITTED_ROLE = DEFAULT_PERMITTED_ROLE
UNPERMITTED_ROLE = "DDD04 Event Viewer"
FRAPPE_RANGE = ">=16.0.0,<17.0.0"
SDK_RANGE = ">=1.0.0,<2.0.0"
ACCEPTED_LICENSES = frozenset({"mit"})
CONTRACTS_HOOK = "business_event_contracts"
MAPPING_SUGGESTION_SCHEMA = {
	"type": "object",
	"additionalProperties": False,
	"required": ["compatible_fields", "ignored_optional"],
	"properties": {
		"compatible_fields": {"type": "array", "items": {"type": "string", "maxLength": 64}},
		"ignored_optional": {"type": "array", "items": {"type": "string", "maxLength": 64}},
	},
}


class IncompatibleTrialProfileError(ValueError):
	"""Installed Frappe, SDK version or licence is outside the supported ddd04 trial range."""


class ProductionTrialRefusedError(RuntimeError):
	"""The isolated ddd04 trial schema cannot be installed on a production site."""


def _frappe(explicit=None):
	if explicit is not None:
		return explicit
	import frappe

	return frappe


def _in_supported_range(version: object, supported_range: str) -> bool:
	try:
		return isinstance(version, str) and version_matches_range(version.strip(), supported_range)
	except ValueError:
		return False


def _declared_license(runtime, app_name: str) -> str | None:
	declared = runtime.get_hooks("app_license", app_name=app_name) or []
	latest = declared[-1] if isinstance(declared, list) and declared else declared
	return latest.strip() if isinstance(latest, str) and latest.strip() else None


def verify_ddd04_trial_profile(frappe_module=None, *, ensure_compatible: bool = False) -> dict:
	"""Verify installed Frappe and SDK versions, supported ranges and MIT licences."""
	runtime = _frappe(frappe_module)
	frappe_version = getattr(runtime, "__version__", None)
	frappe_license, core_license = _declared_license(runtime, "frappe"), _declared_license(runtime, "platform_core")
	licenses_ok = all(isinstance(lic, str) and lic.lower() in ACCEPTED_LICENSES for lic in (frappe_license, core_license))
	compatible = _in_supported_range(frappe_version, FRAPPE_RANGE) and _in_supported_range(SDK_VERSION, SDK_RANGE) and licenses_ok
	report = {
		"trial": TRIAL_ID,
		"frappe_version": frappe_version,
		"frappe_range": FRAPPE_RANGE,
		"sdk_version": SDK_VERSION,
		"sdk_range": SDK_RANGE,
		"license": "MIT" if licenses_ok else (frappe_license or core_license or "none"),
		"compatible": compatible,
	}
	if ensure_compatible and not compatible:
		raise IncompatibleTrialProfileError(f"ddd04 requires Frappe {FRAPPE_RANGE}, SDK {SDK_RANGE} and MIT licence.")
	return report


def _field(fieldname: str, label: str, fieldtype: str, description: str, **extra) -> dict:
	return {"fieldname": fieldname, "label": label, "fieldtype": fieldtype, "description": description, **extra}


def ensure_ddd04_trial_schema(frappe_module=None) -> dict:
	"""Create isolated custom ddd04 roles and DocTypes on a trial or test site only."""
	runtime = _frappe(frappe_module)
	conf = getattr(runtime, "conf", None) or {}
	site_env = str(conf.get("site_environment") or "").strip().lower()
	in_test = bool(getattr(getattr(runtime, "flags", None), "in_test", False)) or bool(conf.get("allow_tests"))
	if site_env in {"live", "prod", "production"} or (not site_env and not in_test):
		raise ProductionTrialRefusedError("ddd04 trial schema cannot be installed on a production site.")
	profile = verify_ddd04_trial_profile(runtime, ensure_compatible=True)
	for role_name in (PERMITTED_ROLE, UNPERMITTED_ROLE):
		if not runtime.db.exists("Role", role_name):
			runtime.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()
	for doctype_name in (SOURCE_DOCTYPE, PROJECTION_DOCTYPE):
		if not runtime.db.exists("DocType", doctype_name):
			runtime.get_doc({
				"doctype": "DocType",
				"name": doctype_name,
				"module": "Custom",
				"custom": 1,
				"autoname": "field:record_key",
				"fields": [
					_field("record_key", "Record Key", "Data", "Tenant-scoped key of the record.", reqd=1, unique=1),
					_field("tenant_id", "Tenant ID", "Data", "Owning tenant site identifier.", reqd=1),
					_field("shipment_id", "Shipment ID", "Data", "Business identifier of the shipment.", reqd=1),
					_field("units", "Units", "Int", "Dispatched unit count.", reqd=1),
					_field("carrier_note", "Carrier Note", "Data", "Optional carrier note from newer producers."),
				],
				"permissions": [{"role": PERMITTED_ROLE, "read": 1, "write": 1, "create": 1}],
			}).insert()
	return {**profile, "roles": [PERMITTED_ROLE, UNPERMITTED_ROLE], "doctypes": [SOURCE_DOCTYPE, PROJECTION_DOCTYPE]}


def guard_source_write(doc, method=None) -> None:
	"""`doc_events["*"]` hook: refuse a consumer writing directly to a producer's source table."""
	runtime = _frappe()
	active_consumer = getattr(getattr(runtime, "flags", None), "active_event_consumer", None)
	if not isinstance(active_consumer, str) or not active_consumer:
		return
	for declaration in runtime.get_hooks(CONTRACTS_HOOK) or []:
		if isinstance(declaration, Mapping) and declaration.get("source_doctype") == getattr(doc, "doctype", None):
			owner_module = declaration.get("producer")
			if isinstance(owner_module, str) and owner_module != active_consumer:
				raise SourceTableWriteError(f"Consumer {active_consumer!r} cannot modify source table {doc.doctype!r}.")


@contextmanager
def _consumer_scope(runtime, consumer_module: str):
	flags = getattr(runtime, "flags", None)
	previous = getattr(flags, "active_event_consumer", None)
	if flags is not None:
		flags.active_event_consumer = consumer_module
	try:
		yield
	finally:
		if flags is not None:
			flags.active_event_consumer = previous


def _authorized_site(runtime, tenant_id: str, doctype_name: str, action: str) -> str:
	bound_site = getattr(getattr(runtime, "local", None), "site", None)
	if not bound_site or tenant_id != bound_site:
		raise TenantMismatchError("Tenant does not match the active Frappe site scope.")
	if not runtime.has_permission(doctype_name, action):
		raise EventPermissionError(f"Missing {action} permission on {doctype_name}.")
	return str(bound_site)


class FrappeEventTransport:
	"""Frappe adapter publishing validated business events through `platform_core.sdk.webhooks`."""

	def __init__(self, *, company: str, activate: Callable | None = None) -> None:
		self._company, self._activate = company, activate or nullcontext

	def publish_envelope(self, contract: EventProducerContract, *, actor_module: str, tenant_id: str, fields: Mapping[str, object], event_id: str | None = None) -> BusinessEventEnvelope:
		from platform_core.sdk import webhooks

		with self._activate():
			_authorized_site(_frappe(), tenant_id, contract.source_doctype, "write")
			envelope = contract.build_envelope(tenant=tenant_id, actor_module=actor_module, fields=fields, event_id=event_id)
			webhooks.publish_event(contract.event, self._company, webhooks.EventPayload.from_envelope(envelope))
			return envelope


class FrappeProjectionStore:
	"""Frappe Document adapter persisting consumer read models under the source-table write guard."""

	def __init__(self, *, registry: EventContractRegistry, activate: Callable | None = None) -> None:
		self._registry, self._activate = registry, activate or nullcontext

	def write_projection(self, actor_module: str, tenant_id: str, target_table: str, record_id: str, fields: Mapping[str, object]) -> dict[str, object]:
		with self._activate():
			runtime = _frappe()
			bound_site = _authorized_site(runtime, tenant_id, target_table, "write")
			self._registry.guard_table_write(actor_module, target_table)
			record_key = f"{bound_site}:{record_id}"
			with _consumer_scope(runtime, actor_module):
				if runtime.db.exists(target_table, record_key):
					doc = runtime.get_doc(target_table, record_key)
					doc.check_permission("write")
					for field_name, field_val in fields.items():
						doc.set(field_name, field_val)
					doc.save()
				else:
					doc = runtime.get_doc({"doctype": target_table, "record_key": record_key, "tenant_id": bound_site, **dict(fields)})
					doc.insert()
			return {key: doc.get(key) for key in fields}

	def read_projection(self, tenant_id: str, target_table: str, record_id: str) -> dict[str, object] | None:
		with self._activate():
			runtime = _frappe()
			bound_site = _authorized_site(runtime, tenant_id, target_table, "read")
			record_key = f"{bound_site}:{record_id}"
			if not runtime.db.exists(target_table, record_key):
				return None
			doc = runtime.get_doc(target_table, record_key)
			doc.check_permission("read")
			return {"tenant_id": doc.get("tenant_id"), "shipment_id": doc.get("shipment_id"), "units": doc.get("units"), "carrier_note": doc.get("carrier_note")}


def suggest_consumer_mapping(consumer: EventConsumerContract, sample_envelope: Mapping[str, object], route: str = "sdk_events") -> dict[str, object]:
	"""Propose compatible field mapping through the model gateway without writing any record."""
	from platform_core.model_gateway import api

	runtime = _frappe()
	if consumer.projection_table and not runtime.has_permission(consumer.projection_table, "read"):
		raise EventPermissionError("Missing read permission for consumer mapping suggestion.")
	known = sorted(set(consumer.required_fields) | set(consumer.optional_fields))
	incoming = sorted((sample_envelope.get("data") or {}).keys()) if isinstance(sample_envelope.get("data"), Mapping) else []
	messages = [
		{"role": "system", "content": "Classify incoming business event fields for the consumer contract."},
		{"role": "user", "content": json.dumps({"consumer_fields": known, "incoming_fields": incoming})},
	]
	reply = json.loads(api.complete(route, messages, schema=MAPPING_SUGGESTION_SCHEMA, limit=256)["text"])
	return {
		"compatible_fields": [field_name for field_name in reply.get("compatible_fields", []) if field_name in known],
		"ignored_optional": [field_name for field_name in reply.get("ignored_optional", []) if field_name not in known],
		"site": getattr(getattr(runtime, "local", None), "site", None),
		"needs_human_approval": True,
	}
