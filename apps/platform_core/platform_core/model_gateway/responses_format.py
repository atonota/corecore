# SPDX-License-Identifier: MIT
"""Translate the Responses request format to the gateway's request and back (CC-P372).

Agent tools such as Flow speak a provider format and only let the site set a base address.
This module reads one such format, Responses, and writes the gateway's own request.
The gateway then applies the same route access, quota, cost, masking and usage log rules.
The module has no Frappe or network dependency. The HTTP layer calls it.

The gateway keeps no conversation state. A request that names an earlier response is refused.
Tool calls and tool results of the conversation travel as plain text, because the gateway
request carries only text, image and audio parts. The caller still runs each tool itself.
"""

import json
from dataclasses import dataclass
from time import time
from uuid import uuid4

from platform_core.model_gateway.policy import Denied

DEFAULT_LIMIT = 1024
# Flow's built-in assistant offers 25 tools. Other gateway calls keep policy.MAX_TOOLS.
MAX_TOOLS = 64
TEXT_PART_TYPES = frozenset({"input_text", "output_text", "text"})
MESSAGE_ROLES = {"user": "user", "assistant": "assistant", "system": "system", "developer": "system"}
IMAGE_PREFIX = "data:"
# Stream events follow the order a Responses client expects. All text arrives in one delta.
STREAM_MEDIA_TYPE = "text/event-stream"
ERROR_TYPES = {
	400: "invalid_request_error",
	401: "authentication_error",
	403: "permission_error",
	404: "not_found_error",
	409: "conflict_error",
	413: "invalid_request_error",
	429: "rate_limit_error",
}
# A spent quota is a billing state, not a short wait. Clients show it as such.
QUOTA_CODES = frozenset({"quota_exceeded", "spending_limit_exceeded"})


@dataclass(frozen=True)
class GatewayCall:
	"""The gateway request read from one Responses request. It holds no credential."""

	route: str
	messages: list
	tools: list
	schema: dict | None
	limit: int
	stream: bool


def _invalid():
	return Denied(400, "invalid_request")


def _part_text(part):
	if isinstance(part, str):
		return part
	if isinstance(part, dict) and part.get("type") in TEXT_PART_TYPES and isinstance(part.get("text"), str):
		return part["text"]
	raise _invalid()


def _image_part(part):
	"""Read an inline data address. The gateway never fetches an image from a remote address."""
	url = part.get("image_url")
	if not isinstance(url, str) or not url.startswith(IMAGE_PREFIX):
		raise _invalid()
	header, separator, encoded = url[len(IMAGE_PREFIX) :].partition(",")
	media_type, _semicolon, encoding = header.partition(";")
	if not separator or encoding != "base64":
		raise _invalid()
	return {"type": "image", "media_type": media_type, "data": encoded}


def _content(content, role):
	"""Return plain text, or a part list when the user sends an image."""
	if isinstance(content, str):
		return content
	if not isinstance(content, list) or not content:
		raise _invalid()
	if not any(isinstance(part, dict) and part.get("type") == "input_image" for part in content):
		return "\n\n".join(_part_text(part) for part in content)
	if role != "user":
		raise _invalid()
	return [
		_image_part(part)
		if isinstance(part, dict) and part.get("type") == "input_image"
		else {"type": "text", "text": _part_text(part)}
		for part in content
	]


def _tool_output(output):
	if isinstance(output, str):
		return output
	if isinstance(output, list) and output:
		return "\n\n".join(_part_text(part) for part in output)
	raise _invalid()


def _input_message(entry):
	kind = entry.get("type", "message")
	if kind == "message":
		role = MESSAGE_ROLES.get(entry.get("role"))
		if role is None:
			raise _invalid()
		return {"role": role, "content": _content(entry.get("content"), role)}
	if kind == "function_call":
		call_id, name, arguments = entry.get("call_id"), entry.get("name"), entry.get("arguments")
		if not all(isinstance(field, str) for field in (call_id, name, arguments)):
			raise _invalid()
		return {"role": "assistant", "content": f"Tool call {call_id}: {name} {arguments}"}
	if kind == "function_call_output":
		call_id = entry.get("call_id")
		if not isinstance(call_id, str):
			raise _invalid()
		return {"role": "user", "content": f"Tool result {call_id}: {_tool_output(entry.get('output'))}"}
	if kind == "reasoning":
		# Reasoning summaries belong to the provider that wrote them. They are not sent again.
		return None
	raise _invalid()


def _messages(instructions, items):
	messages = []
	if instructions is not None:
		if not isinstance(instructions, str):
			raise _invalid()
		messages.append({"role": "system", "content": instructions})
	if isinstance(items, str):
		items = [{"role": "user", "content": items}]
	if not isinstance(items, list) or not items:
		raise _invalid()
	for entry in items:
		if not isinstance(entry, dict):
			raise _invalid()
		message = _input_message(entry)
		if message is not None:
			messages.append(message)
	return messages


def _tools(tools, tool_choice):
	if tools is None or tool_choice == "none":
		return []
	if not isinstance(tools, list):
		raise _invalid()
	offered = []
	for tool in tools:
		# Only function tools are translated. Provider-hosted tools would bypass the caller's checks.
		if not isinstance(tool, dict) or tool.get("type") != "function":
			raise Denied(400, "unsupported_tool")
		entry = {"name": tool.get("name"), "parameters": tool.get("parameters") or {"type": "object"}}
		if tool.get("description") is not None:
			entry["description"] = tool["description"]
		offered.append(entry)
	return offered


