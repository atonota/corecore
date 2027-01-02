# SPDX-License-Identifier: MIT
"""Unified AI specialist profile, per-site switch store and orchestrator (CC-P363).

Specialists are declared through the existing `ai_tools` hook and loaded into
`platform_core.ai.registry`. No second hook or registry exists.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Protocol

import frappe
from frappe import _
from frappe.mcp.tools import CompactJsonSchema
from pydantic import BaseModel, ValidationError

from platform_core.model_gateway.api import require_enabled

from . import injection, instruction_guard, policy, risk, schema_check, specialist_writes
from .errors import CONTEXT, ToolDenied
from .specialist_access import SpecialistAccessGuard, is_shared_account
from .specialist_gateway import (
	UNRECORDED_MODEL_CALL_CODE,
	RegisteredToolRunner,
	SpecialistGatewayGuard,
	message_snapshot,
	record_action,
	restore_messages,
	target_fields,
)
from .tools import results

if TYPE_CHECKING:
	from .registry import AiTool

CONNECTION_TYPES = ("in_process", "mcp", "http")
USER_IDENTITY_MODES_BY_CONNECTION: dict[str, frozenset[str]] = {
	"in_process": frozenset({"session_user", "agent_token", "oauth_bearer"}),
	"mcp": frozenset({"agent_token", "oauth_bearer"}),
	"http": frozenset({"agent_token", "oauth_bearer"}),
}
VERSION_PATTERN = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")
SHORT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
SPECIALIST_SWITCH_CONFIG_KEY = "ai_specialist_switches"
SPECIALIST_DISABLE_REASON_CONFIG_KEY = "ai_specialist_disable_reasons"
MAX_TIMEOUT_SECONDS = 600.0
MAX_ALLOWED_COST = Decimal("1000000")
MAX_DESTINATION_CHARS = 255

SPECIALIST_DECLARATION_KEYS = frozenset(
	{
		"specialist",
		"non_goals",
		"connection_type",
		"output_schema",
		"max_risk_level",
		"identity_propagation",
		"license",
		"version",
		"data_destination",
		"timeout_seconds",
		"max_cost",
		"fallback_specialist",
		"enabled",
		"tools",
	}
)
SPECIALIST_MARKER_KEYS = SPECIALIST_DECLARATION_KEYS - {"output_schema"}
MAX_DECLARED_TOOLS = 64
MAX_TOOL_TEXT_CHARS = 255
# CC-P367: a specialist that declares a tool running code of these kinds is not registered.
# Words are matched on the tool name and description, split at every non-letter character.
CODE_EXECUTION_WORDS: dict[str, frozenset[str]] = {
	"Python": frozenset({"python", "python3", "ipython", "py", "jupyter", "pyexec"}),
	"SQL": frozenset({"sql", "rawsql", "mysql", "psql", "sqlite", "sqlcmd", "tsql", "plsql"}),
	"shell": frozenset(
		{"shell", "bash", "sh", "zsh", "ksh", "powershell", "pwsh", "cmd", "exec", "kabuk"}
	),
}


@dataclass(frozen=True)
class SpecialistProfile:
	"""Metadata required for every specialist registered through `ai_tools`."""

	non_goals: tuple[str, ...]
	connection_type: str
	max_risk_level: str
	identity_propagation: str | None
	license: str
	version: str
	data_destination: str
	timeout_seconds: float
	max_cost: Decimal
	fallback_specialist: str | None = None
	enabled: bool = True
	tools: tuple[str, ...] = ()

	def carries_user_identity(self) -> bool:
		"""Return true when the declared propagation mode can carry the user's identity."""
		if not self.identity_propagation:
			return False
		allowed_modes = USER_IDENTITY_MODES_BY_CONNECTION.get(self.connection_type, frozenset())
		return self.identity_propagation in allowed_modes

	def to_meta(self) -> dict[str, Any]:
		"""Return the JSON-ready `_meta.specialist` dictionary."""
		return {
			"non_goals": list(self.non_goals),
			"connection_type": self.connection_type,
			"max_risk_level": self.max_risk_level,
			"identity_propagation": self.identity_propagation,
			"license": self.license,
			"version": self.version,
			"data_destination": self.data_destination,
			"timeout_seconds": self.timeout_seconds,
			"max_cost": format(self.max_cost, "f"),
			"fallback_specialist": self.fallback_specialist,
			"enabled": self.enabled,
			"tools": list(self.tools),
		}


class SpecialistSwitchStore(Protocol):
	"""Per-site storage for specialist on/off switches."""

	def get_override(self, specialist_name: str) -> bool | None: ...

	def set_override(self, specialist_name: str, enabled: bool) -> None: ...


def _stored_site_config() -> dict[str, Any]:
	"""The configuration as it is on disk now, not the copy this request started with."""
	return frappe.get_site_config(cached=False)


def _store_site_value(config_key: str, config_value: dict[str, Any]) -> None:
	from frappe.installer import update_site_config

	update_site_config(config_key, config_value, validate=False)


