# SPDX-License-Identifier: MIT
"""Return declarative controls, never record values or executable model output."""

import sys
from collections.abc import Callable
from dataclasses import dataclass

from platform_core.sdk import ai_pending, schema, sdk_message

# Model gateway error codes that mean no answer came from the model.
UNREACHABLE_GATEWAY_CODES = frozenset({"timeout", "connect_failed", "endpoint_unavailable", "not_sent"})


def _outage_reason(error: Exception) -> str | None:
	"""The reason the model could not answer, or None when the failure is not an outage."""
	if isinstance(error, TimeoutError):
		return "timeout"
	if _model_unreachable(error):
		return getattr(error, "code", None) or "connect_failed"
	return None


def _model_unreachable(error: Exception) -> bool:
	"""Whether the provider failed before the model could answer.

	A timeout, a refused or broken connection and a failed name lookup count. A permission
	error does not. The gateway module is looked up only if it is already loaded, so this
	module does not load the network adapters itself.
	"""
	if isinstance(error, OSError) and not isinstance(error, PermissionError):
		return True
	adapters = sys.modules.get("platform_core.model_gateway.adapters")
	gateway_error = getattr(adapters, "GatewayError", None)
	return (
		isinstance(gateway_error, type)
		and isinstance(error, gateway_error)
		and getattr(error, "code", None) in UNREACHABLE_GATEWAY_CODES
	)


@dataclass(frozen=True, slots=True)
class ComponentDefinition:
	"""Registered declarative GenUI component rule."""

	component_type: str
	requires_suggest: bool = False
	# A suggest control for a Select field must be "select". Other fields take "text".
	choice_control: bool = False

	def build(self, field_node: dict) -> dict:
		if self.requires_suggest:
			if field_node.get("mode") != "suggest":
				raise PermissionError(sdk_message("Field unavailable"))
			if ("choices" in field_node) != self.choice_control:
				raise ValueError(sdk_message("Unsupported component"))
			mode = "suggest"
		else:
			mode = "manual"
		component = {
			"field": field_node["field"],
			"editable": bool(field_node["editable"]),
			"mode": mode,
			"type": self.component_type,
		}
		if "choices" in field_node:
			# Only the defined options of the field. The model cannot add its own.
			component["choices"] = [dict(choice) for choice in field_node["choices"]]
		return component


DEFAULT_COMPONENTS: tuple[ComponentDefinition, ...] = (
	ComponentDefinition("field", requires_suggest=False),
	ComponentDefinition("text", requires_suggest=True),
	ComponentDefinition("select", requires_suggest=True, choice_control=True),
)


class ComponentCatalog:
	"""Registry of server-approved declarative GenUI component definitions."""

	def __init__(
		self,
		definitions: tuple[ComponentDefinition, ...] | list[ComponentDefinition] = DEFAULT_COMPONENTS,
	):
		if not isinstance(definitions, (tuple, list)) or not definitions:
			raise TypeError("ComponentCatalog requires a non-empty sequence of ComponentDefinition entries.")
		entries: dict[str, ComponentDefinition] = {}
		for definition in definitions:
			if not isinstance(definition, ComponentDefinition) or not definition.component_type:
				raise TypeError("Invalid ComponentDefinition entry.")
			if definition.component_type in entries:
				raise ValueError(f"Duplicate component type: {definition.component_type}")
			entries[definition.component_type] = definition
		self._entries = entries

	def resolve(self, component_type: str) -> ComponentDefinition:
		if not isinstance(component_type, str) or component_type not in self._entries:
			raise ValueError(sdk_message("Unsupported component"))
		return self._entries[component_type]

	def fallback_definition(self) -> ComponentDefinition:
		return self.resolve("field")


class GenUiSchemaService:
	"""Validate and constrain GenUI component schemas against server field read permissions."""

	def __init__(self, catalog: ComponentCatalog, schema_reader: Callable):
		if not isinstance(catalog, ComponentCatalog):
			raise TypeError("GenUiSchemaService requires a ComponentCatalog.")
		if not callable(schema_reader):
			raise TypeError("GenUiSchemaService requires a callable schema_reader.")
		self.catalog = catalog
		self.schema_reader = schema_reader

	def base_schema(self, permitted_nodes: dict[str, dict]) -> list[dict]:
		base_component = self.catalog.fallback_definition()
		return [base_component.build(node) for node in permitted_nodes.values()]

	def components(self, doc, response: list[dict] | None = None) -> list[dict]:
		permitted_nodes = {node["field"]: node for node in self.schema_reader(doc)}
		if response is None:
			return self.base_schema(permitted_nodes)
		if not isinstance(response, list):
			raise ValueError(sdk_message("Expected a component list"))

		parsed_requests: list[tuple[str, ComponentDefinition]] = []
		seen_fields: set[str] = set()
		for component_entry in response:
			if not isinstance(component_entry, dict) or set(component_entry) != {"field", "type"}:
				raise ValueError(sdk_message("Unsupported component"))
			definition = self.catalog.resolve(component_entry["type"])
			fieldname = component_entry["field"]
			if not isinstance(fieldname, str) or not fieldname.strip() or fieldname in seen_fields:
				raise ValueError(sdk_message("Invalid field"))
			seen_fields.add(fieldname)
			parsed_requests.append((fieldname, definition))

		validated_components: list[dict] = []
		for fieldname, definition in parsed_requests:
			if fieldname not in permitted_nodes:
				raise PermissionError(sdk_message("Field unavailable"))
			validated_components.append(definition.build(permitted_nodes[fieldname]))
		return validated_components

	def generate(self, doc, provider: Callable) -> list[dict]:
		if not callable(provider):
			raise TypeError("GenUiSchemaService.generate requires a callable provider.")
		initial_nodes = {node["field"]: node for node in self.schema_reader(doc)}
		suggestable_names = tuple(
			fieldname for fieldname, node in initial_nodes.items() if node.get("mode") == "suggest"
		)
		if not suggestable_names:
			return self.base_schema(initial_nodes)
		try:
			response = provider(suggestable_names)
		except Exception as error:
			# When the model cannot be reached, the base schema comes back with suggestions off.
			# The record goes on. Only its AI job waits, once per record (CC-P487).
			reason = _outage_reason(error)
			if reason is None:
				raise
			ai_pending.hold(doc, suggestable_names, reason)
			refreshed_nodes = {node["field"]: node for node in self.schema_reader(doc)}
			return self.base_schema(refreshed_nodes)
		# Recheck access after the provider call.
		validated = self.components(doc, response)
		ai_pending.release(doc)
		return validated


def genui_schema_service(
	catalog: ComponentCatalog | None = None,
	schema_reader: Callable | None = None,
) -> GenUiSchemaService:
	"""Build the production GenUI schema validation service with injected collaborators."""
	return GenUiSchemaService(
		ComponentCatalog() if catalog is None else catalog,
		schema if schema_reader is None else schema_reader,
	)


def components(doc, response: list[dict] | None = None) -> list[dict]:
	"""Pass None on provider timeout or when no model runs. Malformed results fail closed."""
	return genui_schema_service().components(doc, response)


def generate(doc, provider: Callable) -> list[dict]:
	"""Send only permitted field names. The adapter enforces the timeout."""
	return genui_schema_service().generate(doc, provider)
