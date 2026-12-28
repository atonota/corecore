"""Static architecture checks. This is a code-review gate, not a security sandbox."""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path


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
        self.aliases: dict[str, str] = {}
        self.documents: dict[str, str] = {}
        self.errors: list[str] = []
        # Report data. It never changes which violations are raised.
        self.reached: set[str] = set()
        self.imports: set[str] = set()
        self.entry = False

    def error(self, node: ast.AST, code: str, message: str) -> None:
        self.errors.append(
            f"{self.path.relative_to(self.root)}:{getattr(node, 'lineno', 1)} {code} {message}"
        )

    def resolve(self, node: ast.AST) -> str:
        name = dotted(node)
        first, dot, rest = name.partition(".")
        return self.aliases.get(first, first) + (dot + rest if dot else "")

    def dependency(self, name: str, node: ast.AST) -> None:
        target = owner(name, self.policy)
        if target and target != self.source:
            self.reached.add(target)
        if any(matches(name, p) for p in self.policy["forbidden_imports"]):
            self.error(node, "PROVIDER", f"Provider library is forbidden: {name}")
        for source, blocked in self.policy.get("separated_imports", {}).items():
            if matches(self.module, source) and any(matches(name, b) for b in blocked):
                self.error(node, "SEPARATED", f"{self.module} must not depend on {name}")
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
            self.imports.add(item.name)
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
            self.imports.add(name)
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
            self.error(node, "WRITE", f"{caller} cannot write {doctype} owned by {target}")

    def visit_Call(self, node: ast.Call) -> None:
        name = self.resolve(node.func)
        if name in {"importlib.import_module", "__import__", "frappe.get_attr"}:
            value = literal(node.args[0]) if node.args else None
            if value:
                self.imports.add(value)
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
        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        test = node.test
        if (
            isinstance(test, ast.Compare)
            and dotted(test.left) == "__name__"
            and any(literal(c) == "__main__" for c in test.comparators)
        ):
            self.entry = True
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            called = decorator.func if isinstance(decorator, ast.Call) else decorator
            if self.resolve(called) == "frappe.whitelist":
                self.entry = True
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


def backend_files(root: Path) -> list[Path]:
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
    return sorted(paths)


def is_test(path: Path) -> bool:
    name = path.name
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or "tests" in path.parts
    )


def layer(visitor: SourceCheck) -> str:
    """Classify by what the code does, not by its folder name."""
    hooks = visitor.module.count(".") == 1 and visitor.module.endswith(".hooks")
    if visitor.entry or hooks:
        return "entry_point"
    if any(matches(name, "frappe") for name in visitor.imports):
        return "frappe_adapter"
    return "business_logic"


def scan(root: Path, policy: dict) -> tuple[list[str], list[dict], list[dict]]:
    """Inspect backend apps, libraries and identity services without executing them."""
    graph = {module: set() for module in policy["modules"]}
    errors, doctypes, files, skipped = [], {}, [], []
    paths = backend_files(root)
    for path in paths:
        if path.suffix == ".json" and "doctype" in path.parts:
            try:
                data = json.loads(path.read_text())
                module = owner(source_name(path, root), policy)
                if isinstance(data, dict) and data.get("name") and module:
                    doctypes[data["name"]] = module
            except (ValueError, OSError) as exc:
                errors.append(f"{path.relative_to(root)}:1 JSON {exc}")
    trees = []
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if path.suffix != ".py":
            skipped.append({"path": relative, "reason": "not_python"})
            continue
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeError, OSError) as exc:
            errors.append(f"{path.relative_to(root)}:{getattr(exc, 'lineno', 1)} SYNTAX {exc}")
            skipped.append({"path": relative, "reason": "syntax_error"})
            continue
        trees.append((path, relative, tree))
    local = {source_name(path, root).split(".")[0] for path, _, _ in trees}
    for path, relative, tree in trees:
        visitor = SourceCheck(path, root, policy, doctypes, graph)
        visitor.visit(tree)
        errors.extend(visitor.errors)
        if is_test(path):
            skipped.append({"path": relative, "reason": "test"})
            continue
        tops = {name.split(".")[0] for name in visitor.imports}
        files.append(
            {
                "path": relative,
                "module": visitor.module,
                "owner": visitor.source,
                "layer": layer(visitor),
                "modules": sorted(visitor.reached),
                "packages": sorted(tops - local - set(sys.stdlib_module_names) - {"__future__"}),
                "unowned_imports": sorted(
                    name
                    for name in visitor.imports
                    if name.split(".")[0] in local and not owner(name, policy)
                ),
            }
        )
    skipped.sort(key=lambda entry: entry["path"])
    return sorted(set(errors)) + cycles(graph), files, skipped


def check(root: Path, policy: dict) -> list[str]:
    return scan(root, policy)[0]


def report(root: Path, policy: dict) -> dict:
    """Ownership, layer and reached dependency of every backend file."""
    violations, files, skipped = scan(root, policy)
    owners, layers, reasons = {}, {}, {}
    for entry in files:
        key = entry["owner"] or "unowned"
        owners[key] = owners.get(key, 0) + 1
        layers[entry["layer"]] = layers.get(entry["layer"], 0) + 1
    for entry in skipped:
        reasons[entry["reason"]] = reasons.get(entry["reason"], 0) + 1
    return {
        "summary": {
            "files": len(files),
            "unowned": owners.get("unowned", 0),
            "owners": dict(sorted(owners.items())),
            "layers": dict(sorted(layers.items())),
            "skipped": dict(sorted(reasons.items())),
            "violations": len(violations),
        },
        "files": files,
        "skipped": skipped,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--policy", type=Path, default=Path(__file__).with_name("module-boundaries.json"))
    parser.add_argument(
        "--report", action="store_true", help="print owner, layer and dependencies of each file as JSON"
    )
    args = parser.parse_args(argv)
    try:
        policy = json.loads(args.policy.read_text())
        if args.report:
            boundary_report = report(args.root.resolve(), policy)
            print(json.dumps(boundary_report, indent=2, sort_keys=True))
            return 1 if boundary_report["violations"] else 0
        violations = check(args.root.resolve(), policy)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    for violation in violations:
        print(violation)
    print(f"Module boundaries: {len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
