"""Static architecture checks. This is a code-review gate, not a security sandbox."""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import re
import sys
import tomllib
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


def _fold_term(text: str) -> str:
    return text.strip().replace("I", "ı").replace("İ", "i").lower()


def ubiquitous_language_errors(root: Path, policy: dict) -> list[str]:
    """Check domain terms against the SDK ubiquitous language glossary (CC-P688)."""
    glossary_path = root / "apps/platform_core/platform_core/config/domain_glossary.json"
    if not glossary_path.is_file() or "domains" not in policy:
        return []
    entries = json.loads(glossary_path.read_text(encoding="utf-8")).get("terms", [])
    by_context: dict[str, list[dict]] = {}
    errors = []
    for entry in entries:
        context = str(entry.get("context", "")).strip()
        by_context.setdefault(context, []).append(entry)
    for name, domain in sorted(policy.get("domains", {}).items()):
        declared_terms = domain.get("terms")
        if not isinstance(declared_terms, list) or not declared_terms:
            errors.append(f"dev/module-boundaries.json:1 DOMAIN {name} needs ubiquitous language terms")
            continue
        context_entries = by_context.get(name, [])
        conflicting = {_fold_term(w) for row in context_entries for w in row.get("conflicting", [])}
        known = {}
        for row in context_entries:
            for alias in (row["concept"], *row.get("labels", {}).values()):
                known[_fold_term(alias)] = row
        seen_in_domain = set()
        for raw_term in declared_terms:
            folded = _fold_term(str(raw_term))
            if folded in conflicting or folded in seen_in_domain:
                errors.append(f"dev/module-boundaries.json:1 DOMAIN {name} conflicting term {raw_term}")
                continue
            seen_in_domain.add(folded)
            matched = known.get(folded)
            if matched is None:
                errors.append(f"dev/module-boundaries.json:1 DOMAIN {name} undefined business term {raw_term}")
                continue
            if matched.get("owner") != domain.get("writer") or matched.get("doctype") not in domain.get("doctypes", []):
                errors.append(f"dev/module-boundaries.json:1 DOMAIN {name} term {raw_term} owner mismatch")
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
        location = f"{self.path.relative_to(self.root)}:{getattr(node, 'lineno', 1)}"
        self.graph[self.source].setdefault(target, location)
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
        short = name.rsplit(".", 1)[-1]
        if short == "create_custom_fields" and node.args and isinstance(node.args[0], ast.Dict):
            for key in node.args[0].keys:
                self.foreign_fields(node, literal(key))
        elif short in FIELD_CALLS:
            self.foreign_fields(node, doctype_arg(node))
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


def domain_records(policy: dict) -> dict:
    """Map each domain record type to its domain name, writer and erasure adapters."""
    return {
        doctype: {"name": name, **domain}
        for name, domain in policy.get("domains", {}).items()
        for doctype in domain.get("doctypes", [])
    }


# CC-P697: the eleven DDD criteria. Each first-party app answers every one of them with a test,
# a reasoned "not applicable" or tracked old debt. A folder or a file name is never evidence.
DDD_CRITERIA = (
    "bounded_context",
    "ubiquitous_language",
    "entity",
    "value_object",
    "aggregate",
    "aggregate_root",
    "domain_service",
    "repository",
    "domain_event",
    "context_map",
    "anti_corruption_layer",
)
DDD_STATUSES = ("evidence", "not_applicable", "debt")
SKIP_NAMES = {"skip", "skipIf", "skipUnless", "skipTest", "SkipTest", "expectedFailure"}
REASON_WORDS = 4


def first_party_apps(root: Path) -> dict[str, str]:
    """Package name and folder of every app with a pyproject.toml in apps, identity or libs."""
    return {
        project.parent.name: project.parent.relative_to(root).as_posix()
        for folder in ("apps", "identity", "libs")
        for project in sorted((root / folder).glob("*/pyproject.toml"))
    }


def skips(node: ast.AST) -> bool:
    """True when the code names a unittest or pytest skip, for example `@unittest.skip`."""
    return any(
        (isinstance(part, ast.Name) and part.id in SKIP_NAMES)
        or (isinstance(part, ast.Attribute) and part.attr in SKIP_NAMES)
        for part in ast.walk(node)
    )


def asserts(node: ast.AST) -> bool:
    return any(
        isinstance(part, ast.Assert)
        or (isinstance(part, ast.Call) and dotted(part.func).rsplit(".", 1)[-1].startswith("assert"))
        for part in ast.walk(node)
    )


