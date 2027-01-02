# SPDX-License-Identifier: MIT
"""Count AI contract coverage by field, function and class without exposing source text.

A field is covered when its DocType JSON gives it a description.
A public class or function is covered when it has a docstring.
A file that cannot be read is counted as skipped, never as covered.

The same pass links every function, including private, nested and async ones, to the AI
inventory with its owner, inputs, output and permitted purpose. Only a callback that an
`ai_tools` declaration names gets a tool purpose. The inventory never opens a function as a tool.
"""

import ast
import copy
import re

from class_relations import describe, facts
from field_semantics import LAYOUT_FIELDS, custom_fields, needs_description

KINDS = ("field", "function", "class")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
# Purpose of a function by the role an `ai_tools` declaration gives it. Anything else is closed.
PURPOSES = {
    "handler": "tool_handler",
    "preview": "tool_preview",
    "prepare": "tool_prepare",
    "registration": "tool_registration",
}
CLOSED = "none"
TYPE_NAME = re.compile(r"[A-Za-z_][\w.]*")


class _HideText(ast.NodeTransformer):
    """Replace literal values in an annotation with their type name, so no source text leaks."""

    def visit_Constant(self, node):
        if node.value is None or node.value is Ellipsis or isinstance(node.value, bool):
            return node
        if isinstance(node.value, str) and TYPE_NAME.fullmatch(node.value):
            return ast.Name(node.value)
        return ast.Name(type(node.value).__name__)


def annotation(node):
    """Render an annotation as a type expression without literal text."""
    if node is None:
        return None
    return ast.unparse(_HideText().visit(copy.deepcopy(node)))


def inputs(arguments):
    """List the parameters of a function with their kind and annotation, never their defaults."""
    groups = (
        ("positional_only", arguments.posonlyargs),
        ("positional", arguments.args),
        ("var_positional", [arguments.vararg] if arguments.vararg else []),
        ("keyword_only", arguments.kwonlyargs),
        ("var_keyword", [arguments.kwarg] if arguments.kwarg else []),
    )
    return [
        {"name": parameter.arg, "kind": kind, "annotation": annotation(parameter.annotation)}
        for kind, parameters in groups
        for parameter in parameters
    ]


def documented(node):
    """Tell whether a class or function has a non-empty docstring."""
    text = ast.get_docstring(node)
    return bool(text and text.strip())


def public(node):
    """Tell whether a class or function is part of the public surface."""
    return not node.name.startswith("_")


