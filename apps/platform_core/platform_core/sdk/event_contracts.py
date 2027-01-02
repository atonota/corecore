# SPDX-License-Identifier: MIT
"""CC-P740 (HYB-DDD04): versioned business event contracts, compatibility rules and domain ports."""

from __future__ import annotations

import operator
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol, runtime_checkable
from uuid import uuid4

DEFAULT_PERMITTED_ROLE = "DDD04 Event Operator"
_MODULE_CODE = re.compile(r"^[a-z][a-z0-9_]*$")
_MACHINE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_CLAUSE = re.compile(r"^\s*(>=|<=|==|!=|>|<)\s*((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})\s*$")
_OPERATORS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt}
_FIELD_TYPES = ("string", "integer", "boolean", "object", "array")


class InvalidEventEnvelopeError(ValueError):
	"""Producer, event identifier, version, tenant or event name is missing or malformed."""

	http_status_code = 417


class IncompatibleEventSchemaError(ValueError):
	"""Event schema version or field structure is incompatible with the declared contract."""

	http_status_code = 422


class EventOwnershipError(PermissionError):
	"""Another module owns the event contract or its source record type."""

	http_status_code = 403


class SourceTableWriteError(PermissionError):
	"""An event consumer attempted to write directly to a producer's source table."""

	http_status_code = 403


class TenantMismatchError(PermissionError):
	"""Event tenant does not match the active site or workspace scope."""

	http_status_code = 403


class EventPermissionError(PermissionError):
	"""Caller role or webhook signature is not authorised for this event action."""

	http_status_code = 403


def _require_pattern(raw: object, pattern: re.Pattern[str], label: str) -> str:
	if not isinstance(raw, str) or not pattern.fullmatch(raw):
		raise InvalidEventEnvelopeError(f"Invalid or missing {label} in business event envelope.")
	return raw


def parse_semver(version: object) -> tuple[int, int, int]:
	"""Parse a strict three-part SemVer string or raise InvalidEventEnvelopeError."""
	major, minor, patch_num = (int(part) for part in _require_pattern(version, _SEMVER, "version").split("."))
	return (major, minor, patch_num)


def version_matches_range(version: str, supported_range: str) -> bool:
	"""Return True when `version` satisfies every comma-separated SemVer clause."""
	if not isinstance(supported_range, str) or not supported_range.strip():
		raise IncompatibleEventSchemaError("Consumer version range is required.")
	parsed_version = parse_semver(version)
	for clause in supported_range.split(","):
		matched = _CLAUSE.fullmatch(clause)
		if not matched:
			raise IncompatibleEventSchemaError(f"Invalid consumer version range: {supported_range}")
		if not _OPERATORS[matched.group(1)](parsed_version, tuple(int(part) for part in matched.group(2).split("."))):
			return False
	return True


def validate_envelope_fields(*, event: object, producer: object, event_id: object, version: object, tenant: object) -> tuple[str, str, str, str, str]:
	"""Validate all five mandatory business event envelope headers together."""
	parse_semver(version)
	return (
		_require_pattern(event, _MACHINE_ID, "event"),
		_require_pattern(producer, _MODULE_CODE, "producer"),
		_require_pattern(event_id, _MACHINE_ID, "event_id"),
		str(version),
		_require_pattern(tenant, _TENANT_ID, "tenant"),
	)


def _matches_type(candidate: object, declared_type: str) -> bool:
	if declared_type == "integer":
		return isinstance(candidate, int) and not isinstance(candidate, bool)
	type_map = {"string": str, "boolean": bool, "object": Mapping, "array": (list, tuple)}
	return isinstance(candidate, type_map[declared_type]) if declared_type in type_map else False


def _validate_field_map(spec: Mapping[str, str], label: str) -> Mapping[str, str]:
	if not isinstance(spec, Mapping):
		raise ValueError(f"Expected a mapping for {label}.")
	for field_name, declared_type in spec.items():
		if not isinstance(field_name, str) or not _MODULE_CODE.fullmatch(field_name) or declared_type not in _FIELD_TYPES:
			raise ValueError(f"Invalid event field declaration {field_name!r}: {declared_type!r}.")
	return MappingProxyType(dict(spec))


@dataclass(frozen=True, slots=True)
class BusinessEventEnvelope:
	"""Immutable versioned business event carrying producer, identity, SemVer and tenant scope."""

	event: str
	producer: str
	event_id: str
	version: str
	tenant: str
	fields: Mapping[str, object] = field(default_factory=dict)

	def __post_init__(self) -> None:
		validate_envelope_fields(event=self.event, producer=self.producer, event_id=self.event_id, version=self.version, tenant=self.tenant)
		if not isinstance(self.fields, Mapping):
			raise IncompatibleEventSchemaError("Event payload fields must be a mapping.")
		object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))

	def to_dict(self) -> dict[str, object]:
		"""Serialize to the canonical webhook and event wire dictionary."""
		return {"type": self.event, "producer": self.producer, "event_id": self.event_id, "version": self.version, "tenant": self.tenant, "data": dict(self.fields)}