def test_evidence(root: Path, reference: object, trees: dict) -> str | None:
    """Why `reference` (`path::Class::test_name` or `path::test_name`) proves nothing, else None."""
    if not isinstance(reference, str):
        return f"{reference!r} is no evidence: write path::Class::test_name"
    path_text, *names = reference.split("::")
    path = (root / path_text).resolve()
    if (
        not names
        or len(names) > 2
        or not path.is_relative_to(root)
        or not path.is_file()
        or path.suffix != ".py"
        or not is_test(path)
        or not names[-1].startswith("test")
    ):
        return f"{reference} is no evidence: name a test function in a test file"
    if path not in trees:
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeError, OSError):
            trees[path] = None
    tree = trees[path]
    body, owners = (tree.body if tree else []), []
    if len(names) == 2:
        holder = next(
            (n for n in body if isinstance(n, ast.ClassDef) and n.name == names[0]), None
        )
        body = holder.body if holder else []
        owners.append(holder)
    function = next(
        (
            n
            for n in body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == names[-1]
        ),
        None,
    )
    if function is None or None in owners:
        return f"{reference} is no evidence: the test does not exist"
    # A skip in the module body, on the class, in its set-up or in the test itself skips the test.
    module_code = [n for n in tree.body if not isinstance(n, (ast.ClassDef, ast.FunctionDef))]
    class_code = [
        part
        for holder in owners
        for part in [*holder.decorator_list, *holder.body]
        if not isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
        or part.name in {"setUp", "setUpClass", "asyncSetUp"}
    ]
    if any(skips(part) for part in [*module_code, *class_code, function]):
        return f"{reference} is skipped and does not count as evidence"
    # A test may assert in a helper method of the same file that it calls as `self.helper()`.
    helpers = {
        part.name: part
        for holder in tree.body
        if isinstance(holder, ast.ClassDef)
        for part in holder.body
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    called = {
        call.func.attr
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and dotted(call.func.value) == "self"
    }
    if not asserts(function) and not any(
        name in helpers and asserts(helpers[name]) for name in called
    ):
        return f"{reference} makes no assertion"
    return None


def ddd_rows(policy: dict) -> dict[str, dict]:
    """The DDD rows of every app: the shared rows, replaced by the app's own rows."""
    ddd = policy.get("ddd", {})
    shared = ddd.get("shared", {})
    return {app: {**shared, **(rows or {})} for app, rows in ddd.get("apps", {}).items()}


def ddd_check(root: Path, policy: dict) -> tuple[list[str], dict]:
    """Check the DDD rows of every first-party app and module. Return errors and the results."""
    apps = first_party_apps(root)
    # A sample tree without any app checks only the import rules. The repository always has apps.
    if "ddd" not in policy or not apps:
        return [], {}
    errors, results, trees = [], {}, {}

    def fail(message: str) -> None:
        errors.append(f"dev/module-boundaries.json:1 DDD {message}")

    rows_by_app = ddd_rows(policy)
    for app in sorted(set(apps) - set(rows_by_app)):
        fail(f"{app} has no row for the eleven criteria")
    for module in sorted(policy["modules"]):
        if module.split(".")[0] not in apps:
            fail(f"module {module} belongs to no first-party app")
    for app, rows in sorted(rows_by_app.items()):
        if app not in apps:
            fail(f"{app} is not a first-party app")
            continue
        for criterion in sorted(set(rows) - set(DDD_CRITERIA)):
            fail(f"{app} unknown criterion {criterion}")
        results[app] = {}
        for criterion in DDD_CRITERIA:
            row = rows.get(criterion)
            statuses = [key for key in DDD_STATUSES if isinstance(row, dict) and key in row]
            if row is None:
                fail(f"{app} {criterion} has no evidence or reason")
                continue
            if len(statuses) != 1 or set(row) != set(statuses):
                fail(f"{app} {criterion} needs exactly one of {', '.join(DDD_STATUSES)}")
                continue
            status, answer = statuses[0], row[statuses[0]]
            if status == "evidence":
                problems = [
                    problem
                    for reference in (answer if isinstance(answer, list) else [answer])
                    if (problem := test_evidence(root, reference, trees))
                ]
                if not isinstance(answer, list) or not answer:
                    problems.append("evidence must list at least one test")
                for problem in problems:
                    fail(f"{app} {criterion} {problem}")
            elif not isinstance(answer, str) or len(answer.split()) < REASON_WORDS:
                fail(f"{app} {criterion} needs a reason of at least {REASON_WORDS} words")
            results[app][criterion] = {"status": status, status: answer}
    return errors, results


def ddd_summary(results: dict) -> dict[str, int]:
    counts = dict.fromkeys(DDD_STATUSES, 0)
    for rows in results.values():
        for row in rows.values():
            counts[row["status"]] += 1
    return counts


def cycles(graph: dict) -> list[str]:
    found, finished, active = [], set(), []

    def visit(node: str) -> None:
        if node in active:
            # The location is the import that closes the loop: the reverse mandatory dependency.
            location = graph[active[-1]][node]
            found.append(f"{location} CYCLE " + " -> ".join(active[active.index(node) :] + [node]))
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
    graph = {module: {} for module in policy["modules"]}
    errors, doctypes, files, skipped = [], {}, [], []
    paths = backend_files(root)
    records = domain_records(policy)
    field_changes = []
    for path in paths:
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
    errors.extend(ubiquitous_language_errors(root, policy))
    errors.extend(ddd_check(root, policy)[0])
    for doctype, domain in records.items():
        doctypes.setdefault(doctype, domain["writer"])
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


# CC-P696: the context map is read from the files that already govern access. The module
# graph, the domains, the API ownership record and the app hooks are the only inventory.
def contract_versions(root: Path, policy: dict) -> dict[str, str]:
    """Highest endpoint version of each module in contracts/api-ownership.json."""
    path, best = root / "contracts/api-ownership.json", {}
    rows = json.loads(path.read_text()).get("endpoints", []) if path.exists() else []
    for row in rows:
        module, version = owner(str(row.get("endpoint", "")), policy), str(row.get("version", ""))
        key = tuple(int(part) for part in version.split(".") if part.isdigit())
        if module and key and key > best.get(module, ((), ""))[0]:
            best[module] = (key, version)
    return {module: version for module, (_, version) in best.items()}


def hook_links(root: Path, policy: dict, versions: dict) -> list[dict]:
    """Document event subscriptions to a domain record type of another writer."""
    records, links = domain_records(policy), {}
    for hooks in sorted(root.glob("apps/*/*/hooks.py")):
        app = hooks.parent.name
        try:
            tree = ast.parse(hooks.read_text(), filename=str(hooks))
            project = hooks.parents[1] / "pyproject.toml"
            pyproject = tomllib.loads(project.read_text()) if project.exists() else {}
        except (SyntaxError, ValueError, OSError):
            continue  # scan() already reports a file it cannot read.
        values = {
            node.targets[-1].id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.targets[-1], ast.Name)
        }
        try:
            required = set(ast.literal_eval(values.get("required_apps", ast.List(elts=[]))))
        except ValueError:
            required = set()
        events = values.get("doc_events")
        ranges = pyproject.get("tool", {}).get("bench", {}).get("frappe-dependencies", {})
        for key, methods in zip(events.keys, events.values) if isinstance(events, ast.Dict) else ():
            domain = records.get(literal(key))
            if not domain or not isinstance(methods, ast.Dict):
                continue
            functions = []
            for node in methods.values:
                with contextlib.suppress(ValueError):
                    paths = ast.literal_eval(node)
                    functions.extend([paths] if isinstance(paths, str) else paths)
            producer, producer_app = domain["writer"], domain["writer"].split(".")[0]
            for function in functions:
                consumer = owner(function, policy) or app
                if consumer == producer:
                    continue
                row = links.setdefault(
                    (producer, consumer, domain["name"]),
                    {
                        "producer": producer,
                        "consumer": consumer,
                        "domain": domain["name"],
                        "direction": "producer_notifies_consumer",
                        "contract_version": ranges.get(producer_app) or versions.get(producer),
                        "optional": producer_app != app and producer_app not in required,
                        "translation": [],
                        "source": f"{hooks.relative_to(root).as_posix()}:{key.lineno}",
                    },
                )
                row["translation"] = sorted({*row["translation"], function})
    return list(links.values())


