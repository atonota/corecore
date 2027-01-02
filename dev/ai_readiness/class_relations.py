# SPDX-License-Identifier: MIT
"""Describe each class by responsibility, inheritance, composition and module dependency.

The facts come from the same syntax tree the gate already parsed. Only names are kept, never
docstrings or literal values. Ancestors are resolved over every recorded class with a visited
set, so a cycle in inheritance ends with a finite answer.
"""

import ast
import re

from source import dotted, qualified

TYPE_NAME = re.compile(r"[A-Za-z_][\w.]*")
# Typing helpers wrap a class in an annotation. They are not a dependency of their own.
TYPING_ROOTS = {"typing", "typing_extensions", "collections", "abc", "builtins"}


def target(node, module, aliases, local):
    """Resolve a name node or a forward reference string to a dotted class name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and TYPE_NAME.fullmatch(node.value):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return None
    name = dotted(node)
    if not name:
        return None
    if isinstance(node, ast.Name) and name not in aliases:
        return f"{module}.{name}" if name in local else name
    return qualified(node, aliases)


def facts(node, module, aliases, local):
    """Return the raw responsibility and relation facts of one class definition."""
    inherits = [name for base in node.bases if (name := target(base, module, aliases, local))]
    used = []
    for member in node.body:
        if isinstance(member, ast.AnnAssign):
            used.extend(ast.walk(member.annotation))
    for statement in ast.walk(node):
        # `self.part = Part()` in any method composes the instance with a Part.
        if isinstance(statement, (ast.Assign, ast.AnnAssign)) and isinstance(statement.value, ast.Call):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if any(isinstance(each, ast.Attribute) and dotted(each.value) == "self" for each in targets):
                used.append(statement.value.func)
    methods = [
        member.name
        for member in node.body
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and not member.name.startswith("_")
    ]
    text = ast.get_docstring(node)
    return {
        "documented": bool(text and text.strip()),
        "methods": sorted(methods),
        "inherits": inherits,
        "uses": sorted({name for reference in used if (name := target(reference, module, aliases, local))}),
    }


def external_class(name):
    """Tell whether an unrecorded dotted name looks like a class of another package."""
    root, _, last = name.rpartition(".")
    return bool(root) and root.split(".")[0] not in TYPING_ROOTS and last[:1].isupper()


def ancestors(name, classes):
    """Collect every transitive base of a class. A visited set stops inheritance cycles."""
    seen, stack = set(), list(classes[name]["inherits"])
    while stack:
        base = stack.pop()
        if base in seen:
            continue
        seen.add(base)
        if base in classes:
            stack.extend(classes[base]["inherits"])
    return sorted(seen)


def describe(classes, redact=lambda text: text):
    """Return class entries sorted by name with resolved ancestors and module dependencies."""
    entries = []
    for name in sorted(classes):
        entry = classes[name]
        composes = sorted(use for use in entry["uses"] if use in classes or external_class(use))
        related = [*entry["inherits"], *composes]
        modules = {classes[other]["owner"]["module"] if other in classes else other.rpartition(".")[0] for other in related}
        modules -= {"", entry["owner"]["module"]}
        entries.append(
            {
                "name": redact(name),
                "owner": {part: redact(label) for part, label in entry["owner"].items()},
                "responsibility": {
                    "documented": entry["documented"],
                    "methods": [redact(method) for method in entry["methods"]],
                },
                "inherits": [redact(base) for base in entry["inherits"]],
                "composes": [redact(part) for part in composes],
                "ancestors": [redact(base) for base in ancestors(name, classes)],
                "depends_on": [redact(module) for module in sorted(modules)],
            }
        )
    return entries