def _site_config_lock():
	from frappe.utils.synchronization import filelock

	return filelock(SPECIALIST_SWITCH_CONFIG_KEY)


def blamed_tool_name(tool: AiTool, denied: ToolDenied) -> str:
	"""Name the declared fallback when it caused the denial, otherwise the called specialist."""
	profile = tool.specialist
	if profile is not None and denied.tool_name and denied.tool_name == profile.fallback_specialist:
		return denied.tool_name
	return tool.name


def refresh_switches() -> None:
	"""Read the stored switches into the configuration of this request.

	Frappe keeps the configuration in the memory of each web process for up to a minute. A
	specialist closed in another process or thread must count at once.
	"""
	stored = _stored_site_config()
	for config_key in (SPECIALIST_SWITCH_CONFIG_KEY, SPECIALIST_DISABLE_REASON_CONFIG_KEY):
		if config_key in stored:
			frappe.local.conf[config_key] = stored[config_key]


class SiteConfigSpecialistSwitchStore:
	"""Read and write specialist switches in the current company site's configuration file.

	Frappe rebuilds `frappe.conf` for every request, so a change only in memory would be lost.
	A change reads the file again under a lock. Two changes at the same time both stay.
	"""

	def __init__(
		self,
		config_reader: Callable[[], dict[str, Any]] | None = None,
		cache_reset: Callable[[], None] | None = None,
	) -> None:
		self._config_reader = config_reader or (lambda: frappe.local.conf)
		self._cache_reset = cache_reset

	def _read_map(self, config_key: str) -> Mapping[str, Any]:
		site_config = self._config_reader()
		stored = site_config.get(config_key) if isinstance(site_config, Mapping) else None
		return stored if isinstance(stored, Mapping) else {}

	def _change(self, config_key: str, specialist_name: str, new_state: bool | str | None) -> None:
		with _site_config_lock():
			stored = _stored_site_config().get(config_key)
			updated = dict(stored) if isinstance(stored, Mapping) else {}
			if new_state is None:
				updated.pop(specialist_name, None)
			else:
				updated[specialist_name] = new_state
			_store_site_value(config_key, updated)
		if self._cache_reset is not None:
			self._cache_reset()

	def get_override(self, specialist_name: str) -> bool | None:
		switches = self._read_map(SPECIALIST_SWITCH_CONFIG_KEY)
		if specialist_name not in switches:
			return None
		stored = switches[specialist_name]
		return stored if isinstance(stored, bool) else bool(stored)

	def set_override(self, specialist_name: str, enabled: bool) -> None:
		if not isinstance(enabled, bool):
			raise ValueError("enabled must be true or false")
		self._change(SPECIALIST_SWITCH_CONFIG_KEY, specialist_name, enabled)

	def get_disable_reason(self, specialist_name: str) -> str | None:
		stored_code = self._read_map(SPECIALIST_DISABLE_REASON_CONFIG_KEY).get(specialist_name)
		return stored_code if isinstance(stored_code, str) and stored_code else None

	def set_disable_reason(self, specialist_name: str, reason_code: str | None) -> None:
		self._change(SPECIALIST_DISABLE_REASON_CONFIG_KEY, specialist_name, reason_code or None)


class IdentityPropagationPolicy(Protocol):
	"""Decide whether the current user's identity can be carried to a specialist."""

	def can_propagate(self, active_user: str | None, profile: SpecialistProfile) -> bool: ...


class SessionIdentityPropagationPolicy:
	"""Require both a user-carrying declaration and an authenticated site user."""

	def can_propagate(self, active_user: str | None, profile: SpecialistProfile) -> bool:
		if not profile.carries_user_identity():
			return False
		# A shared account such as the administrator never stands in for the user (CC-P368).
		return not is_shared_account(active_user)


def resolve_output_schema(
	full_name: str,
	raw_schema: Any,
	attribute_loader: Callable[[str], Any],
) -> dict[str, Any]:
	"""Turn a JSON Schema dictionary or dotted Pydantic model path into a closed JSON Schema."""
	loaded = attribute_loader(raw_schema) if isinstance(raw_schema, str) else raw_schema
	if isinstance(loaded, type) and issubclass(loaded, BaseModel):
		schema = dict(loaded.model_json_schema(schema_generator=CompactJsonSchema))
		schema.setdefault("type", "object")
		schema.setdefault("properties", {})
		if loaded.model_config.get("extra") == "forbid":
			schema["additionalProperties"] = False
		return schema
	if isinstance(loaded, dict) and isinstance(loaded.get("type"), (str, list)):
		return dict(loaded)
	raise ValueError(f"{full_name}: output_schema must be a JSON Schema object or pydantic model path")


