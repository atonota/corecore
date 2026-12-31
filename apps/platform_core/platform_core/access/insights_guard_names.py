# SPDX-License-Identifier: MIT
"""Build check (CC-P434): every method an Insights guard overrides matches the pinned Insights source.

A guard whose method name Insights no longer has would never run, and one whose `@frappe.whitelist`
registration or HTTP method differs would close or open HTTP access by mistake. The trial image runs
this check right after it installs Insights, and the build stops on any mismatch:
	python -I apps/platform_core/platform_core/access/insights_guard_names.py apps
Only the standard library is used, so the check needs no site.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ADAPTER = "platform_core.access.insights_access"
DEFAULT_HTTP = ("GET", "POST", "PUT", "DELETE", "QUERY")
WHITELIST_NAMES = frozenset({"whitelist", "insights_whitelist"})


def _whitelist_spec(function: ast.FunctionDef) -> tuple[bool, tuple[str, ...]] | None:
	"""`(allow_guest, http_methods)` when `function` carries a whitelist decorator, else None."""
	for decorator in function.decorator_list:
		target = decorator.func if isinstance(decorator, ast.Call) else decorator
		name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
		if name not in WHITELIST_NAMES:
			continue
		if not isinstance(decorator, ast.Call):
			return (False, DEFAULT_HTTP)
		keywords = {kw.arg: kw.value for kw in decorator.keywords if kw.arg}
		guest_node = keywords.get("allow_guest", decorator.args[0] if decorator.args else ast.Constant(False))
		methods_node = keywords.get("methods", decorator.args[2] if len(decorator.args) > 2 else None)
		guest = bool(ast.literal_eval(guest_node))
		raw = None if methods_node is None else ast.literal_eval(methods_node)
		methods = DEFAULT_HTTP if not raw else ((raw,) if isinstance(raw, str) else tuple(raw))
		if "GET" in methods and "QUERY" not in methods:
			methods = (*methods, "QUERY")
		return (guest, methods)
	return None


def _class_methods(node: ast.ClassDef) -> dict[str, tuple[bool, tuple[str, ...]] | None]:
	"""The methods a class body defines or assigns, mapped to each one's whitelist spec."""
	methods: dict[str, tuple[bool, tuple[str, ...]] | None] = {}
	for statement in node.body:
		if isinstance(statement, ast.FunctionDef):
			methods[statement.name] = _whitelist_spec(statement)
		elif isinstance(statement, ast.Assign):
			for target in statement.targets:
				if isinstance(target, ast.Name):
					methods[target.id] = None
	return methods


def _classes(path: Path) -> dict[str, ast.ClassDef]:
	return {node.name: node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)}


def _guarded_specs(core: Path) -> dict[str, dict[str, tuple[bool, tuple[str, ...]] | None]]:
	tree = ast.parse((core / "hooks.py").read_text())
	mapping = next(
		ast.literal_eval(node.value)
		for node in tree.body
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "extend_doctype_class"
	)
	guards = _classes(core / "access/insights_access.py")
	specs: dict[str, dict[str, tuple[bool, tuple[str, ...]] | None]] = {}
	for doctype, entries in mapping.items():
		for entry in entries:
			module, _dot, name = entry.rpartition(".")
			if module == ADAPTER:
				specs[doctype] = {**_inherited(guards, name), **specs.get(doctype, {})}
	return specs


def guarded_methods(core: Path) -> dict[str, set[str]]:
	"""The methods each Insights document type gets from the guards of `extend_doctype_class`."""
	return {doctype: set(methods) for doctype, methods in _guarded_specs(core).items()}


def _inherited(
	classes: dict[str, ast.ClassDef], name: str
) -> dict[str, tuple[bool, tuple[str, ...]] | None]:
	"""The methods of `name` and of its bases defined in the same file, derived overriding base."""
	node = classes.get(name)
	if node is None:
		return {}
	methods: dict[str, tuple[bool, tuple[str, ...]] | None] = {}
	for base in reversed(node.bases):
		if isinstance(base, ast.Name):
			methods.update(_inherited(classes, base.id))
	methods.update(_class_methods(node))
	return methods


def missing_methods(apps: Path) -> list[str]:
	"""Every guarded method the pinned Insights class lacks or exposes differently over HTTP."""
	guards = _guarded_specs(apps / "platform_core/platform_core")
	if not guards:
		return ["no Insights guard found in hooks.py"]
	missing = []
	for doctype, methods in sorted(guards.items()):
		scrubbed = doctype.lower().replace(" ", "_")
		path = apps / "insights/insights/insights/doctype" / scrubbed / f"{scrubbed}.py"
		if not path.is_file():
			missing.append(f"{doctype}: {path} is missing")
			continue
		found = _inherited(_classes(path), doctype.replace(" ", ""))
		for method, spec in sorted(methods.items()):
			if method not in found:
				missing.append(f"{doctype}.{method}")
			elif found[method] != spec:
				missing.append(f"{doctype}.{method} whitelist")
	return missing


def main(argv: list[str]) -> int:
	missing = missing_methods(Path(argv[1]) if len(argv) > 1 else Path("apps"))
	for line in missing:
		print(f"Insights guard target not found: {line}", file=sys.stderr)
	return 1 if missing else 0


if __name__ == "__main__":
	sys.exit(main(sys.argv))
