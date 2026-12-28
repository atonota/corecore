# SPDX-License-Identifier: MIT
"""Count AI contract coverage by field, function and class without exposing source text.

A field is covered when its DocType JSON gives it a description.
A public class or function is covered when it has a docstring.
A file that cannot be read is counted as skipped, never as covered.
"""

import ast

KINDS = ("field", "function", "class")
LAYOUT_FIELDS = {"Section Break", "Column Break", "Tab Break"}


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
                description = field.get("description")
                self.add("field", isinstance(description, str) and description.strip())

    def module(self, tree):
        """Count public top-level classes, functions and methods of one module."""
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        for node in tree.body:
            if isinstance(node, functions) and public(node):
                self.add("function", documented(node))
            elif isinstance(node, ast.ClassDef) and public(node):
                self.add("class", documented(node))
                for member in node.body:
                    if isinstance(member, functions) and public(member):
                        self.add("function", documented(member))

    def json_file(self, path, document):
        """Count a parsed JSON file. None means the file could not be parsed."""
        if isinstance(document, dict) and document.get("doctype") == "DocType":
            self.doctype(document)
        elif document is None and "doctype" in path.parts:
            self.skip("field")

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
        """Return one human readable line per kind."""
        return "\n".join(
            f"ai_coverage.{kind}: {count['covered']}/{count['total']} ({count['status']})"
            for kind, count in self.report().items()
        )
