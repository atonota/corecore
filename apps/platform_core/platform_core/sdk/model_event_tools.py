# SPDX-License-Identifier: MIT
"""CC-P757 (Utopia HYB-GEN04): pure domain ports for model-derived events and AI action schemas."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

FORBIDDEN_KEYS = frozenset({"confirm", "confirmed", "approve", "approved", "force", "risk_level"})
_JSON_TYPES = {
	"Int": "integer",
	"Long Int": "integer",
	"Float": "number",
	"Currency": "number",
	"Percent": "number",
	"Check": "boolean",
}


class ModelSchemaPermissionError(PermissionError):
	"""Caller role is not permitted to inspect or propose actions for this model."""

	http_status_code = 403


class TenantScopeError(PermissionError):
	"""Requested tenant does not match the active site scope."""

	http_status_code = 403


class UnregisteredEventError(LookupError):
	"""Model has no registered change event in an open SDK module."""


class ModelGatewayUnavailableError(RuntimeError):
	"""Model gateway could not answer; only AI suggestion work waits."""


@dataclass(frozen=True, slots=True)
class ModelFieldSpec:
	fieldname: str
	fieldtype: str
	reqd: bool = False
	writable: bool = False
	sensitive: bool = False


@dataclass(frozen=True, slots=True)
class ModelContractSource:
	tenant_id: str
	doctype: str
	schema_version: str
	event_key: str | None
	fields: tuple[ModelFieldSpec, ...]
	public_actions: tuple[str, ...]
	permitted_actions: tuple[str, ...]


@runtime_checkable
class ModelContractPort(Protocol):
	def read_model(self, tenant_id: str, doctype: str, module_key: str) -> ModelContractSource: ...
	def changed_fields(self, tenant_id: str, doctype: str, record_name: str) -> tuple[str, ...]: ...


@runtime_checkable
class ActionAdvisorPort(Protocol):
	def propose_action(
		self, doctype: str, permitted_actions: tuple[str, ...], writable_fields: tuple[str, ...], summary: str
	) -> Mapping[str, object]: ...


def _safe_fields(source: ModelContractSource) -> tuple[ModelFieldSpec, ...]:
	return tuple(f for f in source.fields if not f.sensitive and f.fieldname not in FORBIDDEN_KEYS)


def derive_event_and_tool_schemas(
	tenant_id: str, doctype: str, module_key: str, *, port: ModelContractPort
) -> dict[str, object]:
	"""Derive versioned event and proposal-only AI action schemas from one model contract."""
	source = port.read_model(tenant_id, doctype, module_key)
	if source.tenant_id != tenant_id:
		raise TenantScopeError("Tenant scope mismatch.")
	safe = _safe_fields(source)
	writable = [f for f in safe if f.writable]
	event_schema = (
		None
		if not source.event_key
		else {
			"event": source.event_key,
			"doctype": source.doctype,
			"tenant": tenant_id,
			"schema_version": source.schema_version,
			"fields": [
				{"fieldname": f.fieldname, "fieldtype": f.fieldtype, "reqd": bool(f.reqd)} for f in safe
			],
		}
	)
	field_schema = {
		"type": "object",
		"additionalProperties": False,
		"required": [f.fieldname for f in writable if f.reqd],
		"properties": {
			f.fieldname: {"type": _JSON_TYPES.get(f.fieldtype, "string"), "fieldtype": f.fieldtype}
			for f in writable
		},
	}
	permitted_set = set(source.permitted_actions)
	tool_schemas = [
		{
			"name": f"{module_key.replace('.', '_')}_{act}",
			"action": act,
			"doctype": source.doctype,
			"schema_version": source.schema_version,
			"approval_required": True,
			"executable": False,
			"input_schema": {
				"type": "object",
				"additionalProperties": False,
				"required": ["record"],
				"properties": {"record": {"type": "string"}, "fields": field_schema},
			},
		}
		for act in source.public_actions
		if act in permitted_set
	]
	return {
		"doctype": source.doctype,
		"tenant": tenant_id,
		"schema_version": source.schema_version,
		"event_schema": event_schema,
		"tool_schemas": tool_schemas,
	}


def build_change_event(
	tenant_id: str, doctype: str, record_name: str, module_key: str, *, port: ModelContractPort
) -> dict[str, object]:
	"""Project a committed record change into a registered event without sensitive fields or values."""
	derived = derive_event_and_tool_schemas(tenant_id, doctype, module_key, port=port)
	event_schema = derived["event_schema"]
	if not isinstance(event_schema, Mapping):
		raise UnregisteredEventError(f"No registered change event for {doctype}.")
	allowed = {entry["fieldname"] for entry in event_schema["fields"]}
	changed = [name for name in port.changed_fields(tenant_id, doctype, record_name) if name in allowed]
	return {
		"event": event_schema["event"],
		"doctype": doctype,
		"record": record_name,
		"tenant": tenant_id,
		"schema_version": derived["schema_version"],
		"changed_fields": changed,
	}


def suggest_action_proposal(
	tenant_id: str,
	doctype: str,
	module_key: str,
	summary: str,
	*,
	port: ModelContractPort,
	advisor: ActionAdvisorPort,
) -> dict[str, object]:
	"""Propose one permitted SDK action without writing records; wait gracefully when AI is unreachable."""
	cleaned = str(summary or "").strip()
	if not cleaned or "@" in cleaned:
		raise ValueError("Summary must be non-empty and free of contact addresses.")
	source = port.read_model(tenant_id, doctype, module_key)
	if source.tenant_id != tenant_id:
		raise TenantScopeError("Tenant scope mismatch.")
	allowed_actions = tuple(act for act in source.public_actions if act in set(source.permitted_actions))
	if not allowed_actions:
		raise ModelSchemaPermissionError("No permitted SDK actions for this role.")
	writable_names = tuple(f.fieldname for f in _safe_fields(source) if f.writable)
	try:
		reply = advisor.propose_action(doctype, allowed_actions, writable_names, cleaned)
	except Exception as exc:
		if isinstance(exc, ModelGatewayUnavailableError) or (
			isinstance(exc, OSError) and not isinstance(exc, PermissionError)
		):
			return {
				"status": "ai_pending",
				"doctype": doctype,
				"tenant": tenant_id,
				"schema_version": source.schema_version,
				"needs_human_approval": True,
			}
		raise
	if not isinstance(reply, Mapping) or set(reply) & FORBIDDEN_KEYS:
		raise ValueError("Proposal contains forbidden approval flags.")
	chosen = reply.get("action")
	if chosen not in allowed_actions:
		raise ValueError("Suggested action is not permitted.")
	raw_fields = reply.get("fields", ())
	names = list(raw_fields) if isinstance(raw_fields, (list, tuple, Mapping)) else None
	if names is None or not all(isinstance(n, str) and n in writable_names for n in names):
		raise ValueError("Suggested fields are not permitted.")
	return {
		"status": "proposal",
		"action": chosen,
		"doctype": doctype,
		"tenant": tenant_id,
		"schema_version": source.schema_version,
		"fields": names,
		"reason": str(reply.get("reason") or ""),
		"needs_human_approval": True,
	}