def _normalize_fallback_name(
	full_name: str,
	app_prefix: str,
	raw_fallback: Any,
	installed_prefixes: set[str],
) -> str | None:
	if raw_fallback is None:
		return None
	if not isinstance(raw_fallback, str):
		raise ValueError(f"{full_name}: fallback_specialist must be a tool name or None")
	candidate = raw_fallback.strip()
	if not candidate:
		return None
	if not SHORT_NAME_PATTERN.match(candidate):
		raise ValueError(f"{full_name}: fallback_specialist {candidate!r} does not match the tool pattern")
	has_known_prefix = candidate.startswith(f"{app_prefix}_") or any(
		candidate.startswith(f"{known_prefix}_") for known_prefix in installed_prefixes
	)
	normalized = candidate if has_known_prefix else f"{app_prefix}_{candidate}"
	if normalized == full_name:
		raise ValueError(f"{full_name}: fallback_specialist cannot point to the same specialist")
	return normalized


def code_execution_kind(tool_text: str) -> str | None:
	"""Return `Python`, `SQL` or `shell` when the text names a tool that runs such code."""
	words = set(re.split(r"[^0-9a-z]+", tool_text.casefold()))
	for kind, kind_words in CODE_EXECUTION_WORDS.items():
		if words & kind_words:
			return kind
	return None


def validate_declared_tools(full_name: str, raw_tools: Any) -> tuple[str, ...]:
	"""Check the tools a specialist says it uses. Python, SQL and shell tools are refused (CC-P367)."""
	if raw_tools is None:
		return ()
	if not isinstance(raw_tools, (list, tuple)) or len(raw_tools) > MAX_DECLARED_TOOLS:
		raise ValueError(f"{full_name}: tools must be a list of at most {MAX_DECLARED_TOOLS} entries")
	names: list[str] = []
	for entry in raw_tools:
		if isinstance(entry, str):
			tool_name, tool_description = entry.strip(), ""
		elif isinstance(entry, Mapping) and set(entry) <= {"name", "description"}:
			tool_name = entry.get("name").strip() if isinstance(entry.get("name"), str) else ""
			raw_description = entry.get("description", "")
			if not isinstance(raw_description, str):
				raise ValueError(f"{full_name}: a tool description must be text")
			tool_description = raw_description.strip()
		else:
			raise ValueError(f"{full_name}: every tools entry must be a name or a name and description")
		if not tool_name or len(tool_name) > MAX_TOOL_TEXT_CHARS or len(tool_description) > MAX_TOOL_TEXT_CHARS:
			raise ValueError(f"{full_name}: every tool needs a name of at most {MAX_TOOL_TEXT_CHARS} characters")
		kind = code_execution_kind(f"{tool_name} {tool_description}")
		if kind is not None:
			raise ValueError(
				f"{full_name}: declared tool {tool_name!r} runs {kind} code. "
				"A specialist with a tool that runs Python, SQL or shell commands is not registered."
			)
		names.append(tool_name)
	return tuple(names)