@dataclass(frozen=True, slots=True)
class EventProducerContract:
	"""Single-owner producer schema declaration for one business event version."""

	event: str
	producer: str
	source_doctype: str
	version: str
	required_fields: Mapping[str, str]
	optional_fields: Mapping[str, str] = field(default_factory=dict)

	def __post_init__(self) -> None:
		_require_pattern(self.event, _MACHINE_ID, "event")
		_require_pattern(self.producer, _MODULE_CODE, "producer")
		if not isinstance(self.source_doctype, str) or not self.source_doctype.strip():
			raise ValueError("A non-empty source_doctype is required.")
		parse_semver(self.version)
		req, opt = _validate_field_map(self.required_fields, "required_fields"), _validate_field_map(self.optional_fields, "optional_fields")
		if set(req) & set(opt):
			raise ValueError("A field cannot be both required and optional.")
		object.__setattr__(self, "required_fields", req)
		object.__setattr__(self, "optional_fields", opt)

	def build_envelope(self, *, tenant: str, actor_module: str, fields: Mapping[str, object], event_id: str | None = None) -> BusinessEventEnvelope:
		"""Validate producer ownership, schema fields and envelope identity before emission."""
		if actor_module != self.producer:
			raise EventOwnershipError(f"Module {actor_module!r} cannot publish events owned by {self.producer!r}.")
		if not isinstance(fields, Mapping):
			raise IncompatibleEventSchemaError("Event payload fields must be a mapping.")
		unexpected = set(fields) - (set(self.required_fields) | set(self.optional_fields))
		if unexpected:
			raise IncompatibleEventSchemaError(f"Undeclared producer fields: {sorted(unexpected)}")
		for req_name, req_type in self.required_fields.items():
			if req_name not in fields or not _matches_type(fields[req_name], req_type):
				raise IncompatibleEventSchemaError(f"Required field {req_name!r} must match type {req_type}.")
		for opt_name, opt_type in self.optional_fields.items():
			if opt_name in fields and fields[opt_name] is not None and not _matches_type(fields[opt_name], opt_type):
				raise IncompatibleEventSchemaError(f"Optional field {opt_name!r} must match type {opt_type}.")
		resolved_id = str(uuid4()) if event_id is None else event_id
		cleaned = {key: fields[key] for key in fields if fields[key] is not None}
		return BusinessEventEnvelope(self.event, self.producer, resolved_id, self.version, tenant, cleaned)


@dataclass(frozen=True, slots=True)
class EventConsumerContract:
	"""Consumer expectation tolerating new optional fields within a compatible SemVer range."""

	consumer: str
	event: str
	expected_producer: str
	supported_range: str
	required_fields: Mapping[str, str]
	optional_fields: Mapping[str, str] = field(default_factory=dict)
	projection_table: str = ""

	def __post_init__(self) -> None:
		_require_pattern(self.consumer, _MODULE_CODE, "consumer")
		_require_pattern(self.event, _MACHINE_ID, "event")
		_require_pattern(self.expected_producer, _MODULE_CODE, "expected_producer")
		version_matches_range("1.0.0", self.supported_range)
		object.__setattr__(self, "required_fields", _validate_field_map(self.required_fields, "required_fields"))
		object.__setattr__(self, "optional_fields", _validate_field_map(self.optional_fields, "optional_fields"))

	def read_envelope(self, raw_envelope: BusinessEventEnvelope | Mapping[str, object], *, active_tenant: str) -> dict[str, object]:
		"""Validate producer, event_id, version, tenant and consumer schema compatibility."""
		_require_pattern(active_tenant, _TENANT_ID, "active_tenant")
		wire = raw_envelope.to_dict() if isinstance(raw_envelope, BusinessEventEnvelope) else raw_envelope
		if not isinstance(wire, Mapping):
			raise InvalidEventEnvelopeError("Expected a mapping or BusinessEventEnvelope.")
		checked_event, checked_producer, checked_id, checked_version, checked_tenant = validate_envelope_fields(
			event=wire.get("type") or wire.get("event"),
			producer=wire.get("producer"),
			event_id=wire.get("event_id"),
			version=wire.get("version"),
			tenant=wire.get("tenant"),
		)
		if checked_tenant != active_tenant:
			raise TenantMismatchError("Event tenant does not match the active consumer tenant.")
		if checked_event != self.event or checked_producer != self.expected_producer:
			raise EventOwnershipError("Event producer or type does not match the consumer contract.")
		if not version_matches_range(checked_version, self.supported_range):
			raise IncompatibleEventSchemaError(f"Event version {checked_version} is outside supported range {self.supported_range}.")
		payload_fields = wire.get("data") if "data" in wire else wire.get("fields")
		if not isinstance(payload_fields, Mapping):
			raise IncompatibleEventSchemaError("Event payload body must be a JSON object.")
		projected: dict[str, object] = {}
		for req_name, req_type in self.required_fields.items():
			if req_name not in payload_fields or not _matches_type(payload_fields[req_name], req_type):
				raise IncompatibleEventSchemaError(f"Consumer required field {req_name!r} is missing or incompatible.")
			projected[req_name] = payload_fields[req_name]
		for opt_name, opt_type in self.optional_fields.items():
			if opt_name in payload_fields and payload_fields[opt_name] is not None:
				if not _matches_type(payload_fields[opt_name], opt_type):
					raise IncompatibleEventSchemaError(f"Consumer optional field {opt_name!r} has an incompatible type.")
				projected[opt_name] = payload_fields[opt_name]
		return {"event": checked_event, "producer": checked_producer, "event_id": checked_id, "version": checked_version, "tenant": checked_tenant, "fields": projected}


