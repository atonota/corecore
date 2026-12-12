"""Validate model input and apply the tenant's outbound data policy."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import frappe

from platform_core.privacy.masking import (
	is_personal_field,
	is_secret_fieldname,
	mask_content,
	mask_text,
	safe_structural_text,
)

MAX_BYTES = 256 * 1024
MAX_OUTPUT = 16_384
MANAGERS = {"PLT AI Manager", "System Manager"}
ROLES = {"user", "assistant", "system"}
TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")


LITERAL_KEYWORDS = frozenset({"default", "examples", "enum", "const"})
SCHEMA_TYPES = frozenset({"null", "boolean", "object", "array", "number", "integer", "string"})
MAP_PATTERN = re.compile(r"\^?(?:count_)?(?:\[a-z\]|\[A-Z\]|\[0-9\]|\.)(?:[+*])?\$?")
# A named nonpersonal child of a runtime map can have numeric bounds. Its map
# ancestry still requires the existing restrictions on literals and references.
NAMED_MAP_PROPERTY = object()
VALUE_BOUNDS = frozenset({
	"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
})
STRUCTURAL_LIMITS = frozenset({
	"minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties",
	"minContains", "maxContains",
})


def _enum_key(member):
	"""Match JSON equality, including unordered objects and booleans distinct from numbers."""
	if isinstance(member, dict):
		return frozenset((key, _enum_key(entry)) for key, entry in member.items())
	if isinstance(member, list):
		return tuple(_enum_key(entry) for entry in member)
	if isinstance(member, bool):
		return (bool, member)
	return member


def _unique_enum(members):
	seen = set()
	unique_members = []
	for member in members:
		key = _enum_key(member)
		if key not in seen:
			seen.add(key)
			unique_members.append(member)
	return unique_members


def _structural_name(name):
	if not isinstance(name, str) or not safe_structural_text(name):
		raise Denied(403, "data_policy_denied")
	return name


def _property_names(names):
	if not isinstance(names, list):
		raise Denied(400, "invalid_request")
	for name in names:
		_structural_name(name)
	if len(names) != len(set(names)):
		raise Denied(400, "invalid_request")
	return names


def _checked_number(number):
	text = format(number, "f") if type(number) is float else str(number)
	if mask_text(text) != text:
		raise Denied(403, "data_policy_denied")
	return number


def _mask_literal(literal, personal):
	if personal is None or personal is NAMED_MAP_PROPERTY:
		# A map key is chosen at runtime and can name a personal field.
		raise Denied(403, "data_policy_denied")
	return mask_content(literal, personal=personal)


def _mask_schema(schema, personal=False):
	if isinstance(schema, bool):
		return schema
	if not isinstance(schema, dict):
		raise Denied(400, "invalid_request")
	return {
		_structural_name(keyword): _schema_keyword(keyword, constraint, personal)
		for keyword, constraint in schema.items()
	}


def _schema_keyword(keyword, constraint, personal):
	if keyword in LITERAL_KEYWORDS:
		if keyword in {"enum", "examples"}:
			if not isinstance(constraint, list):
				raise Denied(400, "invalid_request")
			members = [_mask_literal(member, personal) for member in constraint]
			return _unique_enum(members) if keyword == "enum" else members
		return _mask_literal(constraint, personal)
	if keyword in {"properties", "$defs", "definitions", "patternProperties"}:
		if not isinstance(constraint, dict):
			raise Denied(400, "invalid_request")
		children = {}
		for name, child in constraint.items():
			_structural_name(name)
			child_class = personal
			if keyword == "properties":
				if is_personal_field(name) or is_secret_fieldname(name):
					child_class = True
				elif personal is None:
					child_class = NAMED_MAP_PROPERTY
			if keyword == "patternProperties":
				if not MAP_PATTERN.fullmatch(name):
					raise Denied(403, "data_policy_denied")
				child_class = None
			children[name] = _mask_schema(child, child_class)
		return children
	if keyword in {"dependentRequired", "dependentSchemas", "dependencies"}:
		if not isinstance(constraint, dict):
			raise Denied(400, "invalid_request")
		dependencies = {}
		for name, child in constraint.items():
			_structural_name(name)
			if keyword == "dependentRequired" or (keyword == "dependencies" and isinstance(child, list)):
				dependencies[name] = _property_names(child)
			else:
				dependencies[name] = _mask_schema(child, personal)
		return dependencies
	if keyword == "required":
		return _property_names(constraint)
	if keyword in {"additionalProperties", "unevaluatedProperties", "propertyNames"}:
		return _mask_schema(constraint, None)
	if keyword in {"allOf", "anyOf", "oneOf", "prefixItems"} or (
		keyword == "items" and isinstance(constraint, list)
	):
		if not isinstance(constraint, list):
			raise Denied(400, "invalid_request")
		return [_mask_schema(child, personal) for child in constraint]
	if keyword in {"items", "contains", "additionalItems", "unevaluatedItems", "if", "then", "else", "not"}:
		return _mask_schema(constraint, personal)
	if keyword == "type":
		types = constraint if isinstance(constraint, list) else [constraint]
		if types and all(isinstance(name, str) and name in SCHEMA_TYPES for name in types):
			return constraint
	elif keyword in VALUE_BOUNDS and type(constraint) in (int, float):
		if personal is not False and personal is not NAMED_MAP_PROPERTY:
			raise Denied(403, "data_policy_denied")
		return _checked_number(constraint)
	elif keyword in STRUCTURAL_LIMITS and type(constraint) in (int, float):
		return _checked_number(constraint)
	elif keyword in {"readOnly", "writeOnly", "deprecated", "uniqueItems"} and isinstance(constraint, bool):
		return constraint
	elif personal is False and isinstance(constraint, str):
		if keyword in {"description", "title", "$comment"}:
			return mask_content(constraint)
		if keyword in {"pattern", "format", "$ref", "$dynamicRef", "$recursiveRef", "$schema", "$id", "$anchor"}:
			return _structural_name(constraint)
	raise Denied(403, "data_policy_denied")


class Denied(Exception):
	def __init__(self, status, code):
		super().__init__(code)
		self.status = status
		self.code = code


@dataclass(frozen=True)
class Request:
	messages: list
	tools: list
	schema: dict | None
	limit: int

	def masked(self):
		return Request(
			[{**message, "content": mask_content(message["content"])} for message in self.messages],
			[
				{
					**tool,
					"name": _structural_name(tool["name"]),
					**({"description": mask_content(tool["description"])} if "description" in tool else {}),
					"parameters": _mask_schema(tool["parameters"]),
				}
				for tool in self.tools
			],
			_mask_schema(self.schema) if self.schema is not None else None,
			self.limit,
		)


def parse(messages, tools, schema, limit):
	tools = [] if tools is None else tools
	if not (
		type(limit) is int
		and 1 <= limit <= MAX_OUTPUT
		and isinstance(messages, list)
		and 1 <= len(messages) <= 128
		and isinstance(tools, list)
		and len(tools) <= 12
		and (schema is None or isinstance(schema, dict))
	):
		raise Denied(400, "invalid_request")
	for message in messages:
		if (
			not isinstance(message, dict)
			or set(message) != {"role", "content"}
			or not isinstance(message["role"], str)
			or message["role"] not in ROLES
			or not isinstance(message["content"], str)
		):
			raise Denied(400, "invalid_request")
	for tool in tools:
		if (
			not isinstance(tool, dict)
			or set(tool) - {"name", "description", "parameters"}
			or not isinstance(tool.get("name"), str)
			or not TOOL_NAME.fullmatch(tool["name"])
			or not isinstance(tool.get("description", ""), str)
			or not isinstance(tool.get("parameters"), dict)
		):
			raise Denied(400, "invalid_request")
	try:
		body = json.dumps([messages, tools, schema], allow_nan=False, ensure_ascii=False).encode()
	except (TypeError, ValueError, RecursionError):
		raise Denied(400, "invalid_request") from None
	if len(body) > MAX_BYTES:
		raise Denied(400, "invalid_request")
	return Request(messages, tools, schema, limit)


def require_user(*, managers_only=False):
	user = frappe.session.user
	if user in (None, "", "Guest") or not frappe.db.get_value("User", user, "enabled"):
		raise Denied(401, "authentication_required")
	if managers_only and MANAGERS.isdisjoint(frappe.get_roles()):
		raise frappe.PermissionError


def require_session(*, allow_api_key=False):
	"""Require a real cookie session at the HTTP boundary."""
	require_user()
	request = getattr(frappe.local, "request", None)
	sid = request.cookies.get("sid") if request is not None else None
	auth = frappe.get_request_header("Authorization") or ""
	if sid and sid != "Guest" and sid == frappe.session.sid and not auth:
		return
	if (
		allow_api_key
		and sid in (None, "", "Guest")
		and auth.partition(" ")[0].lower() in {"token", "basic"}
		and frappe.session.sid == frappe.session.user
		and not frappe.get_request_header("Frappe-Authorization-Source")
	):
		return
	raise Denied(401, "authentication_required")


def require_route(route):
	roles = set(frappe.get_roles())
	if not route.enabled or (MANAGERS.isdisjoint(roles) and route.required_role not in roles):
		raise frappe.PermissionError


def connection_policy(base, oauth_url):
	"""Return the connection kind and the separate model and OAuth IP pins."""
	endpoints = frappe.conf.get("model_gateway_endpoints") or {}
	if not isinstance(endpoints, dict):
		raise Denied(503, "endpoint_unavailable")

	def entry(url):
		if not isinstance(url, str):
			raise Denied(503, "endpoint_unavailable")
		try:
			scheme = urlsplit(url).scheme
		except ValueError:
			raise Denied(503, "endpoint_unavailable") from None
		setting = endpoints.get(url)
		if setting == "external" or (isinstance(setting, dict) and setting.get("kind") == "external"):
			if scheme == "https":
				return "external", ()
		elif isinstance(setting, dict) and setting.get("kind") == "local":
			addresses = setting.get("addresses")
			if (
				isinstance(addresses, list)
				and addresses
				and all(isinstance(address, str) for address in addresses)
				and scheme in {"http", "https"}
			):
				return "local", tuple(addresses)
		raise Denied(503, "endpoint_unavailable")

	kind, addresses = entry(base)
	if not oauth_url:
		return kind, addresses, ()
	oauth_kind, oauth_addresses = entry(oauth_url)
	if oauth_kind != kind:
		raise Denied(503, "endpoint_unavailable")
	return kind, addresses, oauth_addresses


def outbound(base, oauth_url, route, request):
	"""Use deployment-approved destinations and mask all external requests."""
	kind = connection_policy(base, oauth_url)[0]
	if kind == "local":
		return request
	if route is not None and route.data_policy != "masked":
		raise Denied(403, "data_policy_denied")
	return request.masked()
