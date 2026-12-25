# SPDX-License-Identifier: MIT
"""Return declarative controls, never record values or executable model output."""
from platform_core.sdk import schema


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
	"""Send only permitted field names. The adapter enforces the timeout."""
	names = tuple(node["field"] for node in schema(doc) if node["mode"] == "suggest")
	if not names:
		return components(doc)
	try:
		response = provider(names)
	except TimeoutError:
		return components(doc)
	# Recheck access after the provider call, including after a timeout.
	return components(doc, response)
