# SPDX-License-Identifier: MIT
"""Build check (CC-P434): every method an Insights guard overrides exists in the pinned Insights source.

A guard whose method name Insights no longer has would never run, and the guard would close nothing.
The trial image runs this check right after it installs Insights, and the build stops on a missing name:
	python -I apps/platform_core/platform_core/access/insights_guard_names.py apps
Only the standard library is used, so the check needs no site.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ADAPTER = "platform_core.access.insights_access"


def _class_names(node: ast.ClassDef) -> set[str]:
	"""The methods a class body defines or assigns."""
	names = set()
	for statement in node.body:
		if isinstance(statement, ast.FunctionDef):
			names.add(statement.name)
		elif isinstance(statement, ast.Assign):
			names.update(target.id for target in statement.targets if isinstance(target, ast.Name))
	return names


def _classes(path: Path) -> dict[str, ast.ClassDef]:
	return {node.name: node for node in ast.parse(path.read_text()).body if isinstance(node, ast.ClassDef)}


def guarded_methods(core: Path) -> dict[str, set[str]]:
	"""The methods each Insights document type gets from the guards of `extend_doctype_class`."""
	tree = ast.parse((core / "hooks.py").read_text())
	mapping = next(
		ast.literal_eval(node.value)
		for node in tree.body
		if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "extend_doctype_class"
	)
	guards = _classes(core / "access/insights_access.py")
	methods: dict[str, set[str]] = {}
	for doctype, entries in mapping.items():
		for entry in entries:
			module, _dot, name = entry.rpartition(".")
			if module == ADAPTER:
				methods.setdefault(doctype, set()).update(_inherited(guards, name))
	return methods


def _inherited(classes: dict[str, ast.ClassDef], name: str) -> set[str]:
	"""The methods of `name` and of its bases defined in the same file."""
	node = classes.get(name)
	if node is None:
		return set()
	names = _class_names(node)
	for base in node.bases:
		if isinstance(base, ast.Name):
			names |= _inherited(classes, base.id)
	return names


def missing_methods(apps: Path) -> list[str]:
	"""Every guarded method the pinned Insights class lacks. Empty when each guard has its target."""
	guards = guarded_methods(apps / "platform_core/platform_core")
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
		missing += [f"{doctype}.{method}" for method in sorted(methods - found)]
	return missing


def main(argv: list[str]) -> int:
	missing = missing_methods(Path(argv[1]) if len(argv) > 1 else Path("apps"))
	for line in missing:
		print(f"Insights guard target not found: {line}", file=sys.stderr)
	return 1 if missing else 0


if __name__ == "__main__":
	sys.exit(main(sys.argv))
