# SPDX-License-Identifier: MIT
"""Resolves the translation context of a `_()` call for the translation tests.

Modules write the context as text or as a module constant, for example `context=CONTEXT`. The constant
can come from another module, so the value is read from the imported module and not guessed from the source.
"""

import ast
import importlib
from pathlib import Path


def context_of(call: ast.Call, path: Path, app: Path) -> str | None:
	"""The context text of the call, or None when the call has no context."""
	argument = next((keyword.value for keyword in call.keywords if keyword.arg == "context"), None)
	if argument is None:
		return None
	if isinstance(argument, ast.Constant):
		return argument.value
	if not isinstance(argument, ast.Name):
		raise AssertionError(f"{path}:{call.lineno}: the context is neither text nor a module constant")
	name = ".".join((app.name, *Path(path).relative_to(app).with_suffix("").parts))
	return getattr(importlib.import_module(name.removesuffix(".__init__")), argument.id)
