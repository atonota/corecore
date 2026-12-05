"""Compare the API ownership registry with the whitelisted methods in the apps (G-126).

Every whitelisted method and every `override_whitelisted_methods` entry in `apps/` needs one
record in `contracts/api-ownership.json`. A record names the endpoint, owner app and file, owner
team, status and version. Methods and access must match the decorator in the code. An endpoint
without a record, or a record without an endpoint, makes the check fail. One endpoint overridden by
two apps fails too, and so does an override hook the check cannot read.

Run: python3 -I dev/api_ownership/registry_check.py .
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "security"))

from endpoints import (  # noqa: E402
    frappe_names,
    guest_access,
    is_whitelist,
    read_tree,
)

REGISTRY = "contracts/api-ownership.json"
STATUSES = ("upstream-ready", "new-custom", "upstream-patch")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
ENDPOINT_FIELDS = ("app", "file", "owner_team", "status", "version")
OVERRIDE_FIELDS = ("target", "app", "owner_team", "status", "version")
HOOK = "override_whitelisted_methods"


def decorator_methods(decorator: ast.expr) -> list[str]:
    if not isinstance(decorator, ast.Call):
        return ["unknown"]
    methods_node = next(
        (keyword.value for keyword in decorator.keywords if keyword.arg == "methods"),
        decorator.args[2] if len(decorator.args) > 2 else None,
    )
    if methods_node is None:
        return ["unspecified"]
    if isinstance(methods_node, (ast.List, ast.Tuple)) and all(
        is_text(method) for method in methods_node.elts
    ):
        return [method.value for method in methods_node.elts] or ["empty"]
    return ["unknown"]


def scan(apps: Path) -> tuple[dict, dict, list[str]]:
    """Return whitelisted methods, overrides and read errors found in the app sources."""
    endpoints = {}
    overrides = {}
    overriding_apps = {}
    errors = []
    if not apps.is_dir():
        return endpoints, overrides, [f"Application directory not found: {apps}"]
    for path in sorted(apps.rglob("*.py")):
        relative = path.relative_to(apps)
        if (
            len(relative.parts) < 3
            or path.name.startswith("test_")
            or any(part.startswith(".") for part in relative.parts)
        ):
            continue
        try:
            tree = read_tree(path)
        except (OSError, SyntaxError, UnicodeError) as error:
            errors.append(f"Could not read {relative}: {error}")
            continue
        file = (Path("apps") / relative).as_posix()
        imports = relative.with_suffix("").parts[1:]
        module = ".".join(imports[:-1] if path.name == "__init__.py" else imports)
        module_names = scope_frappe_names(tree)
        for name, statement, (modules, decorators) in scoped_definitions(tree, module_names, module_names):
            for decorator in statement.decorator_list:
                if is_whitelist(decorator, modules, decorators):
                    access = {True: "guest", False: "authenticated", None: "unknown"}
                    endpoints[f"{module}.{name}"] = {
                        "app": relative.parts[0],
                        "file": file,
                        "methods": decorator_methods(decorator),
                        "access": access[guest_access(decorator)],
                    }
        if path.name == "hooks.py":
            file_overrides, unreadable_lines = hook_overrides(tree)
            for line in unreadable_lines:
                errors.append(f"{file}: {HOOK} cannot be read on line {line}. Write it as one dict of text.")
            for name, target in file_overrides.items():
                overriding_apps.setdefault(name, []).append(relative.parts[0])
                overrides[name] = {"app": relative.parts[0], "target": target}
    for name, apps_for_name in sorted(overriding_apps.items()):
        if len(apps_for_name) > 1:
            errors.append(f"{name} is overridden by more than one app: {', '.join(apps_for_name)}.")
    return endpoints, overrides, errors


FUNCTION_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def scope_frappe_names(scope: ast.AST) -> tuple[set[str], set[str]]:
    """Return the frappe module and decorator names imported in one module or class body.

    The search goes into `try`, `if` and other blocks, so `try: import frappe` cannot hide a
    whitelisted method. It does not go into functions or nested classes. A name imported there
    lives in that scope only and cannot decorate a function of this scope.
    """
    imports = []
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(node)
        elif not isinstance(node, (*FUNCTION_SCOPES, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))
    modules, decorators, _ = frappe_names(ast.Module(body=imports, type_ignores=[]))
    if any(
        alias.asname is None and alias.name.startswith("frappe.")
        for node in imports
        if isinstance(node, ast.Import)
        for alias in node.names
    ):
        # `import frappe.sessions` binds the name `frappe` too.
        modules.add("frappe")
    return modules, decorators


def scoped_definitions(node: ast.AST, module_names: tuple, names: tuple, prefix: str = ""):
    """Yield each function like `definitions`, with the frappe names its decorators can see.

    A decorator runs in the scope around the function. At module level it sees the module
    imports. In a class body it sees the module imports and the imports of that class body.
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + child.name, child, names
        elif isinstance(child, ast.ClassDef):
            class_names = scope_frappe_names(child)
            visible = tuple(outer | inner for outer, inner in zip(module_names, class_names))
            yield from scoped_definitions(child, module_names, visible, f"{prefix}{child.name}.")
        else:
            yield from scoped_definitions(child, module_names, names, prefix)