class Coverage:
    """Collect covered and total units per kind for one gate run."""

    def __init__(self):
        self.counts = {kind: {"covered": 0, "total": 0, "skipped": 0} for kind in KINDS}
        self.functions = {}
        self.classes = {}
        self.names = ({}, set())
        self.roles = {}

    def add(self, kind, covered):
        """Count one unit and whether it is covered."""
        self.counts[kind]["total"] += 1
        self.counts[kind]["covered"] += int(bool(covered))

    def skip(self, *kinds):
        """Count one skipped file for each kind it would have measured."""
        for kind in kinds:
            self.counts[kind]["skipped"] += 1

    def doctype(self, document):
        """Count the data fields of one DocType document."""
        fields = document.get("fields", [])
        if not isinstance(fields, list):
            self.skip("field")
            return
        for field in fields:
            if not isinstance(field, dict):
                self.skip("field")
            elif field.get("fieldtype") not in LAYOUT_FIELDS:
                self.add("field", not needs_description(field))

    def module(self, tree, module=None, app=None, aliases=None):
        """Count public top-level classes, functions and methods of one module.

        With a module name, also record every function and class of the module in the inventory.
        `aliases` maps imported names to dotted names, so class relations resolve across modules.
        """
        if module is not None:
            local = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
            self.names = (aliases or {}, local)
            self.record(tree.body, module, app, module, module)
        for node in tree.body:
            if isinstance(node, FUNCTIONS) and public(node):
                self.add("function", documented(node))
            elif isinstance(node, ast.ClassDef) and public(node):
                self.add("class", documented(node))
                for member in node.body:
                    if isinstance(member, FUNCTIONS) and public(member):
                        self.add("function", documented(member))

    def record(self, body, module, app, scope, prefix):
        """Record the functions of one scope and every scope nested in it."""
        for node in body:
            if isinstance(node, FUNCTIONS):
                name = f"{prefix}.{node.name}"
                self.functions[name] = {
                    "name": name,
                    "owner": {"app": app, "module": module, "scope": scope},
                    "async": isinstance(node, ast.AsyncFunctionDef),
                    "inputs": inputs(node.args),
                    "output": annotation(node.returns),
                }
                self.record(node.body, module, app, name, f"{name}.<locals>")
            elif isinstance(node, ast.ClassDef):
                name = f"{prefix}.{node.name}"
                self.classes[name] = facts(node, module, *self.names)
                self.classes[name]["owner"] = {"app": app, "module": module, "scope": scope}
                self.record(node.body, module, app, name, name)
            elif isinstance(node, (ast.stmt, ast.ExceptHandler, ast.match_case)):
                # Functions under if, try, with, match or loop blocks belong to the same scope.
                children = [
                    child
                    for child in ast.iter_child_nodes(node)
                    if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case))
                ]
                self.record(children, module, app, scope, prefix)

    def link(self, roles):
        """Take the role an `ai_tools` declaration gives each function, by dotted name."""
        self.roles.update(roles)

    def inventory(self, redact=lambda text: text):
        """Return the inventory entries sorted by name. `redact` hides names that must not be shown."""
        entries = []
        for name in sorted(self.functions):
            entry = self.functions[name]
            purpose = PURPOSES.get(self.roles.get(name), CLOSED)
            entries.append(
                {
                    "name": redact(name),
                    "owner": {part: redact(label) for part, label in entry["owner"].items()},
                    "async": entry["async"],
                    "inputs": [
                        {
                            "name": redact(parameter["name"]),
                            "kind": parameter["kind"],
                            "annotation": parameter["annotation"] and redact(parameter["annotation"]),
                        }
                        for parameter in entry["inputs"]
                    ],
                    "output": entry["output"] and redact(entry["output"]),
                    "purpose": purpose,
                    "tool": purpose == PURPOSES["handler"],
                }
            )
        return entries

    def class_inventory(self, redact=lambda text: text):
        """Return each class with its responsibility, relations and module dependencies."""
        return describe(self.classes, redact)

    def json_file(self, path, document):
        """Count a parsed JSON file. None means the file could not be parsed."""
        if isinstance(document, dict) and document.get("doctype") == "DocType":
            self.doctype(document)
        elif document is None and "doctype" in path.parts:
            self.skip("field")
        for field in custom_fields(document):
            if field.get("fieldtype") not in LAYOUT_FIELDS:
                self.add("field", not needs_description(field))

    def unreadable(self, path, test_source=False):
        """Count a file the gate could not read as skipped analysis."""
        if path.suffix == ".py" and not test_source:
            self.skip("function", "class")
        elif path.suffix == ".json" and "doctype" in path.parts:
            self.skip("field")

    def report(self):
        """Return numerator, denominator, skipped files and status per kind."""
        report = {}
        for kind, count in self.counts.items():
            if not count["total"]:
                status = "not_run"
            elif count["skipped"]:
                status = "partial"
            else:
                status = "measured"
            report[kind] = {**count, "status": status}
        return report

    def summary(self):
        """Return one human readable line per kind and one line for the inventory."""
        tools = sum(PURPOSES.get(self.roles.get(name)) == PURPOSES["handler"] for name in self.functions)
        return "\n".join(
            [
                *(
                    f"ai_coverage.{kind}: {count['covered']}/{count['total']} ({count['status']})"
                    for kind, count in self.report().items()
                ),
                f"ai_inventory.function: {len(self.functions)} (tools: {tools})",
                f"ai_inventory.class: {len(self.classes)}",
            ]
        )
