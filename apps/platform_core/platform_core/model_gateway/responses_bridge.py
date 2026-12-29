# SPDX-License-Identifier: MIT
"""Translate Responses-format requests to the model gateway and back (CC-P377).

A separately installed app that speaks only the Responses format reaches a model through
this translator. The gateway `complete` call does the real work, so every call is checked,
masked and written to `PLT AI Usage Log` like any other gateway call.

In read-only mode the translator refuses a request that offers a record-changing tool, before
the model is called. It also refuses an answer in which the model calls such a tool.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

from platform_core.model_gateway.policy import Denied

READ_ONLY_CODE = "read_only_mode"
# Read-only mode allows a tool only when its name starts with one of these verbs.
# Every other tool, including an unknown verb, counts as a possible record change.
READ_VERBS = frozenset({"get", "list", "search", "read", "count", "find", "fetch", "lookup", "describe"})
REQUEST_KEYS = frozenset(
	{"model", "input", "instructions", "tools", "tool_choice", "max_output_tokens", "metadata", "store", "stream"}
)
ROLE_MAP = {"user": "user", "assistant": "assistant", "system": "system", "developer": "system"}
TEXT_PART_TYPES = frozenset({"input_text", "output_text", "text"})
DEFAULT_OUTPUT_LIMIT = 1024

Completer = Callable[..., Mapping[str, Any]]


def is_read_tool(tool_name: str) -> bool:
	"""Return true when the tool name starts with a read verb such as `get` or `list`."""
	first_word = re.split(r"[^0-9a-z]+", tool_name.casefold(), maxsplit=1)[0]
	return first_word in READ_VERBS


class ResponsesTranslator:
	"""Turn one Responses request into a gateway call and the gateway answer into a Responses object."""

	def __init__(self, completer: Completer, *, read_only: bool = True) -> None:
		self._completer = completer
		self._read_only = read_only

	def complete(self, route: str, body: Mapping[str, Any]) -> dict[str, Any]:
		"""Run the request on the gateway route and return the answer in the Responses format."""
		messages, tools, limit = self.to_gateway(body)
		answer = self._completer(route, messages, tools=tools or None, schema=None, limit=limit)
		return self.to_response(answer)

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
		limit = body.get("max_output_tokens", DEFAULT_OUTPUT_LIMIT)
		if type(limit) is not int:
			raise Denied(400, "invalid_request")
		return messages, tools, limit

	def to_response(self, answer: Mapping[str, Any]) -> dict[str, Any]:
		"""Return the Responses object of a gateway answer."""
		tool_calls = list(answer.get("tool_calls") or [])
		if self._read_only and any(not is_read_tool(str(call.get("name", ""))) for call in tool_calls):
			raise Denied(403, READ_ONLY_CODE)
		text = answer.get("text") or ""
		output: list[dict[str, Any]] = []
		if text:
			output.append(
				{
					"type": "message",
					"id": f"msg_{uuid4().hex}",
					"role": "assistant",
					"status": "completed",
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
			"status": "completed",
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
			# A replayed call of a record-changing tool is a change request too.
			name = input_entry.get("name")
			if not isinstance(name, str):
				raise Denied(400, "invalid_request")
			if self._read_only and not is_read_tool(name):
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

	def _gateway_tool(self, tool: Any) -> dict:
		if not isinstance(tool, Mapping) or tool.get("type") != "function" or not isinstance(tool.get("name"), str):
			raise Denied(400, "invalid_request")
		if self._read_only and not is_read_tool(tool["name"]):
			raise Denied(403, READ_ONLY_CODE)
		gateway_tool = {"name": tool["name"], "parameters": tool.get("parameters") or {"type": "object"}}
		if isinstance(tool.get("description"), str):
			gateway_tool["description"] = tool["description"]
		return gateway_tool