def build_specialist_profile(
	*,
	app: str,
	app_prefix: str,
	full_name: str,
	kind: str,
	computed_risk: str,
	declared_risk: str | None,
	declaration: Mapping[str, Any],
	attribute_loader: Callable[[str], Any],
	installed_prefixes: set[str],
) -> tuple[SpecialistProfile | None, dict[str, Any] | None]:
	"""Validate optional specialist metadata on an `ai_tools` declaration."""
	explicit_flag = declaration.get("specialist")
	if explicit_flag is not None and not isinstance(explicit_flag, bool):
		raise ValueError(f"{full_name}: specialist must be a boolean")

	has_marker_keys = bool(set(declaration) & SPECIALIST_MARKER_KEYS - {"specialist"})
	if explicit_flag is False:
		if has_marker_keys:
			raise ValueError(f"{full_name}: specialist=False cannot declare specialist metadata")
		raw_output = declaration.get("output_schema")
		resolved_output = (
			resolve_output_schema(full_name, raw_output, attribute_loader)
			if raw_output is not None
			else (results.APPROVAL_REQUIRED if kind == "write" else None)
		)
		return None, resolved_output

	if not explicit_flag and not has_marker_keys:
		raw_output = declaration.get("output_schema")
		resolved_output = (
			resolve_output_schema(full_name, raw_output, attribute_loader)
			if raw_output is not None
			else (results.APPROVAL_REQUIRED if kind == "write" else None)
		)
		return None, resolved_output

	raw_non_goals = declaration.get("non_goals")
	if not isinstance(raw_non_goals, (list, tuple)) or not raw_non_goals:
		raise ValueError(f"{full_name}: non_goals must be a non-empty list of strings")
	non_goals: list[str] = []
	for entry in raw_non_goals:
		if not isinstance(entry, str) or not entry.strip():
			raise ValueError(f"{full_name}: every non_goals entry must be a non-empty string")
		non_goals.append(entry.strip())

	connection_type = declaration.get("connection_type")
	if connection_type not in CONNECTION_TYPES:
		raise ValueError(f"{full_name}: connection_type must be one of {', '.join(CONNECTION_TYPES)}")

	raw_output = declaration.get("output_schema")
	if raw_output is not None:
		resolved_output = resolve_output_schema(full_name, raw_output, attribute_loader)
	elif kind == "write":
		resolved_output = results.APPROVAL_REQUIRED
	else:
		raise ValueError(f"{full_name}: a read specialist requires output_schema")

	max_risk_level = declaration.get("max_risk_level", declared_risk)
	if max_risk_level not in risk.LEVELS:
		raise ValueError(f"{full_name}: max_risk_level must be one of {', '.join(risk.LEVELS)}")
	if declared_risk is not None and risk.LEVELS.index(declared_risk) > risk.LEVELS.index(max_risk_level):
		raise ValueError(f"{full_name}: risk_level cannot exceed max_risk_level")
	if risk.LEVELS.index(computed_risk) > risk.LEVELS.index(max_risk_level):
		raise ValueError(f"{full_name}: max_risk_level cannot be lower than computed risk {computed_risk}")

	raw_identity = declaration.get("identity_propagation")
	if raw_identity is None:
		identity_propagation = None
	elif isinstance(raw_identity, str):
		identity_propagation = raw_identity.strip() or None
	else:
		raise ValueError(f"{full_name}: identity_propagation must be a string or None")

	raw_license = declaration.get("license")
	if not isinstance(raw_license, str) or not raw_license.strip():
		raise ValueError(f"{full_name}: license is required")
	license_name = raw_license.strip()
	if connection_type == "in_process" and app == "platform_core" and license_name.upper().startswith("AGPL"):
		raise ValueError(f"{full_name}: AGPL-licensed in_process code is not allowed in platform_core")

	raw_version = declaration.get("version")
	if not isinstance(raw_version, str) or not VERSION_PATTERN.match(raw_version.strip()):
		raise ValueError(f"{full_name}: version is required and must match {VERSION_PATTERN.pattern}")
	version_text = raw_version.strip()

	raw_destination = declaration.get("data_destination")
	if (
		not isinstance(raw_destination, str)
		or not raw_destination.strip()
		or len(raw_destination.strip()) > MAX_DESTINATION_CHARS
	):
		raise ValueError(f"{full_name}: data_destination is required")
	destination_text = raw_destination.strip()

	raw_timeout = declaration.get("timeout_seconds")
	if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
		raise ValueError(f"{full_name}: timeout_seconds must be a positive number")
	timeout_seconds = float(raw_timeout)
	if not math.isfinite(timeout_seconds) or timeout_seconds <= 0 or timeout_seconds > MAX_TIMEOUT_SECONDS:
		raise ValueError(f"{full_name}: timeout_seconds must be between 0 and {MAX_TIMEOUT_SECONDS}")

	raw_cost = declaration.get("max_cost")
	if raw_cost is None or isinstance(raw_cost, bool) or not isinstance(raw_cost, (int, float, str, Decimal)):
		raise ValueError(f"{full_name}: max_cost must be a non-negative decimal")
	try:
		max_cost = raw_cost if isinstance(raw_cost, Decimal) else Decimal(str(raw_cost))
	except InvalidOperation as invalid_cost:
		raise ValueError(f"{full_name}: max_cost must be a valid decimal") from invalid_cost
	if not max_cost.is_finite() or max_cost < Decimal("0") or max_cost > MAX_ALLOWED_COST:
		raise ValueError(f"{full_name}: max_cost must be between 0 and {MAX_ALLOWED_COST}")

	fallback_specialist = _normalize_fallback_name(
		full_name,
		app_prefix,
		declaration.get("fallback_specialist"),
		installed_prefixes,
	)

	raw_enabled = declaration.get("enabled", True)
	if not isinstance(raw_enabled, bool):
		raise ValueError(f"{full_name}: enabled must be a boolean")
	declared_tools = validate_declared_tools(full_name, declaration.get("tools"))

	profile = SpecialistProfile(
		non_goals=tuple(non_goals),
		connection_type=connection_type,
		max_risk_level=max_risk_level,
		identity_propagation=identity_propagation,
		license=license_name,
		version=version_text,
		data_destination=destination_text,
		timeout_seconds=timeout_seconds,
		max_cost=max_cost,
		fallback_specialist=fallback_specialist,
		enabled=raw_enabled,
		tools=declared_tools,
	)
	return profile, resolved_output


