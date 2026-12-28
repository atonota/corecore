"""Static architecture checks. This is a code-review gate, not a security sandbox."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

# Frappe document events a domain may publish to other modules.
DOC_EVENTS = {
    "after_insert",
    "on_update",
    "on_submit",
    "on_cancel",
    "on_trash",
    "after_delete",
    "on_update_after_submit",
    "on_change",
    "after_rename",
}
REST_COMMAND = re.compile(r"^(POST|PUT|PATCH|DELETE) /api/resource/([^/]+)(/.*)?$")
FIELD_CALLS = {"create_custom_fields", "create_custom_field", "make_property_setter"}


def matches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def owner(name: str, policy: dict) -> str | None:
    overrides = policy.get("path_owners", {})
    for prefix in sorted(overrides, key=len, reverse=True):
        if matches(name, prefix):
            return overrides[prefix]
    for prefix in sorted(policy["modules"], key=len, reverse=True):
        if matches(name, prefix):
            return prefix
    return None


def source_name(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[0] == "apps" and len(parts) >= 3:
        parts = parts[2:]
    elif parts[0] in {"identity", "libs"}:
        parts = parts[1:]
        if len(parts) > 1 and parts[0] == parts[1]:
            parts = parts[1:]
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = dotted(node.value)
        return f"{prefix}.{node.attr}" if prefix else ""
    return ""


def public_name(name: str, target: str, policy: dict) -> bool:
    """True when `name` is a declared public path of `target` or a public function in one."""
    public = policy.get("public_paths", {}).get(target, [])
    return name in public or (
        name.rpartition(".")[0] in public and not name.rsplit(".", 1)[-1].startswith("_")
    )


def domain_errors(policy: dict, doctypes: dict) -> list[str]:
    """Check the business domains: one writer per record type, open commands and events.

    `doctypes` maps a record type found in the repository to the module that owns its path.
    """
    errors, claimed = [], {}
    modules, upstream = policy["modules"], set(policy.get("upstream_writers", []))
    for name, domain in sorted(policy.get("domains", {}).items()):
        writer = domain.get("writer")
        names = domain.get("doctypes", [])

        def fail(message: str, domain_name: str = name) -> None:
            errors.append(f"dev/module-boundaries.json:1 DOMAIN {domain_name} {message}")

        if not str(domain.get("term", "")).strip():
            fail("needs a business term")
        if writer not in modules and writer not in upstream:
            fail(f"writer {writer} is neither a module nor an upstream writer")
        for adapter in domain.get("erasure_adapters", []):
            if adapter not in modules:
                fail(f"erasure adapter {adapter} is not a module")
        for doctype in names:
            claimed.setdefault(doctype, []).append(name)
            found = doctypes.get(doctype)
            if found and found != writer:
                errors.append(
                    f"dev/module-boundaries.json:1 OWNER {doctype} is written by {writer} "
                    f"in domain {name} but its record type belongs to {found}"
                )
        for command in domain.get("commands", []):
            rest = REST_COMMAND.match(command)
            if rest:
                if rest.group(2) not in names:
                    fail(f"command {command} targets a record type outside the domain")
            elif writer in upstream:
                if not command.startswith(writer + "."):
                    fail(f"command {command} is not an API of {writer}")
            elif owner(command, policy) != writer or not public_name(command, writer, policy):
                fail(f"command {command} is not a declared public function of {writer}")
        for event in domain.get("events", []):
            doctype, _, hook = event.rpartition(".")
            if doctype not in names or hook not in DOC_EVENTS:
                fail(f"event {event} must be '<own record type>.<document event>'")
    for doctype, owners in sorted(claimed.items()):
        if len(owners) > 1:
            errors.append(
                f"dev/module-boundaries.json:1 OWNER {doctype} has conflicting writers in domains "
                + ", ".join(owners)
            )
    return errors


def custom_field_targets(document: object) -> list[str]:
    """Record types that a Custom Field or Property Setter JSON file changes."""
    rows = document if isinstance(document, list) else []
    if isinstance(document, dict):
        rows = [*document.get("custom_fields", []), *document.get("property_setters", [])]
        if document.get("doctype") in {"Custom Field", "Property Setter"}:
            rows.append(document)
    # A Custom Field names its record type in `dt`, a Property Setter in `doc_type`.
    return [
        row[key]
        for row in rows
        if isinstance(row, dict) and row.get("doctype") in {None, "Custom Field", "Property Setter"}
        for key in ("dt", "doc_type")
        if isinstance(row.get(key), str)
    ]


def literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def doctype_arg(node: ast.Call) -> str | None:
    value = next((kw.value for kw in node.keywords if kw.arg == "doctype"), None)
    if value is None and node.args:
        value = node.args[0]
    if isinstance(value, ast.Dict):
        value = next((v for k, v in zip(value.keys, value.values) if literal(k) == "doctype"), None)
    return literal(value)


class SourceCheck(ast.NodeVisitor):
    def __init__(self, path: Path, root: Path, policy: dict, doctypes: dict, graph: dict):
        self.path, self.root, self.policy = path, root, policy
        self.module = source_name(path, root)
        self.source = owner(self.module, policy)
        self.package = self.module if path.name == "__init__.py" else self.module.rpartition(".")[0]
        self.doctypes, self.graph = doctypes, graph
        self.domains = domain_records(policy)
        self.test_code = "tests" in path.parts or path.name.startswith("test_")
        self.aliases: dict[str, str] = {}
        self.documents: dict[str, str] = {}
        self.errors: list[str] = []

    def error(self, node: ast.AST, code: str, message: str) -> None:
        self.errors.append(
            f"{self.path.relative_to(self.root)}:{getattr(node, 'lineno', 1)} {code} {message}"
        )

    def resolve(self, node: ast.AST) -> str:
        name = dotted(node)
        first, dot, rest = name.partition(".")
        return self.aliases.get(first, first) + (dot + rest if dot else "")

    def dependency(self, name: str, node: ast.AST) -> None:
        if any(matches(name, p) for p in self.policy["forbidden_imports"]):
            self.error(node, "PROVIDER", f"Provider library is forbidden: {name}")
        for source, blocked in self.policy.get("separated_imports", {}).items():
            if matches(self.module, source) and any(matches(name, b) for b in blocked):
                self.error(node, "SEPARATED", f"{self.module} must not depend on {name}")
        target = owner(name, self.policy)
        scoped = self.policy.get("scoped_imports", {}).get(self.module)
        if scoped is not None:
            if not target:
                return
            if isinstance(node, ast.Import) or name not in scoped:
                self.error(node, "PUBLIC", f"Use an allowed export for {self.module}: {name}")
            return
        if not self.source or not target or target == self.source:
            return
        self.graph[self.source].add(target)
        if target not in self.policy["modules"][self.source]:
            self.error(node, "IMPORT", f"{self.source} cannot depend on {target}")
            return
        # A public module exports functions. Importing internals below it is forbidden.
        public = self.policy.get("public_paths", {}).get(target, [])
        if not any(
            name == p
            or (
                not isinstance(node, ast.Import)
                and name.rpartition(".")[0] == p
                and not name.endswith(".*")
                and not name.rsplit(".", 1)[-1].startswith("_")
            )
            for p in public
        ):
            self.error(node, "PUBLIC", f"Use a declared public function of {target}: {name}")

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            self.dependency(item.name, node)
            self.aliases[item.asname or item.name.split(".")[0]] = (
                item.name if item.asname else item.name.split(".")[0]
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level:
            parts = self.package.split(".")
            base = parts[: len(parts) - node.level + 1]
            module = ".".join(base + ([module] if module else []))
        for item in node.names:
            name = f"{module}.{item.name}" if module else item.name
            self.dependency(name, node)
            self.aliases[item.asname or item.name] = name

    def document_type(self, node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return self.documents.get(node.id)
        if isinstance(node, ast.Call) and self.resolve(node.func) in {
            "frappe.get_doc",
            "frappe.new_doc",
            "frappe.get_cached_doc",
            "frappe.get_last_doc",
        }:
            return doctype_arg(node)
        return None

    def assign(self, targets: list[ast.expr], value: ast.expr) -> None:
        doctype = self.document_type(value)
        resolved = self.resolve(value)
        for target in targets:
            if isinstance(target, ast.Name):
                self.documents.pop(target.id, None)
                self.aliases.pop(target.id, None)
                if doctype:
                    self.documents[target.id] = doctype
                if resolved:
                    self.aliases[target.id] = resolved

    def visit_Assign(self, node: ast.Assign) -> None:
        self.assign(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.assign([node.target], node.value)
        self.generic_visit(node)

    def foreign_write(self, node: ast.Call, doctype: str | None) -> None:
        target = self.doctypes.get(doctype)
        caller = self.source or (
            self.module if self.module in self.policy.get("scoped_imports", {}) else None
        )
        if target and caller and target != self.source:
            if self.source in self.domains.get(doctype, {}).get("erasure_adapters", []):
                return
            # Test fixtures stand in for the upstream app, for example a Company for a test site.
            if target in self.policy.get("upstream_writers", []) and self.test_code:
                return
            self.error(node, "WRITE", f"{caller} cannot write {doctype} owned by {target}")

    def foreign_fields(self, node: ast.AST, doctype: str | None) -> None:
        domain = self.domains.get(doctype)
        if domain and domain["writer"] != self.source:
            self.error(
                node,
                "FIELD",
                f"{self.source or self.module} cannot add fields to {doctype} owned by "
                f"domain {domain['name']}; keep them in its own record type",
            )

    def visit_Call(self, node: ast.Call) -> None:
        name = self.resolve(node.func)
        if name in {"importlib.import_module", "__import__", "frappe.get_attr"}:
            value = literal(node.args[0]) if node.args else None
            if value:
                self.dependency(value, node)
        self.dependency(name, node)
        if name in {
            "frappe.db.set_value",
            "frappe.db.set_single_value",
            "frappe.db.delete",
            "frappe.db.bulk_update",
            "frappe.db.truncate",
            "frappe.set_value",
            "frappe.delete_doc",
            "frappe.rename_doc",
            "frappe.delete_doc_if_exists",
        }:
            self.foreign_write(node, doctype_arg(node))
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "save",
            "insert",
            "db_set",
            "db_update",
            "db_insert",
            "delete",
            "submit",
            "cancel",
        }:
            self.foreign_write(node, self.document_type(node.func.value))
        short = name.rsplit(".", 1)[-1]
        if short == "create_custom_fields" and node.args and isinstance(node.args[0], ast.Dict):
            for key in node.args[0].keys:
                self.foreign_fields(node, literal(key))
        elif short in FIELD_CALLS:
            self.foreign_fields(node, doctype_arg(node))
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        aliases, documents = self.aliases.copy(), self.documents.copy()
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            self.aliases.pop(arg.arg, None)
            self.documents.pop(arg.arg, None)
        self.generic_visit(node)
        self.aliases, self.documents = aliases, documents

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self.module in self.policy.get("scoped_imports", {}):
            self.dependency(self.resolve(node), node)
        self.generic_visit(node)


def domain_records(policy: dict) -> dict:
    """Map each domain record type to its domain name, writer and erasure adapters."""
    return {
        doctype: {"name": name, **domain}
        for name, domain in policy.get("domains", {}).items()
        for doctype in domain.get("doctypes", [])
    }


def cycles(graph: dict) -> list[str]:
    found, finished, active = [], set(), []

    def visit(node: str) -> None:
        if node in active:
            found.append("CYCLE " + " -> ".join(active[active.index(node) :] + [node]))
            return
        if node in finished:
            return
        active.append(node)
        for target in sorted(graph[node]):
            visit(target)
        active.pop()
        finished.add(node)

    for node in graph:
        visit(node)
    return found


def check(root: Path, policy: dict) -> list[str]:
    """Inspect backend apps, libraries and identity services without executing them."""
    graph = {module: set() for module in policy["modules"]}
    errors, doctypes = [], {}
    paths = []
    for folder in ("apps", "identity", "libs"):
        directory = root / folder
        if directory.exists():
            paths.extend(
                p
                for p in directory.rglob("*")
                if p.is_file()
                and not any(
                    part.startswith(".") or part in {"node_modules", "__pycache__"}
                    for part in p.relative_to(directory).parts
                )
            )
    records = domain_records(policy)
    field_changes = []
    for path in sorted(paths):
        if path.suffix != ".json" or not {"doctype", "custom", "fixtures"} & set(path.parts):
            continue
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError) as exc:
            errors.append(f"{path.relative_to(root)}:1 JSON {exc}")
            continue
        module = owner(source_name(path, root), policy)
        if "doctype" in path.parts and isinstance(data, dict) and data.get("name"):
            if module:
                doctypes[data["name"]] = module
            elif data.get("doctype") == "DocType":
                errors.append(
                    f"{path.relative_to(root)}:1 UNOWNED {data['name']} has no owner module "
                    "in module-boundaries.json"
                )
        field_changes.extend((path, module, target) for target in custom_field_targets(data))
    # The owners are complete only after every file is read. A type of an app outside this
    # repository has no known owner and passes.
    for path, module, target in field_changes:
        domain = records.get(target)
        writer = domain["writer"] if domain else doctypes.get(target)
        if writer and writer != module:
            errors.append(
                f"{path.relative_to(root)}:1 FIELD {module or source_name(path, root)} cannot add "
                f"fields to {target} owned by {'domain ' + domain['name'] if domain else writer}"
            )
    errors.extend(domain_errors(policy, doctypes))
    for doctype, domain in records.items():
        doctypes.setdefault(doctype, domain["writer"])
    for path in sorted(paths):
        if path.suffix != ".py":
            continue
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeError, OSError) as exc:
            errors.append(f"{path.relative_to(root)}:{getattr(exc, 'lineno', 1)} SYNTAX {exc}")
            continue
        visitor = SourceCheck(path, root, policy, doctypes, graph)
        visitor.visit(tree)
        errors.extend(visitor.errors)
    return sorted(set(errors)) + cycles(graph)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--policy", type=Path, default=Path(__file__).with_name("module-boundaries.json"))
    args = parser.parse_args()
    try:
        violations = check(args.root.resolve(), json.loads(args.policy.read_text()))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    for violation in violations:
        print(violation)
    print(f"Module boundaries: {len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
