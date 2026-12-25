# SPDX-License-Identifier: MIT
"""Return declarative controls, never record values or executable model output."""
import sys

from platform_core.sdk import schema

# Model gateway error codes that mean no answer came from the model.
UNREACHABLE_GATEWAY_CODES = frozenset({"timeout", "connect_failed", "endpoint_unavailable", "not_sent"})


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


def components(doc, response: list[dict] | None = None) -> list[dict]:
	"""Pass None on provider timeout. Malformed results are errors, not a fallback."""
	fields = {node["field"]: node for node in schema(doc)}
	if response is None:
		return [dict(node, type="field", mode="manual") for node in fields.values()]
	if not isinstance(response, list):
		raise ValueError("Expected a component list")
	components = []
	seen = set()
	for component in response:
		if (
			not isinstance(component, dict)
			or set(component) != {"field", "type"}
			or component["type"] not in {"text", "select"}
		):
			raise ValueError("Unsupported component")
		name = component["field"]
		if not isinstance(name, str) or name in seen:
			raise ValueError("Invalid field")
		if name not in fields or fields[name]["mode"] != "suggest":
			raise PermissionError("Field unavailable")
		expected_type = "select" if "choices" in fields[name] else "text"
		if component["type"] != expected_type:
			raise ValueError("Unsupported component")
		seen.add(name)
		components.append(dict(fields[name], type=expected_type))
	return components


def generate(doc, provider) -> list[dict]:
	"""Send only permitted field names. The adapter enforces the timeout.

	When the model cannot be reached, the base schema comes back with suggestions off.
	"""
	names = tuple(node["field"] for node in schema(doc) if node["mode"] == "suggest")
	if not names:
		return components(doc)
	try:
		response = provider(names)
	except Exception as error:
		if not _model_unreachable(error):
			raise
		return components(doc)
	# Recheck access after the provider call, including after a timeout.
	return components(doc, response)