class SpecialistRegistry:
	"""OOP view over the single `ai_tools` registry for AI specialists."""

	def __init__(
		self,
		*,
		tools_loader: Callable[[], Sequence[AiTool]],
		roles_reader: Callable[[], Sequence[str]],
		user_reader: Callable[[], str | None],
		switch_store: SpecialistSwitchStore | None = None,
		identity_policy: IdentityPropagationPolicy | None = None,
		acceptance_blocks: Callable[[str], bool] | None = None,
	) -> None:
		self._tools_loader = tools_loader
		self._acceptance_blocks = acceptance_blocks
		self._roles_reader = roles_reader
		self._user_reader = user_reader
		self._switch_store = switch_store or SiteConfigSpecialistSwitchStore()
		self._identity_policy = identity_policy or SessionIdentityPropagationPolicy()

	def active_user(self) -> str | None:
		return self._user_reader()

	def find_tool(self, specialist_name: str) -> AiTool | None:
		return next((tool for tool in self._tools_loader() if tool.name == specialist_name), None)

	def find_specialist_tool(self, specialist_name: str) -> AiTool | None:
		tool = self.find_tool(specialist_name)
		return tool if tool is not None and tool.specialist is not None else None

	def is_switch_enabled(self, tool: AiTool) -> bool:
		if tool.specialist is None:
			return True
		override = self._switch_store.get_override(tool.name)
		return tool.specialist.enabled if override is None else override

	def inactive_status(self, tool: AiTool) -> tuple[str, str] | None:
		"""Return `(deny_code, translated_reason)` when the specialist must stay closed."""
		profile = tool.specialist
		if profile is None:
			return None
		if profile.identity_propagation is None:
			return (
				"identity_propagation_missing",
				_(
					"Identity propagation is missing for specialist {0}, so it stays closed.",
					context=CONTEXT,
				).format(tool.name),
			)
		user = self._user_reader()
		if not profile.carries_user_identity() or not self._identity_policy.can_propagate(user, profile):
			reason = _("User identity cannot be carried to specialist {0}, so it stays closed.", context=CONTEXT)
			return ("identity_not_propagated", reason.format(tool.name))
		if self._acceptance_blocks and self._acceptance_blocks(tool.name):
			reason = _("Specialist {0} is under its acceptance limit, so it stays closed.", context=CONTEXT)
			return ("acceptance_not_met", reason.format(tool.name))
		if not self.is_switch_enabled(tool):
			reason_getter = getattr(self._switch_store, "get_disable_reason", None)
			stored_reason = reason_getter(tool.name) if callable(reason_getter) else None
			if stored_reason == UNRECORDED_MODEL_CALL_CODE:
				return (
					UNRECORDED_MODEL_CALL_CODE,
					_(
						"Specialist {0} was closed because it reported a model call outside the model gateway.",
						context=CONTEXT,
					).format(tool.name),
				)
			reason = _("Specialist {0} is switched off.", context=CONTEXT)
			return ("specialist_disabled", reason.format(tool.name))
		return None

	def has_required_role(self, tool: AiTool) -> bool:
		return not tool.roles or bool(set(tool.roles) & set(self._roles_reader()))

	def is_visible(self, tool: AiTool) -> bool:
		return self.inactive_status(tool) is None and self.has_required_role(tool)

	def describe(self, tool: AiTool) -> dict[str, Any]:
		profile = tool.specialist
		if profile is None:
			raise ValueError(f"{tool.name} is not a specialist")
		inactive = self.inactive_status(tool)
		switch_enabled = self.is_switch_enabled(tool)
		return {
			"name": tool.name,
			"app": tool.app,
			"description": tool.description,
			"kind": tool.kind,
			"non_goals": list(profile.non_goals),
			"connection_type": profile.connection_type,
			"input_schema": tool.input_schema,
			"output_schema": tool.output_schema,
			"required_roles": sorted(tool.roles),
			"max_risk_level": profile.max_risk_level,
			"identity_propagation": profile.identity_propagation,
			"license": profile.license,
			"version": profile.version,
			"data_destination": profile.data_destination,
			"timeout_seconds": profile.timeout_seconds,
			"max_cost": format(profile.max_cost, "f"),
			"fallback_specialist": profile.fallback_specialist,
			"enabled": switch_enabled,
			"declared_enabled": profile.enabled,
			"tools": list(profile.tools),
			"active": inactive is None,
			"disabled_code": inactive[0] if inactive is not None else None,
			"disabled_reason": inactive[1] if inactive is not None else None,
		}

	def list_specialists(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
		records: list[dict[str, Any]] = []
		for tool in self._tools_loader():
			if tool.specialist is None:
				continue
			if not self.has_required_role(tool):
				continue
			if not include_inactive and self.inactive_status(tool) is not None:
				continue
			records.append(self.describe(tool))
		return records

	def get_specialist(self, specialist_name: str) -> dict[str, Any] | None:
		tool = self.find_specialist_tool(specialist_name)
		return self.describe(tool) if tool is not None else None

	def set_enabled(self, specialist_name: str, enabled: bool) -> dict[str, Any]:
		if not isinstance(enabled, bool):
			raise ValueError("enabled must be a boolean")
		tool = self.find_specialist_tool(specialist_name)
		if tool is None:
			raise frappe.DoesNotExistError(_("Specialist {0} was not found.", context=CONTEXT).format(specialist_name))
		self._switch_store.set_override(tool.name, enabled)
		reason_setter = getattr(self._switch_store, "set_disable_reason", None)
		if callable(reason_setter):
			reason_setter(tool.name, None)
		refreshed = self.find_specialist_tool(specialist_name) or tool
		return self.describe(refreshed)

	def close_for_reason(self, specialist_name: str, reason_code: str) -> dict[str, Any]:
		"""Switch off a specialist and persist the fixed closure reason code on the site."""
		tool = self.find_specialist_tool(specialist_name)
		if tool is None:
			raise frappe.DoesNotExistError(_("Specialist {0} was not found.", context=CONTEXT).format(specialist_name))
		self._switch_store.set_override(tool.name, False)
		reason_setter = getattr(self._switch_store, "set_disable_reason", None)
		if callable(reason_setter):
			reason_setter(tool.name, reason_code)
		refreshed = self.find_specialist_tool(specialist_name) or tool
		return self.describe(refreshed)


class _SpecialistLimitExceeded(Exception):
	def __init__(self, code: str, message: str) -> None:
		super().__init__(message)
		self.code = code
		self.message = message


class SpecialistOrchestrator:
	"""Orchestrator that discovers, toggles and invokes registered AI specialists."""

	def __init__(
		self,
		specialist_registry: SpecialistRegistry,
		*,
		site_ai_guard: Callable[[], None] = require_enabled,
		clock: Callable[[], float] = time.monotonic,
		proposal_opener: Callable[..., tuple[dict[str, Any], Any]] | None = None,
		access_guard: SpecialistAccessGuard | None = None,
		gateway_call_verifier: Callable[..., bool] | None = None,
		conversation_reader: Callable[[], str | None] | None = None,
	) -> None:
		self._registry = specialist_registry
		# Every specialist read and every proposal for a specialist write runs through this guard,
		# from the conductor and from MCP (CC-P368). `proposals` runs an approved write later.
		self._access_guard = access_guard or SpecialistAccessGuard()
		self._site_ai_guard = site_ai_guard
		self._clock = clock
		self._proposal_opener = proposal_opener
		self._gateway_guard = SpecialistGatewayGuard(
			specialist_registry,
			gateway_call_verifier=gateway_call_verifier,
			conversation_reader=conversation_reader,
		)
		self._tool_runner = RegisteredToolRunner(
			specialist_registry,
			site_ai_guard=site_ai_guard,
			proposal_opener=proposal_opener,
		)

	def list_specialists(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
		return self._registry.list_specialists(include_inactive=include_inactive)

	def get_specialist(self, specialist_name: str) -> dict[str, Any] | None:
		return self._registry.get_specialist(specialist_name)

	def set_specialist_enabled(self, specialist_name: str, enabled: bool) -> dict[str, Any]:
		return self._registry.set_enabled(specialist_name, enabled)

	def call_tool(
		self,
		tool_name: str,
		raw_arguments: Mapping[str, Any] | None = None,
	) -> Any:
		"""Run a registered non-specialist AI tool and record its step in the active conversation."""
		return self._tool_runner.run(tool_name, raw_arguments)

	def delegate(
		self,
		specialist_name: str,
		raw_arguments: Mapping[str, Any] | None = None,
		*,
		use_fallback: bool = True,
		cost_sink: Callable[[Decimal], None] | None = None,
	) -> dict[str, Any]:
		"""Validate and run one specialist call.

		`use_fallback=False` lets a caller such as the conductor (CC-P364) own the retry and
		fallback order itself. `cost_sink` receives every cost a read specialist reports, so the
		conductor can hold one cost limit for the whole request (CC-P365).
		While the specialist runs, no approval is accepted (CC-P369).
		"""
		with specialist_writes.running(specialist_name):
			return self._delegate(
				specialist_name, raw_arguments, use_fallback=use_fallback, cost_sink=cost_sink
			)

	def _delegate(
		self,
		specialist_name: str,
		raw_arguments: Mapping[str, Any] | None,
		*,
		use_fallback: bool,
		cost_sink: Callable[[Decimal], None] | None,
	) -> dict[str, Any]:
		"""Validate, run and record one specialist call under the active conversation."""
		wall_started = time.monotonic()
		had_prior_writes = bool(getattr(getattr(frappe, "db", None), "transaction_writes", 0))
		earlier_messages = message_snapshot()
		tool = self._registry.find_specialist_tool(specialist_name)
		if tool is None:
			record_action(
				"call",
				decision="denied",
				deny_reason="unknown_tool",
				started=wall_started,
				commit=not had_prior_writes,
			)
			raise ToolDenied(
				"unknown_tool",
				_("Specialist {0} was not found.", context=CONTEXT).format(specialist_name),
			)
		stage = "preview" if tool.kind == "write" else "call"
		validated_arguments: dict[str, Any] | None = None
		targets = target_fields(raw_arguments)
		try:
			inactive = self._registry.inactive_status(tool)
			if inactive is not None:
				raise ToolDenied(inactive[0], inactive[1])
			if not self._registry.has_required_role(tool):
				raise ToolDenied(
					"role_required",
					_("Your roles do not allow tool {0}.", context=CONTEXT).format(tool.name),
				)
			try:
				self._site_ai_guard()
			except frappe.PermissionError:
				record_action(
					stage,
					decision="denied",
					deny_reason="ai_disabled",
					tool=tool.name,
					tool_class=tool.tool_class,
					started=wall_started,
					commit=not had_prior_writes,
				)
				raise
			try:
				validated_arguments = tool.arguments.model_validate(dict(raw_arguments or {})).model_dump()
			except ValidationError as validation_error:
				raise ToolDenied("invalid_arguments", str(validation_error)) from None
			if instruction_guard.blocks_call(
				validated_arguments,
				destructive=tool.destructive,
				billable=tool.billable,
			):
				targets = {"target_doctype": None, "target_name": None}
				raise ToolDenied(
					"suspicious_instruction",
					_(
						"A suspicious instruction was found in the tool arguments. The call was stopped.",
						context=CONTEXT,
					),
				)
			if tool.kind == "write":
				preview_reply, proposal_doc = self.open_write_proposal(tool, validated_arguments)
				record_action(
					"preview",
					decision="allowed",
					tool=tool.name,
					tool_class=tool.tool_class,
					arguments=validated_arguments,
					proposal=getattr(proposal_doc, "name", None),
					approval_state=getattr(proposal_doc, "status", None),
					target_doctype=getattr(proposal_doc, "target_doctype", None),
					target_name=getattr(proposal_doc, "target_name", None),
					started=wall_started,
					commit=not had_prior_writes,
				)
				return preview_reply
			self._access_guard.check_arguments(validated_arguments)
			specialist_output, executed_tool = self._execute_read_with_tool(
				tool, validated_arguments, use_fallback=use_fallback, cost_sink=cost_sink
			)
			if not had_prior_writes:
				frappe.db.rollback()
			record_action(
				"call",
				decision="allowed",
				tool=executed_tool.name,
				tool_class=executed_tool.tool_class,
				arguments=validated_arguments,
				started=wall_started,
				commit=not had_prior_writes,
				**targets,
			)
			return specialist_output
		except ToolDenied as denied:
			if not had_prior_writes:
				frappe.db.rollback()
			restore_messages(earlier_messages)
			record_action(
				stage,
				decision="denied",
				deny_reason=denied.code,
				tool=blamed_tool_name(tool, denied),
				tool_class=tool.tool_class,
				arguments=validated_arguments,
				started=wall_started,
				commit=not had_prior_writes,
				**targets,
			)
			raise
		except frappe.PermissionError:
			raise
		except Exception:
			if not had_prior_writes:
				frappe.db.rollback()
			restore_messages(earlier_messages)
			record_action(
				stage,
				decision="error",
				deny_reason="internal_error",
				tool=tool.name,
				tool_class=tool.tool_class,
				arguments=validated_arguments,
				started=wall_started,
				commit=not had_prior_writes,
				**targets,
			)
			raise

	def open_write_proposal(
		self, tool: AiTool, validated_arguments: dict[str, Any]
	) -> tuple[dict[str, Any], Any]:
		"""Open the proposal of a write specialist. Return the preview reply and the proposal record."""
		self._access_guard.check_arguments(validated_arguments)
		injection.require_clean(validated_arguments)
		opener = self._proposal_opener
		if opener is None:
			from . import proposals

			opener = proposals.open_proposal
		return self._access_guard.open_write(lambda: opener(tool, validated_arguments))

	def execute_read_tool(
		self,
		tool: AiTool,
		validated_arguments: dict[str, Any],
		*,
		use_fallback: bool = True,
		cost_sink: Callable[[Decimal], None] | None = None,
	) -> Any:
		"""Run a read specialist with time/cost ceilings, output schema validation and fallback."""
		specialist_output, _executed_tool = self._execute_read_with_tool(
			tool, validated_arguments, use_fallback=use_fallback, cost_sink=cost_sink
		)
		return specialist_output

	def _execute_read_with_tool(
		self,
		tool: AiTool,
		validated_arguments: dict[str, Any],
		*,
		use_fallback: bool,
		cost_sink: Callable[[Decimal], None] | None,
	) -> tuple[Any, AiTool]:
		"""Run the read, or its fallback. Return the output and the tool that gave it."""
		with specialist_writes.running(tool.name):
			return self._execute_read_tool(
				tool, validated_arguments, use_fallback=use_fallback, cost_sink=cost_sink
			)

	def _execute_read_tool(
		self,
		tool: AiTool,
		validated_arguments: dict[str, Any],
		*,
		use_fallback: bool,
		cost_sink: Callable[[Decimal], None] | None,
	) -> tuple[Any, AiTool]:
		inactive = self._registry.inactive_status(tool)
		if inactive is not None:
			raise ToolDenied(inactive[0], inactive[1])
		if not self._registry.has_required_role(tool):
			raise ToolDenied(
				"role_required",
				_("Your roles do not allow tool {0}.", context=CONTEXT).format(tool.name),
			)
		self._access_guard.check_arguments(validated_arguments)
		try:
			return self._run_single_read(tool, validated_arguments, cost_sink), tool
		except _SpecialistLimitExceeded as primary_failure:
			fallback_tool = self._eligible_fallback(tool) if use_fallback else None
			if fallback_tool is None:
				raise ToolDenied(primary_failure.code, primary_failure.message) from None
			try:
				fallback_arguments = fallback_tool.arguments.model_validate(validated_arguments).model_dump()
			except ValidationError:
				raise ToolDenied(primary_failure.code, primary_failure.message) from None
			try:
				return self._run_single_read(fallback_tool, fallback_arguments, cost_sink), fallback_tool
			except _SpecialistLimitExceeded as fallback_failure:
				raise ToolDenied(fallback_failure.code, fallback_failure.message) from None

	def eligible_fallback(self, primary_tool: AiTool) -> AiTool | None:
		"""Return the declared fallback read specialist when it is open for the current user."""
		return self._eligible_fallback(primary_tool)

	def _eligible_fallback(self, primary_tool: AiTool) -> AiTool | None:
		profile = primary_tool.specialist
		if profile is None or not profile.fallback_specialist:
			return None
		candidate = self._registry.find_specialist_tool(profile.fallback_specialist)
		if candidate is None or candidate.name == primary_tool.name or candidate.kind != "read":
			return None
		if not self._registry.is_visible(candidate):
			return None
		return candidate

	def _run_single_read(
		self,
		tool: AiTool,
		validated_arguments: dict[str, Any],
		cost_sink: Callable[[Decimal], None] | None = None,
	) -> Any:
		profile = tool.specialist
		started_at = self._clock()

		def call_handler() -> Any:
			handler_output = tool.handler(**validated_arguments)
			# The cost is spent now, also when a later time, access or cost check refuses the reply.
			reported_cost = self._reported_cost(tool, handler_output)
			if cost_sink is not None and reported_cost is not None:
				cost_sink(reported_cost)
			return handler_output

		try:
			raw_output = self._access_guard.run(call_handler)
		except TimeoutError:
			raise _SpecialistLimitExceeded(
				"specialist_timeout",
				_("Specialist {0} exceeded its time limit.", context=CONTEXT).format(tool.name),
			) from None
		elapsed = self._clock() - started_at
		if profile is not None and elapsed > profile.timeout_seconds:
			raise _SpecialistLimitExceeded(
				"specialist_timeout",
				_("Specialist {0} exceeded its time limit.", context=CONTEXT).format(tool.name),
			)
		verified_output = self._gateway_guard.verify_and_strip(tool, raw_output)
		cleaned_output = self._check_and_strip_cost(tool, verified_output)
		if tool.output_schema is not None:
			structured = cleaned_output if isinstance(cleaned_output, dict) else {"result": cleaned_output}
			if schema_check.problems(structured, tool.output_schema, "output"):
				raise ToolDenied(
					"invalid_specialist_output",
					_("Specialist {0} returned an invalid output.", context=CONTEXT).format(tool.name),
				)
		return cleaned_output

	@staticmethod
	def _reported_cost(tool: AiTool, raw_output: Any) -> Decimal | None:
		"""Return the valid `_cost` of a specialist reply. A missing or invalid cost gives None."""
		if tool.specialist is None or not isinstance(raw_output, dict) or "_cost" not in raw_output:
			return None
		raw_cost = raw_output["_cost"]
		try:
			cost = raw_cost if isinstance(raw_cost, Decimal) else Decimal(str(raw_cost))
		except InvalidOperation:
			return None
		return cost if cost.is_finite() and cost >= 0 else None

	def _check_and_strip_cost(self, tool: AiTool, raw_output: Any) -> Any:
		profile = tool.specialist
		if profile is None or not isinstance(raw_output, dict) or "_cost" not in raw_output:
			return raw_output
		cleaned = {key: entry for key, entry in raw_output.items() if key != "_cost"}
		reported_cost = self._reported_cost(tool, raw_output)
		if reported_cost is None:
			raise ToolDenied(
				"invalid_specialist_output",
				_("Specialist {0} returned an invalid output.", context=CONTEXT).format(tool.name),
			)
		if reported_cost > profile.max_cost:
			raise _SpecialistLimitExceeded(
				"specialist_cost_limit",
				_("Specialist {0} exceeded its cost limit.", context=CONTEXT).format(tool.name),
			)
		return cleaned


__all__ = [
	"CONNECTION_TYPES",
	"SPECIALIST_DECLARATION_KEYS",
	"SPECIALIST_MARKER_KEYS",
	"SPECIALIST_SWITCH_CONFIG_KEY",
	"IdentityPropagationPolicy",
	"SessionIdentityPropagationPolicy",
	"SiteConfigSpecialistSwitchStore",
	"SpecialistOrchestrator",
	"SpecialistProfile",
	"SpecialistRegistry",
	"SpecialistSwitchStore",
	"build_specialist_profile",
	"code_execution_kind",
	"resolve_output_schema",
]
