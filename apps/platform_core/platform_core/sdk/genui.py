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
	result = []
	seen = set()
	for item in response:
		if not isinstance(item, dict) or set(item) != {"field", "type"} or item["type"] != "text":
			raise ValueError("Unsupported component")
		name = item["field"]
		if not isinstance(name, str) or name in seen:
			raise ValueError("Invalid field")
		if name not in fields or fields[name]["mode"] != "suggest":
			raise PermissionError("Field unavailable")
		seen.add(name)
		result.append(dict(fields[name], type="text"))
	return result