class EventContractRegistry:
	"""Enforces single producer ownership per event and per source table."""

	def __init__(self) -> None:
		self._event_owners: dict[str, str] = {}
		self._table_owners: dict[str, str] = {}
		self._projection_fields: dict[tuple[str, str], frozenset[str]] = {}
		self._projection_sources: dict[tuple[str, str], tuple[str, str]] = {}

	def register_producer(self, contract: EventProducerContract) -> None:
		if self._event_owners.get(contract.event, contract.producer) != contract.producer:
			raise EventOwnershipError(f"Event {contract.event!r} is already owned by another producer.")
		if self._table_owners.get(contract.source_doctype, contract.producer) != contract.producer:
			raise EventOwnershipError(f"Source table {contract.source_doctype!r} is already owned by another producer.")
		self._event_owners[contract.event] = contract.producer
		self._table_owners[contract.source_doctype] = contract.producer

	def register_consumer(self, contract: EventConsumerContract) -> None:
		if contract.projection_table:
			if self._event_owners.get(contract.event) != contract.expected_producer:
				raise EventOwnershipError("The event producer is not registered.")
			if contract.projection_table in self._table_owners:
				raise SourceTableWriteError("A source table cannot be used as a projection.")
			key = (contract.consumer, contract.projection_table)
			source = (contract.event, contract.expected_producer)
			if self._projection_sources.get(key, source) != source:
				raise EventOwnershipError("The projection has another event source.")
			allowed = frozenset(contract.required_fields) | frozenset(contract.optional_fields)
			if allowed & {"doctype", "name", "record_key", "tenant_id", "flags", "owner", "docstatus",
					"creation", "modified", "modified_by", "parent", "parenttype", "parentfield", "idx"}:
				raise EventPermissionError("Projection contracts cannot declare system fields.")
			self._projection_fields[key] = allowed
			self._projection_sources[key] = source

	def require_registered_source(self, contract: EventConsumerContract) -> None:
		key = (contract.consumer, contract.projection_table)
		if self._projection_sources.get(key) != (contract.event, contract.expected_producer):
			raise EventOwnershipError("This event source is not registered for the projection.")

	def guard_table_write(self, actor_module: str, target_table: str) -> None:
		"""Refuse a consumer or foreign module writing directly to a producer's source table."""
		if target_table in self._table_owners or (actor_module, target_table) not in self._projection_fields:
			raise SourceTableWriteError(f"Module {actor_module!r} cannot write directly to source table {target_table!r}.")

	def projection_data(self, actor_module: str, target_table: str, fields: Mapping[str, object]) -> dict:
		self.guard_table_write(actor_module, target_table)
		projection = dict(fields)
		if projection.keys() - self._projection_fields[actor_module, target_table]:
			raise EventPermissionError("Projection fields must belong to the registered contract.")
		return projection


@runtime_checkable
class EventTransportPort(Protocol):
	"""Domain port for publishing a validated business event envelope."""

	def publish_envelope(self, contract: EventProducerContract, *, actor_module: str, tenant_id: str, fields: Mapping[str, object], event_id: str | None = None) -> BusinessEventEnvelope: ...


