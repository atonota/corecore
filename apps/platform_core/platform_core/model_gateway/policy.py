"""Validate model input and apply the tenant's outbound data policy."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import frappe

from platform_core.model_gateway.trace_storage import connect_agent_database, trace_url
from platform_core.privacy.masking import is_personal_field, mask_text, mask_value

MAX_BYTES = 256 * 1024
MAX_OUTPUT = 16_384
MANAGERS = {"PLT AI Manager", "System Manager"}
ROLES = {"user", "assistant", "system"}
TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")


SCHEMA_VALUES = frozenset({"default", "example", "examples", "enum", "const"})
SCHEMA_TYPES = frozenset({"null", "boolean", "object", "array", "number", "integer", "string"})
NUMERIC_CONSTRAINTS = frozenset(
	{"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength"}
)


def _has_schema_reference(schema_node):
	if isinstance(schema_node, dict):
		return any(
			key in {"$ref", "$dynamicRef", "$recursiveRef"} or _has_schema_reference(child_node)
			for key, child_node in schema_node.items()
		)
	if isinstance(schema_node, list):
		return any(_has_schema_reference(child_node) for child_node in schema_node)
	return False


def _enum_key(value):
	"""Match JSON equality, including unordered objects and booleans distinct from numbers."""
	if isinstance(value, dict):
		return frozenset((key, _enum_key(entry)) for key, entry in value.items())
	if isinstance(value, list):
		return tuple(_enum_key(entry) for entry in value)
	if isinstance(value, bool):
		return (bool, value)
	return value


def _unique_enum(members):
	seen = set()
	result = []
	for member in members:
		key = _enum_key(member)
		if key not in seen:
			seen.add(key)
			result.append(member)
	return result


def _personal_schema(definition):
	if isinstance(definition, bool):
		return definition
	if not isinstance(definition, dict):
		raise Denied(400, "invalid_request")
	# Dropping a reference would still send the unmasked definition elsewhere in the schema.
	if _has_schema_reference(definition):
		raise Denied(403, "data_policy_denied")
	# Constraints can encode arbitrary personal literals, including in regexes and keys.
	safe = {}
	for key, entry in definition.items():
		if key == "type":
			types = entry if isinstance(entry, list) else [entry]
			if not all(isinstance(type_name, str) and type_name in SCHEMA_TYPES for type_name in types):
				raise Denied(400, "invalid_request")
			safe[key] = entry
		elif key == "enum" and isinstance(entry, list):
			safe[key] = _unique_enum(mask_value(member) for member in entry)
		elif key == "examples" and isinstance(entry, list):
			safe[key] = [mask_value(example) for example in entry]
		elif key in SCHEMA_VALUES or key in {"description", "title", "$comment"}:
			safe[key] = mask_value(entry)
	return safe


def _primitive_constraint(schema):
	if not isinstance(schema, dict) or "type" not in schema:
		return False
	if any(
		key not in NUMERIC_CONSTRAINTS or type(value) not in (int, float)
		for key, value in schema.items()
		if key != "type"
	):
		return False
	types = schema["type"]
	types = types if isinstance(types, list) else [types]
	return bool(types) and all(
		isinstance(type_name, str) and type_name in SCHEMA_TYPES - {"object", "array"} for type_name in types
	)


def _mask_entry(key, entry, context):
	if context in {"dependentRequired", "dependentSchemas", "dependencies"}:
		if isinstance(entry, list) and context != "dependentSchemas":
			if not all(isinstance(name, str) for name in entry) or len(entry) != len(set(entry)):
				raise Denied(400, "invalid_request")
			if any(mask_text(name) != name for name in entry):
				raise Denied(403, "data_policy_denied")
			return entry
		if context != "dependentRequired" and isinstance(entry, (bool, dict)):
			return _mask_metadata(entry)
		raise Denied(400, "invalid_request")
	if context == "properties":
		return _personal_schema(entry) if is_personal_field(key) else _mask_metadata(entry)
	if is_personal_field(key):
		return mask_value(entry)
	if context != "literal" and key == "enum" and isinstance(entry, list):
		return _unique_enum(_mask_metadata(member, context="literal") for member in entry)
	if context == "literal" or key in SCHEMA_VALUES:
		return _mask_metadata(entry, context="literal")
	if key in {"dependentRequired", "dependentSchemas", "dependencies"} and not isinstance(entry, dict):
		raise Denied(400, "invalid_request")
	# A sibling schema can declare personal properties matched by these constraints.
	if (
		key in {"patternProperties", "additionalProperties", "unevaluatedProperties"}
		and isinstance(entry, dict)
		and entry
	):
		if key == "patternProperties":
			# Accept structural key patterns. Arbitrary literal prefixes can carry personal data.
			for pattern, constraint in entry.items():
				if not (
					isinstance(pattern, str)
					and re.fullmatch(r"\^?(?:count_)?(?:\[a-z\]|\[A-Z\]|\[0-9\]|\.)(?:[+*])?\$?", pattern)
					and _primitive_constraint(constraint)
				):
					raise Denied(403, "data_policy_denied")
		elif not _primitive_constraint(entry):
			raise Denied(403, "data_policy_denied")
	return _mask_metadata(entry, context=key)


def _mask_metadata(metadata, *, context=None):
	if isinstance(metadata, dict):
		if any(not isinstance(key, str) or mask_text(key) != key for key in metadata):
			raise Denied(403, "data_policy_denied")
		return {key: _mask_entry(key, entry, context) for key, entry in metadata.items()}
	if isinstance(metadata, list):
		return [_mask_metadata(entry, context=context) for entry in metadata]
	if isinstance(metadata, str):
		return mask_text(metadata)
	if type(metadata) in (int, float):
		text = format(metadata, "f") if type(metadata) is float else str(metadata)
		if mask_text(text) != text:
			raise Denied(403, "data_policy_denied")
	return metadata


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
			[{**message, "content": mask_text(message["content"])} for message in self.messages],
			_mask_metadata(self.tools),
			_mask_metadata(self.schema),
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


def _team_key():
	# The site configuration binds the tenant to its Press team's Keycloak organization.
	organization = frappe.conf.get("keycloak_organization_id")
	if organization:
		return f"ai-team:{organization}:disabled"
	return None


def seed_team_decision():
	key = _team_key()
	if key is None:
		return
	try:
		url = trace_url()
		if not url:
			return
		local = frappe.db.get_single_value("PLT AI Team Settings", "disable_ai")
		decision = "0" if local in (None, 0, "0") else "1"
		with connect_agent_database(url) as database:
			database.set(key, decision, nx=True)
	except Exception:
		raise RuntimeError("Could not initialize the shared AI team setting") from None


def shared_team_setting():
	key = _team_key()
	if key is None:
		return None
	try:
		url = trace_url()
		if not url:
			return True
		with connect_agent_database(url) as database:
			return database.get(key) != "0"
	except Exception:
		# Only an explicit enable decision from the team authority permits a call.
		return True


def update_team_decision(token, action, *, previous=None):
	key = _team_key()
	if key is None:
		return

	def apply(transaction):
		stored = transaction.get(key)
		# Pending saves keep the last committed decision followed by reservation tokens.
		history = json.loads(stored) if stored and stored.startswith("[") else [stored]
		if action == "reserve":
			# The tenant settings lock excludes another live save on this site.
			# Keep the committed receipt for replay and drop only its site's orphans.
			_, scoped, site = token.partition(":")
			if scoped:
				pending = []
				for reservation in history[1:]:
					identifier = reservation[0] if isinstance(reservation, list) else reservation
					if identifier == previous or identifier.partition(":")[1:] != (":", site):
						pending.append(reservation)
				history[1:] = pending
			history.append(token)
		elif token not in history[1:] and [token] not in history[1:]:
			return
		else:
			# A wrapped reservation predates a committed disable. Its enable is stale,
			# but it must still hold access closed until its own transaction resolves.
			stale_enable = [token] in history[1:]
			index = history.index([token] if stale_enable else token, 1)
			if action == "1":
				history[0] = action
				for earlier in range(1, index):
					if isinstance(history[earlier], str):
						history[earlier] = [history[earlier]]
			elif action == "0" and not stale_enable:
				history[0] = action
			history.pop(index)
		transaction.multi()
		if len(history) > 1:
			transaction.set(key, json.dumps(history))
		elif history[0] is None:
			transaction.delete(key)
		else:
			transaction.set(key, history[0])

	try:
		url = trace_url()
		if url:
			with connect_agent_database(url) as database:
				database.transaction(apply, key)
				return
	except Exception:
		# Connection details may contain credentials.
		raise Denied(503, "endpoint_unavailable") from None
	raise Denied(503, "endpoint_unavailable")


def team_ai_disabled():
	shared = shared_team_setting()
	if shared is not None:
		return shared
	return frappe.db.get_single_value("PLT AI Team Settings", "disable_ai") == 1


def require_team_ai():
	if team_ai_disabled():
		raise Denied(403, "data_policy_denied")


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