def context_map(root: Path, policy: dict) -> list[dict]:
    """Producer, consumer, direction, contract version, optionality and translation boundary.

    A module link is a declared dependency. Its translation boundary is the consumer files that
    really reach the producer; an empty list means declared but unused.
    """
    files, versions = scan(root, policy)[1], contract_versions(root, policy)
    writers = {}
    for name, domain in sorted(policy.get("domains", {}).items()):
        writers.setdefault(domain.get("writer"), name)
    links = [
        {
            "producer": producer,
            "consumer": consumer,
            "domain": writers.get(producer),
            "direction": "consumer_calls_producer",
            "contract_version": versions.get(producer),
            "optional": False,
            "translation": sorted(
                entry["path"]
                for entry in files
                if entry["owner"] == consumer and producer in entry["modules"]
            ),
            "source": "dev/module-boundaries.json",
        }
        for consumer, producers in sorted(policy["modules"].items())
        for producer in sorted(producers)
    ]
    return links + hook_links(root, policy, versions)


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
    ddd = ddd_check(root, policy)[1]
    return {
        "summary": {
            "ddd": ddd_summary(ddd),
            "files": len(files),
            "unowned": owners.get("unowned", 0),
            "owners": dict(sorted(owners.items())),
            "layers": dict(sorted(layers.items())),
            "skipped": dict(sorted(reasons.items())),
            "violations": len(violations),
        },
        "ddd": ddd,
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
    parser.add_argument(
        "--context-map", action="store_true", help="print the context map of modules and domains as JSON"
    )
    args = parser.parse_args(argv)
    try:
        policy = json.loads(args.policy.read_text())
        if args.context_map:
            print(json.dumps({"links": context_map(args.root.resolve(), policy)}, indent=2, sort_keys=True))
            return 0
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
    if "ddd" in policy and first_party_apps(args.root.resolve()):
        counts = ddd_summary(ddd_check(args.root.resolve(), policy)[1])
        print(
            f"DDD criteria: {counts['evidence']} evidence, "
            f"{counts['not_applicable']} not applicable, {counts['debt']} debt"
        )
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
