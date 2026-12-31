# SPDX-License-Identifier: MIT
"""Translate Responses-format requests to the model gateway and back (CC-P377).

A separately installed app that speaks only the Responses format reaches a model through
this translator. The gateway `complete` call does the real work, so every call is checked,
masked and written to `PLT AI Usage Log` like any other gateway call.

In read-only mode the translator accepts only tools on an explicit allowlist whose tool
definitions carry no write or destructive declaration. Any unlisted or record-changing tool is
refused before the model is called, and any model answer that calls an unlisted or unoffered
tool is refused as well.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from typing import Any
from uuid import uuid4

from platform_core.model_gateway.policy import Denied

READ_ONLY_CODE = "read_only_mode"
# Read-only mode accepts only tools on this explicit allowlist.
# Prefix matching is never used because a `get_*` tool can still change records,
# and raw SQL, Python or shell tools must never run.
ALLOWED_READ_TOOLS = frozenset(
	{
		"get",
		"get_count",
		"get_doc",
		"get_document",
		"get_doctype_schema",
		"get_list",
		"get_meta",
		"get_single_value",
		"get_value",
		"has_permission",
		"list_documents",
		"plt_get_document",
		"plt_get_doctype_schema",
		"plt_get_proposal",
		"plt_list_documents",
		"plt_run_report",
		"plt_search_doctypes",
		"run_report",
		"search_doctypes",
	}
)
REQUEST_KEYS = frozenset(
	{"model", "input", "instructions", "tools", "tool_choice", "max_output_tokens", "metadata", "store", "stream"}
)
TOOL_CHOICE_MODES = frozenset({"none", "auto", "required"})
ROLE_MAP = {"user": "user", "assistant": "assistant", "system": "system", "developer": "system"}
TEXT_PART_TYPES = frozenset({"input_text", "output_text", "text"})
DEFAULT_OUTPUT_LIMIT = 1024

Completer = Callable[..., Mapping[str, Any]]


def is_read_tool(tool_name: Any, *, allowed_tools: Collection[str] = ALLOWED_READ_TOOLS) -> bool:
	"""Return true only when `tool_name` is an exact entry of the explicit read-only allowlist."""
	return isinstance(tool_name, str) and tool_name in allowed_tools


class ResponsesTranslator:
	"""Turn one Responses request into a gateway call and the gateway answer into a Responses object."""

	def __init__(
		self,
		completer: Completer,
		*,
		read_only: bool = True,
		allowed_tools: Collection[str] | None = None,
	) -> None:
		self._completer = completer
		self._read_only = read_only
		if allowed_tools is None:
			self._allowed_tools = ALLOWED_READ_TOOLS
		else:
			normalized = frozenset(allowed_tools)
			if not all(isinstance(name, str) and name for name in normalized):
				raise ValueError("allowed_tools must contain non-empty tool names")
			if read_only and not normalized <= ALLOWED_READ_TOOLS:
				unlisted = ", ".join(sorted(normalized - ALLOWED_READ_TOOLS))
				raise ValueError(f"read-only allowed_tools cannot include unlisted tools: {unlisted}")
			self._allowed_tools = normalized

	def complete(self, route: str, body: Mapping[str, Any]) -> dict[str, Any]:
		"""Run the request on the gateway route and return the answer in the Responses format."""
		messages, tools, limit = self.to_gateway(body)
		answer = self._completer(route, messages, tools=tools or None, schema=None, limit=limit)
		return self.to_response(answer, offered_tools=[tool["name"] for tool in tools])

	def to_gateway(self, body: Mapping[str, Any]) -> tuple[list[dict], list[dict], int]:
		"""Return the gateway messages, tools and output limit of a Responses request."""
		if not isinstance(body, Mapping) or set(body) - REQUEST_KEYS or body.get("stream"):
			raise Denied(400, "invalid_request")
		messages: list[dict] = []
		instructions = body.get("instructions")
		if instructions is not None:
			if not isinstance(instructions, str):
				raise Denied(400, "invalid_request")
			messages.append({"role": "system", "content": instructions})
		messages.extend(self._input_messages(body.get("input")))
		tools = [self._gateway_tool(tool) for tool in body.get("tools") or []]
		self._check_tool_choice(body.get("tool_choice"), {tool["name"] for tool in tools})
		limit = body.get("max_output_tokens", DEFAULT_OUTPUT_LIMIT)
		if type(limit) is not int:
			raise Denied(400, "invalid_request")
		return messages, tools, limit

	def to_response(
		self,
		answer: Mapping[str, Any],
		*,
		offered_tools: Collection[str] | None = None,
	) -> dict[str, Any]:
		"""Return the Responses object of a gateway answer."""
		tool_calls = list(answer.get("tool_calls") or [])
		if self._read_only:
			allowed_for_answer = (
				self._allowed_tools & frozenset(offered_tools)
				if offered_tools is not None
				else self._allowed_tools
			)
			for call in tool_calls:
				call_name = call.get("name") if isinstance(call, Mapping) else None
				if not is_read_tool(call_name, allowed_tools=allowed_for_answer):
					raise Denied(403, READ_ONLY_CODE)
		# An answer cut at the output limit is incomplete, as in the Responses format.
		status = "incomplete" if answer.get("truncated") is True else "completed"
		text = answer.get("text") or ""
		output: list[dict[str, Any]] = []
		if text:
			output.append(
				{
					"type": "message",
					"id": f"msg_{uuid4().hex}",
					"role": "assistant",
					"status": status,
					"content": [{"type": "output_text", "text": text, "annotations": []}],
				}
			)
		for call in tool_calls:
			output.append(
				{
					"type": "function_call",
					"id": f"fc_{uuid4().hex}",
					"call_id": call.get("id"),
					"name": call.get("name"),
					"arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
					"status": "completed",
				}
			)
		usage = answer.get("usage") or {}
		input_tokens, output_tokens = usage.get("input"), usage.get("output")
		total = input_tokens + output_tokens if input_tokens is not None and output_tokens is not None else None
		metadata = {
			key: answer[key] for key in ("ai_generated", "disclosure_key", "disclosure_text") if key in answer
		}
		return {
			"id": f"resp_{uuid4().hex}",
			"object": "response",
			"status": status,
			"incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
			"model": answer.get("model"),
			"output": output,
			"output_text": text,
			"usage": {"input_tokens": input_tokens, "output_tokens": output_tokens, "total_tokens": total},
			"metadata": metadata,
		}

	def _input_messages(self, raw_input: Any) -> list[dict]:
		if isinstance(raw_input, str):
			return [{"role": "user", "content": raw_input}]
		if not isinstance(raw_input, list) or not raw_input:
			raise Denied(400, "invalid_request")
		return [self._input_message(input_entry) for input_entry in raw_input]

	def _input_message(self, input_entry: Any) -> dict:
		if not isinstance(input_entry, Mapping):
			raise Denied(400, "invalid_request")
		item_type = input_entry.get("type", "message")
		if item_type == "function_call":
			# A replayed call of an unlisted or record-changing tool is refused too.
			name = input_entry.get("name")
			if not isinstance(name, str):
				raise Denied(400, "invalid_request")
			if self._read_only and not is_read_tool(name, allowed_tools=self._allowed_tools):
				raise Denied(403, READ_ONLY_CODE)
			return {"role": "assistant", "content": f"Called tool {name} with {input_entry.get('arguments', '{}')}"}
		if item_type == "function_call_output":
			output = input_entry.get("output")
			if not isinstance(output, str):
				raise Denied(400, "invalid_request")
			return {"role": "user", "content": f"Tool result {input_entry.get('call_id', '')}: {output}"}
		role = ROLE_MAP.get(input_entry.get("role"))
		if item_type != "message" or role is None:
			raise Denied(400, "invalid_request")
		return {"role": role, "content": self._text(input_entry.get("content"))}

	@staticmethod
	def _text(content: Any) -> str:
		if isinstance(content, str):
			return content
		if not isinstance(content, list) or not content:
			raise Denied(400, "invalid_request")
		parts = []
		for part in content:
			if not isinstance(part, Mapping) or part.get("type") not in TEXT_PART_TYPES:
				raise Denied(400, "invalid_request")
			if not isinstance(part.get("text"), str):
				raise Denied(400, "invalid_request")
			parts.append(part["text"])
		return "\n".join(parts)

	def _check_tool_choice(self, tool_choice: Any, offered_names: set[str]) -> None:
		if tool_choice is None:
			return
		if isinstance(tool_choice, str):
			if tool_choice not in TOOL_CHOICE_MODES:
				raise Denied(400, "invalid_request")
			return
		if not isinstance(tool_choice, Mapping):
			raise Denied(400, "invalid_request")
		choice_type = tool_choice.get("type")
		choice_name = tool_choice.get("name")
		if choice_type != "function" or not isinstance(choice_name, str):
			if self._read_only and isinstance(choice_type, str) and choice_type != "function":
				raise Denied(403, READ_ONLY_CODE)
			raise Denied(400, "invalid_request")
		if self._read_only and (
			not is_read_tool(choice_name, allowed_tools=self._allowed_tools)
			or choice_name not in offered_names
		):
			raise Denied(403, READ_ONLY_CODE)

	def _is_read_only_tool_definition(self, tool: Mapping[str, Any]) -> bool:
		if not is_read_tool(tool["name"], allowed_tools=self._allowed_tools):
			return False
		if "read_only" in tool and tool["read_only"] is not True:
			return False
		if "kind" in tool and tool["kind"] != "read":
			return False
		if "destructive" in tool and tool["destructive"] is not False:
			return False
		annotations = tool.get("annotations")
		if isinstance(annotations, Mapping):
			if "readOnlyHint" in annotations and annotations["readOnlyHint"] is not True:
				return False
			if "destructiveHint" in annotations and annotations["destructiveHint"] is not False:
				return False
		return True

	def _gateway_tool(self, tool: Any) -> dict:
		if not isinstance(tool, Mapping) or tool.get("type") != "function" or not isinstance(tool.get("name"), str):
			raise Denied(400, "invalid_request")
		annotations = tool.get("annotations")
		if annotations is not None and not isinstance(annotations, Mapping):
			raise Denied(400, "invalid_request")
		if self._read_only and not self._is_read_only_tool_definition(tool):
			raise Denied(403, READ_ONLY_CODE)
		gateway_tool = {"name": tool["name"], "parameters": tool.get("parameters") or {"type": "object"}}
		if isinstance(tool.get("description"), str):
			gateway_tool["description"] = tool["description"]
		return gateway_tool