def _schema(text):
	if text is None:
		return None
	if not isinstance(text, dict):
		raise _invalid()
	output_format = text.get("format")
	if output_format is None or output_format == {"type": "text"}:
		return None
	if not isinstance(output_format, dict):
		raise _invalid()
	if output_format.get("type") == "json_object":
		return {"type": "object"}
	if output_format.get("type") == "json_schema" and isinstance(output_format.get("schema"), dict):
		return output_format["schema"]
	raise _invalid()


def read_request(body):
	"""Return the gateway call of a Responses request body, or raise Denied(400)."""
	if not isinstance(body, dict):
		raise _invalid()
	route = body.get("model")
	if not isinstance(route, str) or not route:
		raise _invalid()
	if body.get("previous_response_id") is not None:
		# The gateway stores no answers, so it cannot continue an earlier response.
		raise Denied(400, "previous_response_not_supported")
	limit = body.get("max_output_tokens")
	limit = DEFAULT_LIMIT if limit is None else limit
	stream = body.get("stream", False)
	if type(limit) is not int or type(stream) is not bool:
		raise _invalid()
	return GatewayCall(
		route,
		_messages(body.get("instructions"), body.get("input")),
		_tools(body.get("tools"), body.get("tool_choice")),
		_schema(body.get("text")),
		limit,
		stream,
	)


def _usage(usage):
	tokens_in = (usage or {}).get("input")
	tokens_out = (usage or {}).get("output")
	if tokens_in is None or tokens_out is None:
		# The provider did not count. The gateway does not guess, so the field stays empty.
		return None
	return {
		"input_tokens": tokens_in,
		"input_tokens_details": {"cached_tokens": 0},
		"output_tokens": tokens_out,
		"output_tokens_details": {"reasoning_tokens": 0},
		"total_tokens": tokens_in + tokens_out,
	}


def _metadata(answer):
	metadata = {"ai_generated": "true", "disclosure_key": answer.get("disclosure_key", "ai_generated")}
	if answer.get("disclosure_text"):
		metadata["disclosure_text"] = answer["disclosure_text"]
	return metadata


def write_response(call, answer):
	"""Return the Responses object of one gateway answer.

	An answer that the provider cut at the output limit is incomplete, as in the Responses format.
	"""
	status = "incomplete" if answer.get("truncated") is True else "completed"
	output = []
	text = answer.get("text") or ""
	if text:
		output.append(
			{
				"type": "message",
				"id": "msg_" + uuid4().hex,
				"status": status,
				"role": "assistant",
				"content": [{"type": "output_text", "text": text, "annotations": []}],
			}
		)
	for tool_call in answer.get("tool_calls") or []:
		output.append(
			{
				"type": "function_call",
				"id": "fc_" + uuid4().hex,
				"call_id": tool_call["id"],
				"name": tool_call["name"],
				"arguments": json.dumps(tool_call["arguments"], ensure_ascii=False),
				"status": "completed",
			}
		)
	return {
		"id": "resp_" + uuid4().hex,
		"object": "response",
		"created_at": int(time()),
		"status": status,
		"model": call.route,
		"output": output,
		"output_text": text,
		"usage": _usage(answer.get("usage")),
		"error": None,
		"incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
		"max_output_tokens": call.limit,
		"metadata": _metadata(answer),
	}


def _event(events, kind, **fields):
	events.append({"type": kind, "sequence_number": len(events), **fields})


def stream_events(response):
	"""Return the stream events of a finished Responses object, in client order."""
	events = []
	_event(events, "response.created", response={**response, "status": "in_progress", "output": []})
	for index, output_item in enumerate(response["output"]):
		if output_item["type"] == "message":
			_event(
				events, "response.output_item.added", output_index=index, item={**output_item, "content": []}
			)
			part = output_item["content"][0]
			common = {"item_id": output_item["id"], "output_index": index, "content_index": 0}
			_event(events, "response.content_part.added", part={**part, "text": ""}, **common)
			_event(events, "response.output_text.delta", delta=part["text"], **common)
			_event(events, "response.output_text.done", text=part["text"], **common)
			_event(events, "response.content_part.done", part=part, **common)
		else:
			_event(
				events,
				"response.output_item.added",
				output_index=index,
				item={**output_item, "arguments": ""},
			)
			common = {"item_id": output_item["id"], "output_index": index}
			_event(events, "response.function_call_arguments.delta", delta=output_item["arguments"], **common)
			_event(
				events, "response.function_call_arguments.done", arguments=output_item["arguments"], **common
			)
		_event(events, "response.output_item.done", output_index=index, item=output_item)
	_event(events, f"response.{response['status']}", response=response)
	return events


def encode_stream(events):
	"""Encode stream events as server-sent events."""
	return "".join(
		f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events
	)


def error_body(status, code, message):
	"""Return the error object a Responses client reads. The code is the gateway's fixed code."""
	kind = "insufficient_quota" if code in QUOTA_CODES else ERROR_TYPES.get(status, "server_error")
	return {"error": {"message": message, "type": kind, "code": code, "param": None}}