@runtime_checkable
class ProjectionStorePort(Protocol):
	"""Domain port for writing and reading consumer projections without source-table access."""

	def write_projection(self, actor_module: str, tenant_id: str, target_table: str, record_id: str, fields: Mapping[str, object]) -> dict[str, object]: ...
	def read_projection(self, tenant_id: str, target_table: str, record_id: str) -> dict[str, object] | None: ...


class BusinessEventExchange:
	"""Domain service coordinating event emission and consumer projection through domain ports."""

	def __init__(self, registry: EventContractRegistry, transport: EventTransportPort, projections: ProjectionStorePort) -> None:
		self._registry, self._transport, self._projections = registry, transport, projections

	@property
	def transport(self) -> EventTransportPort:
		return self._transport

	@property
	def projections(self) -> ProjectionStorePort:
		return self._projections

	def publish(self, contract: EventProducerContract, *, actor_module: str, tenant_id: str, fields: Mapping[str, object], event_id: str | None = None) -> BusinessEventEnvelope:
		self._registry.register_producer(contract)
		return self._transport.publish_envelope(contract, actor_module=actor_module, tenant_id=tenant_id, fields=fields, event_id=event_id)

	def consume(self, consumer: EventConsumerContract, raw_envelope: BusinessEventEnvelope | Mapping[str, object], *, active_tenant: str, record_id: str, target_table: str | None = None) -> dict[str, object]:
		destination = target_table or consumer.projection_table
		if destination and destination != consumer.projection_table:
			raise SourceTableWriteError("The target does not match the consumer contract.")
		if destination:
			self._registry.guard_table_write(consumer.consumer, destination)
			self._registry.require_registered_source(consumer)
		verified = consumer.read_envelope(raw_envelope, active_tenant=active_tenant)
		if destination:
			self._projections.write_projection(consumer.consumer, active_tenant, destination, record_id, verified["fields"])
		return verified


class FakeTenantEventWorkspace:
	"""In-memory multi-tenant storage for fake domain port testing."""

	def __init__(self) -> None:
		self.published: dict[str, list[BusinessEventEnvelope]] = {}
		self.tables: dict[str, dict[str, dict[str, dict[str, object]]]] = {}


class FakeEventTransport:
	"""Fake EventTransportPort enforcing tenant scope and permitted role."""

	def __init__(self, workspace: FakeTenantEventWorkspace, *, active_tenant: str, roles: Collection[str], permitted_role: str = DEFAULT_PERMITTED_ROLE) -> None:
		self._workspace, self._active_tenant, self._roles, self._permitted_role = workspace, active_tenant, frozenset(roles), permitted_role

	def publish_envelope(self, contract: EventProducerContract, *, actor_module: str, tenant_id: str, fields: Mapping[str, object], event_id: str | None = None) -> BusinessEventEnvelope:
		if not self._active_tenant or tenant_id != self._active_tenant:
			raise TenantMismatchError("Tenant does not match the active event transport scope.")
		if self._permitted_role not in self._roles:
			raise EventPermissionError("Role is not permitted to publish business events.")
		envelope = contract.build_envelope(tenant=tenant_id, actor_module=actor_module, fields=fields, event_id=event_id)
		self._workspace.published.setdefault(tenant_id, []).append(envelope)
		return envelope


class FakeProjectionStore:
	"""Fake ProjectionStorePort enforcing tenant isolation, role permission and source-table guard."""

	def __init__(self, workspace: FakeTenantEventWorkspace, *, registry: EventContractRegistry, active_tenant: str, roles: Collection[str], permitted_role: str = DEFAULT_PERMITTED_ROLE) -> None:
		self._workspace, self._registry, self._active_tenant, self._roles, self._permitted_role = workspace, registry, active_tenant, frozenset(roles), permitted_role

	def _check_access(self, tenant_id: str) -> None:
		if not self._active_tenant or tenant_id != self._active_tenant:
			raise TenantMismatchError("Tenant does not match the active projection scope.")
		if self._permitted_role not in self._roles:
			raise EventPermissionError("Role is not permitted to write event projections.")

	def write_projection(self, actor_module: str, tenant_id: str, target_table: str, record_id: str, fields: Mapping[str, object]) -> dict[str, object]:
		self._check_access(tenant_id)
		stored = self._registry.projection_data(actor_module, target_table, fields)
		self._workspace.tables.setdefault(tenant_id, {}).setdefault(target_table, {})[record_id] = stored
		return stored

	def read_projection(self, tenant_id: str, target_table: str, record_id: str) -> dict[str, object] | None:
		self._check_access(tenant_id)
		stored = self._workspace.tables.get(tenant_id, {}).get(target_table, {}).get(record_id)
		return None if stored is None else dict(stored)
