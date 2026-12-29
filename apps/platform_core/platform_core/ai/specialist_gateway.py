# SPDX-License-Identifier: MIT
"""Gateway call verification and action logging for AI specialists and tools (CC-P366).

Every model call made by a specialist must be recorded in the model gateway ledger under the
active conversation digest and calling user. A specialist that reports an unrecorded model call
is switched off on the site and logged with `unrecorded_model_call`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
import importlib
import time
from typing import TYPE_CHECKING, Any

import frappe
from frappe import _
from pydantic import ValidationError

from . import access, injection, instruction_guard, schema_check
from .errors import CONTEXT, ToolDenied

if TYPE_CHECKING:
	from .registry import AiTool
	from .specialists import SpecialistRegistry

UNRECORDED_MODEL_CALL_CODE = "unrecorded_model_call"
MODEL_CALLS_METADATA_KEY = "_model_calls"


def current_conversation_digest() -> str | None:
	active_conversation = importlib.import_module("platform_core.conversation")
	reader = getattr(active_conversation, "session_id", None)
	return reader() if callable(reader) else None


@contextmanager
def open_conversation_scope(digest: str | None = None) -> Iterator[str | None]:
	active_conversation = importlib.import_module("platform_core.conversation")
	opener = getattr(active_conversation, "open_scope", None)
	if callable(opener):
		with opener(digest) as bound_digest:
			yield bound_digest
		return
	yield digest if digest is not None else current_conversation_digest()


def default_gateway_call_verifier(
	usage_log_name: str,
	*,
	session_id: str | None = None,
	user: str | None = None,
) -> bool:
	from platform_core.model_gateway import api as gateway_api

	checker = getattr(gateway_api, "has_recorded_call", None)
	if not callable(checker):
		return False
	return bool(checker(usage_log_name, session_id=session_id, user=user))


def target_fields(arguments: Mapping[str, Any] | None) -> dict[str, str | None]:
	if not isinstance(arguments, Mapping):
		return {"target_doctype": None, "target_name": None}
	doctype = arguments.get("doctype") or arguments.get("report")
	record_name = arguments.get("name")
	return {
		"target_doctype": doctype if isinstance(doctype, str) else None,
		"target_name": record_name if isinstance(record_name, str) else None,
	}


def record_action(stage: str, *, commit: bool, **fields: Any) -> None:
	access.record(stage, **fields)
	if commit:
		access.commit_own_writes()


def extract_reported_usage_logs(reported_calls: Any) -> list[str] | None:
	if isinstance(reported_calls, (str, Mapping)):
		entries: list[Any] = [reported_calls]
	elif isinstance(reported_calls, (list, tuple)):
		entries = list(reported_calls)
	else:
		return None
	extracted: list[str] = []
	for entry in entries:
		if isinstance(entry, str):
			log_name = entry.strip()
		elif isinstance(entry, Mapping):
			raw_log_name = entry.get("usage_log")
			log_name = raw_log_name.strip() if isinstance(raw_log_name, str) else ""
		else:
			log_name = ""
		if not log_name:
			return None
		extracted.append(log_name)
	if len(set(extracted)) != len(extracted):
		return None
	return extracted


class SpecialistGatewayGuard:
	"""Verify specialist-reported model calls against the model gateway ledger."""

	def __init__(
		self,
		specialist_registry: SpecialistRegistry,
		*,
		gateway_call_verifier: Callable[..., bool] | None = None,
		conversation_reader: Callable[[], str | None] | None = None,
	) -> None:
		self._registry = specialist_registry
		self._gateway_call_verifier = gateway_call_verifier or default_gateway_call_verifier
		self._conversation_reader = conversation_reader or current_conversation_digest

	def verify_and_strip(self, tool: AiTool, raw_output: Any) -> Any:
		if (
			tool.specialist is None
			or not isinstance(raw_output, dict)
			or MODEL_CALLS_METADATA_KEY not in raw_output
		):
			return raw_output
		cleaned = dict(raw_output)
		reported_calls = cleaned.pop(MODEL_CALLS_METADATA_KEY)
		usage_log_names = extract_reported_usage_logs(reported_calls)
		if usage_log_names is None:
			self._close_specialist(tool)
		active_digest = self._conversation_reader()
		active_user = self._registry.active_user()
		for usage_log_name in usage_log_names or ():
			if not self._gateway_call_verifier(
				usage_log_name,
				session_id=active_digest,
				user=active_user,
			):
				self._close_specialist(tool)
		return cleaned

	def _close_specialist(self, tool: AiTool) -> None:
		self._registry.close_for_reason(tool.name, UNRECORDED_MODEL_CALL_CODE)
		raise ToolDenied(
			UNRECORDED_MODEL_CALL_CODE,
			_(
				"Specialist {0} was closed because it reported a model call outside the model gateway.",
				context=CONTEXT,
			).format(tool.name),
		)


class RegisteredToolRunner:
	"""Run a registered non-specialist AI tool and log its step under the active conversation."""

	def __init__(
		self,
		specialist_registry: SpecialistRegistry,
		*,
		site_ai_guard: Callable[[], None],
		proposal_opener: Callable[..., tuple[dict[str, Any], Any]] | None = None,
	) -> None:
		self._registry = specialist_registry
		self._site_ai_guard = site_ai_guard
		self._proposal_opener = proposal_opener

	def run(self, tool_name: str, raw_arguments: Mapping[str, Any] | None = None) -> Any:
		wall_started = time.monotonic()
		had_prior_writes = bool(getattr(getattr(frappe, "db", None), "transaction_writes", 0))
		tool = self._registry.find_tool(tool_name) if isinstance(tool_name, str) else None
		if tool is None or tool.specialist is not None:
			record_action(
				"call",
				decision="denied",
				deny_reason="unknown_tool",
				started=wall_started,
				commit=not had_prior_writes,
			)
			raise ToolDenied("unknown_tool", _("The requested tool was not found.", context=CONTEXT))
		stage = "preview" if tool.kind == "write" else "call"
		validated_arguments: dict[str, Any] | None = None
		targets = target_fields(raw_arguments)
		try:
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
				injection.require_clean(validated_arguments)
				opener = self._proposal_opener
				if opener is None:
					from . import proposals

					opener = proposals.open_proposal
				preview_reply, proposal_doc = opener(tool, validated_arguments)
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
			tool_output = tool.handler(**validated_arguments)
			if tool.output_schema is not None:
				structured = tool_output if isinstance(tool_output, dict) else {"result": tool_output}
				if schema_check.problems(structured, tool.output_schema, "output"):
					raise ToolDenied("invalid_arguments", _("The tool refused the input.", context=CONTEXT))
			if not had_prior_writes:
				frappe.db.rollback()
			record_action(
				"call",
				decision="allowed",
				tool=tool.name,
				tool_class=tool.tool_class,
				arguments=validated_arguments,
				started=wall_started,
				commit=not had_prior_writes,
				**targets,
			)
			return tool_output
		except ToolDenied as denied:
			if not had_prior_writes:
				frappe.db.rollback()
				frappe.clear_messages()
			record_action(
				stage,
				decision="denied",
				deny_reason=denied.code,
				tool=tool.name,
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
				frappe.clear_messages()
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