def hook_overrides(tree: ast.Module) -> tuple[dict[str, str], list[int]]:
    """Return the overrides of one hooks file and the lines the check cannot read.

    The check reads three top-level forms: a dict assignment, an annotated dict assignment and
    `override_whitelisted_methods["name"] = "target"`. Every other use of the name is unreadable,
    so that an override cannot stay out of the registry unseen. An import of the name, a star
    import and the name written as text are unreadable too.
    """
    found = {}
    unreadable_lines = set()
    readable_names = set()
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, assigned = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign):
            target, assigned = statement.target, statement.value
        else:
            continue
        if is_hook_name(target):
            readable_names.add(target)
            if assigned is None:
                continue
            pairs = text_pairs(assigned)
            if pairs is None:
                unreadable_lines.add(statement.lineno)
            else:
                found = dict(pairs)
        elif isinstance(target, ast.Subscript) and is_hook_name(target.value):
            readable_names.add(target.value)
            if is_text(target.slice) and is_text(assigned):
                found[target.slice.value] = assigned.value
            else:
                unreadable_lines.add(statement.lineno)
    for node in ast.walk(tree):
        if node not in readable_names and brings_in_hook(node):
            unreadable_lines.add(node.lineno)
    return found, sorted(unreadable_lines)


def is_hook_name(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == HOOK


def brings_in_hook(node: ast.AST) -> bool:
    """Tell whether a node can set the hook in a way the check does not read.

    Examples: `from .settings import override_whitelisted_methods`, `from .settings import *`,
    `globals()["override_whitelisted_methods"] = {...}` and `def override_whitelisted_methods()`.
    Comments and docstrings that only mention the name are not nodes of this kind.
    """
    if is_hook_name(node):
        return True
    if isinstance(node, ast.ImportFrom):
        return any(alias.name == "*" or (alias.asname or alias.name) == HOOK for alias in node.names)
    if isinstance(node, ast.Import):
        return any((alias.asname or alias.name.split(".")[0]) == HOOK for alias in node.names)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name == HOOK
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return HOOK in node.names
    if isinstance(node, ast.Attribute):
        return node.attr == HOOK
    if isinstance(node, ast.keyword):
        return node.arg == HOOK
    return isinstance(node, ast.Constant) and node.value == HOOK


def is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def text_pairs(node: ast.AST):
    """Return the (name, target) pairs of a dict of text, or None when a part is not plain text."""
    if not isinstance(node, ast.Dict):
        return None
    if not all(is_text(part) for part in (*node.keys, *node.values)):
        return None
    return [(upstream.value, replacement.value) for upstream, replacement in zip(node.keys, node.values)]


def records(registry: dict, section: str, fields: tuple, errors: list[str]) -> dict:
    records_by_endpoint = {}
    entries = registry.get(section)
    if not isinstance(entries, list):
        errors.append(f"{REGISTRY}: '{section}' must be a list.")
        return records_by_endpoint
    for entry in entries:
        name = entry.get("endpoint") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{REGISTRY}: a '{section}' record has no endpoint name.")
            continue
        if name in records_by_endpoint:
            errors.append(f"{name} is registered twice.")
            continue
        records_by_endpoint[name] = entry
        for field in fields:
            field_text = entry.get(field)
            if not isinstance(field_text, str) or not field_text.strip():
                errors.append(f"{name}: {field} is missing or empty.")
        if entry.get("status") not in STATUSES:
            errors.append(f"{name}: status must be one of {', '.join(STATUSES)}.")
        if isinstance(entry.get("version"), str) and not VERSION.match(entry["version"]):
            errors.append(f"{name}: version must look like 1.2.3.")
    return records_by_endpoint


def compare(found: dict, registered: dict, keys: tuple, errors: list[str]) -> None:
    for name in sorted(found.keys() - registered.keys()):
        errors.append(f"{name} is not in the API ownership registry ({REGISTRY}).")
    for name in sorted(registered.keys() - found.keys()):
        errors.append(f"{name} is registered but not whitelisted in the apps.")
    for name in sorted(found.keys() & registered.keys()):
        for key in keys:
            expected = found[name][key]
            actual = registered[name].get(key)
            if key == "methods" and not isinstance(actual, list):
                errors.append(f"{name}: methods in the registry must be a list of text, not {actual!r}.")
                continue
            if actual != expected:
                errors.append(f"{name}: {key} is {actual!r} in the registry but {expected!r} in the code.")


def check(backend: Path) -> list[str]:
    path = backend / REGISTRY
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [f"{REGISTRY} is missing."]
    except (OSError, ValueError) as error:
        return [f"Could not read {REGISTRY}: {error}"]
    if not isinstance(registry, dict):
        return [f"{REGISTRY} must be a JSON object."]

    found_endpoints, found_overrides, errors = scan(backend / "apps")
    endpoints = records(registry, "endpoints", ENDPOINT_FIELDS, errors)
    overrides = records(registry, "overrides", OVERRIDE_FIELDS, errors)
    compare(found_endpoints, endpoints, ("app", "file", "methods", "access"), errors)
    compare(found_overrides, overrides, ("app", "target"), errors)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("backend", type=Path, help="Backend directory")
    args = parser.parse_args()
    errors = check(args.backend)
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print(f"{REGISTRY} matches every whitelisted method and override.")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
