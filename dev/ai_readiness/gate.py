"""Check the backend's AI readiness without importing application code."""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from contracts import METHOD_PATH, PUBLIC_METHOD, operations
from ai_coverage import Coverage
from dependencies import FRAPPE_VERSION, dependency_checks
from forbidden_name import (
    find_path_code,
    git_output,
    match_lines,
    redact_path,
    require_git_executable,
    tracked_findings,
)
from hook_validation import (
    HOOK_RULES,
    hook_module_write_lines,
    import_lines,
    invalid_hook_uses,
    load_time_write_lines,
    node_names,
    opaque_hook_lines,
    scheduled_name_hits,
    scheduler_write_lines,
    undeclared_hook_lines,
)
from scheduler_allow_list import ALLOWED_HOOK_WRITES, ALLOWED_NAMES
from shellcheck_step import run_shellcheck
from source import (
    FUNCTIONS,
    assignments,
    imports,
    mapping,
    qualified,
    resolve,
    scope_nodes,
    sql_calls,
    stable_bindings,
    string,
    tool_declarations,
    walk,
)
from sdk_source_language import sdk_source_language_checks
from translations import translation_checks

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "security"))
# Reuse the sibling endpoint checker after adding its directory for direct CLI execution.
from endpoints import definitions, frappe_names, is_whitelist  # noqa: E402

PROVIDERS = {
    "anthropic",
    "azure.ai.openai",
    "cohere",
    "genai",
    "google.genai",
    "google.generativeai",
    "groq",
    "huggingface_hub",
    "langchain",
    "litellm",
    "llama_index",
    "mistralai",
    "ollama",
    "openai",
    "replicate",
    "together",
    "transformers",
    "vertexai",
}
MODEL = re.compile(
    r"(?<![\w-])(?:gpt|claude|gemini|llama|mistral|mixtral|deepseek|qwen)"
    r"(?:[0-9][a-z0-9_.:-]*|[-_:](?=[a-z0-9_.:-]*[0-9])[a-z0-9][a-z0-9_.:-]*"
    r"|[-_](?:[a-z0-9]+[-_])*(?:sonnet|haiku|opus|latest)\b)"
    r"|(?<![\w-])command-r(?:-plus)?(?![\w-])"
    r"""|(?<![\w-])o[134](?:-mini|-preview|-pro)(?![\w-])|(?<=['"])o[134](?=['"])""",
    re.IGNORECASE,
)
LAYOUT_FIELDS = {"Section Break", "Column Break", "Tab Break"}
MODEL_ASSETS = {
    ".js",
    ".mjs",
    ".cjs",
    ".jsx",
    ".ts",
    ".tsx",
    ".json",
    ".yaml",
    ".yml",
    ".html",
    ".sql",
    ".toml",
}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str
    severity: str = "error"
    owner: str | None = None


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def module_name(path, root):
    parts = list(path.relative_to(root / "apps").with_suffix("").parts)
    if len(parts) > 1:
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def source_files(directory, emit, *, exclude=frozenset()):
    def unreadable(error):
        emit(Path(error.filename), 1, "input", "Could not list source directory.")

    if directory.is_symlink():
        emit(directory, 1, "input", "Cannot inspect symbolic link.")
        return
    for current, folders, files in os.walk(directory, onerror=unreadable):
        base = Path(current)
        folders[:] = sorted(
            name
            for name in folders
            if not name.startswith(".") and name != "node_modules" and base / name not in exclude
        )
        files = [name for name in files if base / name not in exclude]
        for name in [*folders, *sorted(files)]:
            path = base / name
            if path.is_symlink():
                emit(path, 1, "input", "Cannot inspect symbolic link.")
            elif name in files and path.is_file():
                yield path


def matches(name, prefix):
    return name == prefix or name.startswith(prefix + ".")


def test_module(module):
    return any(part in {"test", "tests"} or part.startswith("test_") for part in module.split("."))


def imported_aliases(nodes, package):
    aliases = {}
    for item in nodes:
        for alias, name in imports(item, package):
            if not isinstance(item, ast.Import) or "." not in name or alias != name.split(".")[0]:
                aliases[alias] = name
    return aliases


def test_classes(sources):
    bases = {
        "unittest.TestCase",
        "unittest.IsolatedAsyncioTestCase",
        "frappe.tests.classes.IntegrationTestCase",
        "frappe.tests.classes.integration_test_case.IntegrationTestCase",
        "frappe.tests.classes.unit_test_case.UnitTestCase",
        "frappe.tests.classes.UnitTestCase",
        "frappe.tests.test_api.FrappeAPITestCase",
        "frappe.tests.utils.FrappeTestCase",
        "frappe.tests.FrappeTestCase",
        "frappe.tests.IntegrationTestCase",
        "frappe.tests.UnitTestCase",
    }
    classes = {}
    for module, (_, _, tree, _, _, package) in sources.items():
        aliases = imported_aliases(scope_nodes(tree.body), package)
        for item in tree.body:
            if isinstance(item, ast.ClassDef):
                parents = set()
                for base in item.bases:
                    name = qualified(base, aliases)
                    if isinstance(base, ast.Name) and name == base.id:
                        name = f"{module}.{name}"
                    parents.add(name)
                classes[f"{module}.{item.name}"] = (module, item, parents)
    tests = {}
    while new := {
        name: (module, item)
        for name, (module, item, parents) in classes.items()
        if name not in bases and parents & bases
    }:
        bases.update(new)
        for module, item in new.values():
            tests.setdefault(module, set()).add(item)
    return tests


def model_checks(path, source, emit, excluded=(), tree=None):
    intervals = [(item.lineno, item.end_lineno) for item in excluded]
    for line, text in enumerate(source.splitlines(), 1):
        if any(first <= line <= last for first, last in intervals):
            continue
        if MODEL.search(text):
            emit(path, line, "model", "Keep model names in the registry.")
    if tree is not None:
        for item in walk(tree, excluded):
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                if MODEL.search(f'"{item.value}"'):
                    emit(path, item.lineno, "model", "Keep model names in the registry.")


def whitelist_checks(tree, bindings, module, path, emit):
    modules, decorators, _ = frappe_names(tree)

    def whitelisted(node):
        return any(is_whitelist(dec, modules | {"frappe"}, decorators) for dec in node.decorator_list)

    exposed = {}
    functions = dict(definitions(tree))
    for name, fn in list(functions.items()):
        if whitelisted(fn):
            exposed[f"{module}.{name}"] = path, fn.lineno
        nested = [
            item
            for item in ast.walk(fn)
            if item is not fn and isinstance(item, FUNCTIONS) and whitelisted(item)
        ]
        if nested:
            returned = {
                item.value.id
                for item in scope_nodes(fn.body)
                if isinstance(item, ast.Return) and isinstance(item.value, ast.Name)
            }
            exports = [
                (export, value)
                for export, value in bindings.items()
                if any(item.name in returned for item in nested)
                and isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == name
            ]
            for export, value in exports:
                exposed[f"{module}.{export}"] = path, value.lineno
                functions[export] = fn
            if not exports:
                for item in nested:
                    emit(
                        path,
                        item.lineno,
                        "endpoint",
                        "Cannot resolve nested whitelisted function to a module export.",
                    )
    for name, value in bindings.items():
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Call)
            and is_whitelist(value.func, modules | {"frappe"}, decorators)
        ):
            exposed[f"{module}.{name}"] = path, value.lineno
    if test_module(module):
        for name, (_, line) in exposed.items():
            emit(path, line, "test-endpoint", f"Test function is whitelisted: {name}.")
    return functions, exposed


def runtime_whitelist_checks(tree, bindings, path, emit):
    modules, decorators, _ = frappe_names(tree)
    documented = set(bindings.values())
    for item in ast.walk(tree):
        if (
            isinstance(item, ast.Call)
            and item not in documented
            and isinstance(item.func, ast.Call)
            and is_whitelist(item.func, modules | {"frappe"}, decorators)
        ):
            emit(path, item.lineno, "endpoint", "Cannot resolve runtime whitelist registration.")


def doctype_checks(path, emit):
    source = path.read_text(encoding="utf-8")
    try:
        document = json.loads(source)
    except json.JSONDecodeError as error:
        emit(path, error.lineno, "input", "Invalid JSON file.")
        return None
    records = document if isinstance(document, list) else [document]
    for record in records:
        if not isinstance(record, dict):
            continue
        record_type = record.get("doctype")
        if record_type in ("Auto Repeat", "Auto Email Report"):
            emit(path, 1, "scheduler", f"Scheduled {record_type} is forbidden.")
        elif record_type == "Scheduled Job Type":
            emit(path, 1, "scheduler", "Scheduled Job Type fixture is forbidden.")
        elif record_type == "Server Script" and record.get("script_type") == "Scheduler Event":
            emit(path, 1, "scheduler", "Scheduled Server Script is forbidden.")
        elif record_type == "Server Script" and "Scheduled Job Log" in (
            record.get("reference_doctype"),
            record.get("doctype_event"),
        ):
            emit(path, 1, "scheduler", "Server Script on the scheduled job log is forbidden.")
        elif record_type == "Notification" and record.get("event") in ("Days Before", "Days After"):
            emit(path, 1, "scheduler", "Date based Notification is forbidden.")
    if not isinstance(document, dict) or document.get("doctype") != "DocType":
        return document
    if not has_text(document.get("description")):
        emit(path, 1, "doctype", "DocType description is missing.")
    fields = document.get("fields", [])
    if not isinstance(fields, list):
        emit(path, 1, "input", "DocType fields must be a list.")
        return document
    for field in fields:
        if not isinstance(field, dict):
            emit(path, 1, "input", "DocType field must be an object.")
            continue
        if field.get("fieldtype") in LAYOUT_FIELDS or has_text(field.get("description")):
            continue
        fieldname = field.get("fieldname", "")
        key = re.search(r'"fieldname"\s*:\s*' + re.escape(json.dumps(fieldname)), source)
        line = source.count("\n", 0, key.start()) + 1 if key else 1
        emit(path, line, "doctype", f"Field {fieldname!r} needs a description.")
    return document


def boundary_policy(root):
    """Resolve the owner of the public AI and MCP endpoints from repository policy."""
    dev = root / "dev"
    current = dev / "module-boundaries.json"
    policy = current if current.exists() else dev / "module-boundaries.json"
    if not policy.exists() and not (root / "apps/platform_core").exists():
        return policy, {}, set()
    data = json.loads(policy.read_text(encoding="utf-8"))
    owners = data.get("path_owners") if isinstance(data, dict) else None
    if not isinstance(owners, dict):
        raise ValueError("Module boundary policy has no path owners.")
    if (root / "apps/platform_core").exists() and not any(
        owners.get(endpoint) for endpoint in ("platform_core.api.ai", "platform_core.api.mcp")
    ):
        raise ValueError("Module boundary policy has no platform AI owner.")
    ai_paths = {
        endpoint: owner for endpoint, owner in owners.items() if endpoint.endswith((".api.ai", ".api.mcp"))
    }
    if any(not isinstance(prefix, str) or not METHOD_PATH.fullmatch(prefix) for prefix in ai_paths.values()):
        raise ValueError("Module boundary policy has an invalid AI owner.")
    providers = data.get("forbidden_imports", [])
    if not isinstance(providers, list) or any(not has_text(name) for name in providers):
        raise ValueError("Module boundary policy has invalid forbidden imports.")
    return policy, ai_paths, set(providers)


ENFORCED_NAMING_RULES = {
    "naming.legacy-name",
    "naming.module-name",
    "naming.translation-binding",
    "naming.turkish-name",
}


def naming_checks(root, findings):
    policy = root / "dev/naming/enforcement.json"
    try:
        if policy.resolve() != policy:
            raise ValueError("Naming enforcement policy must be an in-tree file.")
        config = json.loads(policy.read_text(encoding="utf-8"))
        mode = config.get("mode") if isinstance(config, dict) else None
        if mode not in ("advisory", "enforce"):
            raise ValueError("Invalid naming enforcement mode.")
        source = "file"
    except FileNotFoundError:
        mode, source = "advisory", "default"
    except (OSError, RuntimeError, ValueError):
        findings.add(
            Finding(
                "dev/naming/enforcement.json",
                1,
                "naming-config",
                "Cannot read naming enforcement mode. Expected advisory or enforce.",
            )
        )
        return {"naming": "fail", "naming_mode": None, "naming_mode_source": "invalid"}

    naming = naming_findings(root)
    checks = {"naming": "not_run", "naming_mode": mode, "naming_mode_source": source}
    if naming is None:
        if mode == "enforce":
            findings.add(
                Finding(
                    "dev/naming/enforcement.json",
                    1,
                    "naming-config",
                    "Naming enforce mode requires the naming checker.",
                )
            )
            checks["naming"] = "fail"
        return checks

    checks["naming"] = "pass"
    for finding in naming:
        if finding.rule == "naming" or (mode == "enforce" and finding.rule in ENFORCED_NAMING_RULES):
            findings.add(finding)
            checks["naming"] = "fail"
        else:
            findings.add(replace(finding, severity="warning"))
            if checks["naming"] == "pass":
                checks["naming"] = "warn"
    return checks


def naming_findings(root: Path) -> list[Finding] | None:
    checker = root / "dev/naming/check_names.py"
    relative = checker.relative_to(root).as_posix()
    if not checker.exists() and not checker.is_symlink():
        return None
    if not checker.is_file() or checker.resolve() != checker:
        return [Finding(relative, 1, "naming", "Naming checker must be a regular in-tree file.")]
    try:
        result = subprocess.run(
            # The checker scans the repository root itself. Its paths are relative to that root.
            [sys.executable, "-I", "-B", str(checker), "--root", str(root),
             "--json", "--include-source-text"],
            cwd=root,
            capture_output=True,
            text=True,
            # This is the full-tree pass, including source text, on a shared CI host.
            timeout=180,
            check=False,
        )
        if result.returncode not in {0, 1}:
            raise ValueError("Naming checker returned an unexpected status.")
        records = json.loads(result.stdout)
        if not isinstance(records, list) or bool(records) != bool(result.returncode):
            raise ValueError("Naming checker returned inconsistent findings.")
        findings = []
        for record in records:
            path, line, rule, message = (record[key] for key in ("path", "line", "rule", "message"))
            if (
                not isinstance(path, str)
                or not path
                or Path(path).is_absolute()
                or ".." in Path(path).parts
                or type(line) is not int
                or line < 1
                or not isinstance(rule, str)
                or not rule
                or not isinstance(message, str)
                or not message.strip()
            ):
                raise ValueError("Naming checker returned an invalid finding.")
            findings.append(Finding(path, line, f"naming.{rule}", message))
        return findings
    except subprocess.TimeoutExpired:
        return [Finding(relative, 1, "naming", "Naming checker exceeded its time limit.")]
    except (KeyError, OSError, TypeError, ValueError):
        return [Finding(relative, 1, "naming", "Naming checker could not complete.")]


# The only approved scheduler_events registration. Decision: 25 November 2026 (AJA-600, G-10).
# Reason: the product's own Frappe scheduler fetches the Turkish lira rate once a day; no system
# cron is involved. The entry names one hooks file, one event and one exact function. Every other
# scheduler_events registration stays forbidden. SecOps review of this entry is required.
SCHEDULER_EXCEPTION = ("apps/press_tr/press_tr/hooks.py", "daily", "press_tr.exchange_rates.update_rate")
if not METHOD_PATH.fullmatch(SCHEDULER_EXCEPTION[2]):
    raise SystemExit("SCHEDULER_EXCEPTION must name one exact function.")


def approved_scheduler(relative, tree):
    """Accept only the exact literal declaration named by SCHEDULER_EXCEPTION."""
    hooks, event, function = SCHEDULER_EXCEPTION
    if relative != hooks:
        return False
    declarations = [
        statement
        for statement in tree.body
        if isinstance(statement, ast.Assign)
        and len(statement.targets) == 1
        and isinstance(statement.targets[0], ast.Name)
        and statement.targets[0].id == "scheduler_events"
    ]
    if len(declarations) != 1:
        return False
    target = declarations[0].targets[0]
    if any(
        node is not target and "scheduler_events" in node_names(node)
        or isinstance(node, ast.Attribute) and node.attr == "scheduler_events"
        for node in ast.walk(tree)
    ):
        return False
    events = declarations[0].value
    if not isinstance(events, ast.Dict) or len(events.keys) != 1:
        return False
    key, jobs = events.keys[0], events.values[0]
    return (
        isinstance(key, ast.Constant)
        and key.value == event
        and isinstance(jobs, (ast.List, ast.Tuple))
        and len(jobs.elts) == 1
        and isinstance(jobs.elts[0], ast.Constant)
        and jobs.elts[0].value == function
    )


def hooks_file(path):
    """A module named hooks is one hooks.py file or one hooks/__init__.py package file."""
    return path.name == "hooks.py" or path.name == "__init__.py" and path.parent.name == "hooks"


def app_hooks_file(relative):
    """Frappe loads only <app>.hooks. That module is apps/<app>/<package>/hooks.py.

    The hooks/__init__.py package form and the apps/<app>/src/<package> layout name the same module.
    """
    parts = (relative or "").split("/")
    if parts[-2:] == ["hooks", "__init__.py"]:
        parts[-2:] = ["hooks.py"]
    if len(parts) == 5 and parts[2] == "src":
        del parts[2]
    return len(parts) == 4 and parts[0] == "apps" and parts[3] == "hooks.py"


def app_package_file(relative):
    """The app package start is apps/<app>/<package>/__init__.py. It runs before <app>.hooks."""
    parts = (relative or "").split("/")
    if len(parts) == 5 and parts[2] == "src":
        del parts[2]
    return len(parts) == 4 and parts[0] == "apps" and parts[3] == "__init__.py"


HOOK_FORM = "Use explicit hook declarations instead of dynamic namespace changes."
HOOK_IMPORT = "A hooks file and an app package __init__.py may not import anything."


def load_time_form_checks(path, dynamic, imported, emit):
    """Report each line once. An import line names the import rule."""
    for line in sorted(dynamic | imported):
        emit(path, line, "hook-dynamic", HOOK_IMPORT if line in imported else HOOK_FORM)


def load_time_modules(roots, dependencies):
    """Return the modules that run while the root modules load, through static imports."""
    seen, pending = set(), set(roots) & dependencies.keys()
    while pending:
        seen |= pending
        names = {name for module in pending for name in dependencies[module]}
        pending = {
            module
            for module in dependencies.keys() - seen
            if any(matches(name, module) for name in names)
        }
    return seen


def hook_checks(path, tree, bindings, emit, relative=None, imported=frozenset()):
    dynamic = opaque_hook_lines(tree)
    if app_hooks_file(relative):
        dynamic |= undeclared_hook_lines(tree)
    load_time_form_checks(path, dynamic, imported, emit)
    for name, line in invalid_hook_uses(tree):
        emit(path, line, HOOK_RULES[name], f"{name} must use one direct top-level assignment.")

    scheduler = "scheduler_events" in bindings or any(
        isinstance(item, ast.Name)
        and isinstance(item.ctx, ast.Store)
        and item.id == "scheduler_events"
        or any(alias == "scheduler_events" for alias, _ in imports(item, "hooks"))
        for item in ast.walk(tree)
    )
    if scheduler and not approved_scheduler(relative, tree):
        emit(path, 1, "scheduler", "Scheduler registration is forbidden.")

    registrations = {}
    if "ai_tools" in bindings:
        value = resolve(bindings["ai_tools"], bindings)
        entries = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
        for entry in entries:
            name = string(entry, bindings)
            if name and METHOD_PATH.fullmatch(name):
                registrations[name] = path, entry.lineno
            else:
                emit(path, entry.lineno, "sql", "Cannot resolve AI tool hook.")
    overrides = {}
    if "override_whitelisted_methods" in bindings:
        value = bindings["override_whitelisted_methods"]
        entries = mapping(value, bindings)
        if entries is None:
            emit(path, value.lineno, "endpoint", "Cannot resolve whitelist overrides.")
        for public, entry in (entries or {}).items():
            entries = entry.elts if isinstance(entry, (ast.List, ast.Tuple)) else [entry]
            for target in entries:
                name = string(target, bindings)
                if name and METHOD_PATH.fullmatch(name) and PUBLIC_METHOD.fullmatch(public):
                    overrides.setdefault(public, []).append((name, path, target.lineno))
                else:
                    emit(path, target.lineno, "endpoint", "Cannot resolve whitelist override target.")
    return registrations, overrides


def provider_checks(path, tree, package, aliases, bindings, providers, emit):
    for item in ast.walk(tree):
        names = [name for _, name in imports(item, package)]
        if isinstance(item, ast.Call) and qualified(item.func, aliases) in {
            "__import__",
            "builtins.__import__",
            "importlib.import_module",
            "frappe.get_attr",
            "frappe.get_module",
        }:
            argument = (
                item.args[0]
                if item.args
                else next((keyword.value for keyword in item.keywords if keyword.arg == "name"), None)
            )
            name = string(argument, bindings)
            if name:
                names.append(name)
        for name in names:
            if any(matches(name, provider) or name.startswith(provider + "_") for provider in providers):
                emit(path, item.lineno, "provider", f"Provider import is forbidden: {name}.")


def resolve_app_export(name, functions, reexports):
    app = name.partition(".")[0]
    visited = set()
    while name not in functions and name in reexports and name not in visited:
        visited.add(name)
        name = reexports[name]
        if name.partition(".")[0] != app:
            return None
    return name if name in functions else None


def tool_helper_names(body, module, package, inherited_aliases):
    nodes = list(scope_nodes(body))
    aliases = inherited_aliases | imported_aliases(nodes, package)
    for item in nodes:
        if isinstance(item, FUNCTIONS):
            signature = [item.args, *item.decorator_list]
            yield from tool_helper_names(signature, module, package, aliases)
        if isinstance(item, (*FUNCTIONS, ast.ClassDef)):
            yield from tool_helper_names(item.body, module, package, aliases)
        if isinstance(item, ast.Lambda):
            yield from tool_helper_names([item.args, item.body], module, package, aliases)
        if isinstance(item, (ast.Name, ast.Attribute)) and isinstance(item.ctx, ast.Load):
            name = qualified(item, aliases)
            if isinstance(item, ast.Name) and name == item.id:
                name = f"{module}.{name}"
            yield name


TOOL_FIELDS = {
    "name",
    "description",
    "arguments",
    "kind",
    "roles",
    "destructive",
    "billable",
    "handler",
    "preview",
    "prepare",
    "versioned",
    "risk_level",
    "specialist",
    "non_goals",
    "connection_type",
    "output_schema",
    "max_risk_level",
    "identity_propagation",
    "license",
    "version",
    "data_destination",
    "timeout_seconds",
    "max_cost",
    "fallback_specialist",
    "enabled",
}


def tool_function(name, functions, sources, reexports):
    target = resolve_app_export(name, functions, reexports)
    if target is None:
        return None
    module, fn = functions[target]
    _, _, tree, _, _, _ = sources[module]
    if fn not in tree.body or target != f"{module}.{fn.name}":
        return None
    index = tree.body.index(fn)
    return None if binding_changes(tree.body[index + 1 :], fn.name) else target


def preview_uses_execution(callbacks, functions, sources, reexports):
    preview = callbacks.get("preview")
    handler = callbacks.get("handler")
    if preview is None or handler is None:
        return False
    module, fn = functions[preview]
    _, _, tree, _, _, package = sources[module]
    aliases = imported_aliases(tree.body, package)
    return any(
        resolve_app_export(name, functions, reexports) == handler
        for name in tool_helper_names(fn.body, module, package, aliases)
    )


def tool_registration_checks(registered, functions, sources, reexports, endpoints, emit, roles):
    """Check `ai_tools` declarations. `roles` receives each resolved function's tool role."""
    targets = {}
    for name, (hook, line) in registered.items():
        function = tool_function(name, functions, sources, reexports)
        if function is None:
            emit(hook, line, "ai-tool", f"No callable registration function for {name}.")
            continue
        targets[function] = hook, line
        roles.setdefault(function, "registration")
        module, fn = functions[function]
        path, _, tree, _, _, _ = sources[module]
        if not has_text(ast.get_docstring(fn)):
            emit(path, fn.lineno, "ai-tool", f"Registration function {name} needs a docstring.")
        for entry_line, entry, names in tool_declarations(fn, stable_bindings(tree.body)):
            if not entry or "handler" not in entry:
                emit(path, entry_line, "ai-tool", "Cannot resolve AI tool declaration and handler.")
                continue
            if entry.keys() - TOOL_FIELDS:
                emit(path, entry_line, "ai-tool", "AI tool declaration contains unsupported fields.")
            if not has_text(string(entry.get("description"), names)):
                emit(path, entry_line, "ai-tool", "AI tool needs a non-empty description.")
            kind = string(entry.get("kind"), names)
            if kind not in {"read", "write"}:
                emit(path, entry_line, "ai-tool", "AI tool kind must be read or write.")
            callbacks = {}
            for key in ("handler", "preview", "prepare"):
                if key not in entry:
                    continue
                value = string(entry[key], names)
                callback = (
                    tool_function(value, functions, sources, reexports)
                    if value and METHOD_PATH.fullmatch(value)
                    else None
                )
                if callback is None:
                    emit(
                        path,
                        entry[key].lineno,
                        "ai-tool",
                        f"AI tool {key} must point to an existing function.",
                    )
                else:
                    callbacks[key] = callback
                    targets[callback] = path, entry[key].lineno
                    if roles.get(callback) != "handler":
                        roles[callback] = key
            if kind != "write":
                continue
            if "preview" not in entry or (
                "preview" in callbacks and callbacks["preview"] == callbacks.get("handler")
            ):
                emit(path, entry_line, "ai-tool", "Write tool needs a separate preview function.")
            elif preview_uses_execution(callbacks, functions, sources, reexports):
                emit(
                    path,
                    entry["preview"].lineno,
                    "ai-tool",
                    "Write tool preview must not call its write handler.",
                )
            for key in ("handler", "prepare"):
                if callbacks.get(key) in endpoints:
                    emit(
                        path,
                        entry[key].lineno,
                        "ai-tool",
                        f"Write tool {key} must run through shared approval.",
                    )
    return targets


def tool_sql_checks(targets, functions, sources, reexports, emit):
    pending = []
    for target, (hook, line) in targets.items():
        function = resolve_app_export(target, functions, reexports)
        if function is None:
            emit(hook, line, "sql", f"Cannot inspect registered AI tool {target}.")
        else:
            pending.append(function)
    visited = set()
    referenced = set()
    while pending:
        target = pending.pop()
        if target in visited:
            continue
        visited.add(target)
        module, fn = functions[target]
        referenced.add(module)
        path, _, tree, _, _, package = sources[module]
        module_aliases = imported_aliases(scope_nodes(tree.body), package)
        local_nodes = list(scope_nodes(fn.body))
        local_aliases = imported_aliases(local_nodes, package)
        outer_aliases = module_aliases.copy()
        for item in tree.body:
            for name, value in assignments(item):
                owner = qualified(value, outer_aliases)
                if owner in {"frappe.db", "frappe.local.db"}:
                    outer_aliases[name] = owner
        for sql_line in sql_calls(walk(fn), outer_aliases | local_aliases):
            emit(path, sql_line, "sql", "Raw SQL is forbidden in AI tools.")
        app = module.partition(".")[0]
        for name in tool_helper_names([fn], module, package, module_aliases):
            if name.partition(".")[0] == app:
                function = resolve_app_export(name, functions, reexports)
                if function is not None and function not in visited:
                    pending.append(function)
    return referenced


DECISION_NUMBER = re.compile(r"^([0-9]{4})(?![0-9])")
WEBSITE_HOOK = "website_user_allowed_methods"
# Built-in methods permitted by section 5 of docs/sozlesmeler.md.
WEBSITE_CORE_METHODS = {"frappe.auth.get_logged_user", "logout", "frappe.desk.search.search_link"}
# These repository methods require a manager or a service identity.
WEBSITE_PRIVILEGED_METHODS = {
    "platform_core.api.identity.anonymize_user",
    "platform_core.api.identity.change_email",
    "platform_core.api.identity.provision",
    "platform_core.api.identity.set_enabled",
    "platform_core.api.meta.validate_mobile_policy",
    "platform_core.api.mobile.revoke_user_installations",
    "platform_core.api.mobile.v1_cleanup",
    "platform_core.api.model.clear_api_credential",
    "platform_core.api.model.purge_usage",
    "platform_core.api.model.resolve_usage",
    "platform_core.api.model.test_api",
    "press_tr.api.identity.anonymize_user",
    "press_tr.api.identity.close_organization",
    "press_tr.api.identity.ensure_team",
    "press_tr.api.identity.remove_team_member",
}


def decision_number_checks(directory, emit):
    if not (directory.exists() or directory.is_symlink()):
        return
    first_notes = {}
    for path in sorted(source_files(directory, emit)):
        match = DECISION_NUMBER.match(path.name)
        if path.suffix.lower() != ".md" or not match:
            continue
        number = match[1]
        first = first_notes.setdefault(number, path)
        if path != first:
            emit(path, 1, "decision-number", f"Decision number {number} is also used by {first.name}.")


def website_methods(path, bindings, emit):
    value = bindings.get(WEBSITE_HOOK)
    if value is None:
        return
    if not isinstance(value, (ast.List, ast.Tuple)):
        emit(path, value.lineno, "website-user", "Website User methods must use a literal list or tuple.")
        return
    for entry in value.elts:
        if not isinstance(entry, ast.Constant) or not has_text(entry.value):
            emit(path, entry.lineno, "website-user", "Cannot resolve Website User method.")
        else:
            yield entry.value, entry.lineno


def privileged_website_method(target, functions, sources):
    if target in WEBSITE_PRIVILEGED_METHODS:
        return True
    if target not in functions:
        return False
    module, fn = functions[target]
    if manager_guard(fn, module, sources):
        return True
    _, _, tree, _, _, package = sources[module]
    aliases = imported_aliases(tree.body, package) | imported_aliases(scope_nodes(fn.body), package)
    for item in scope_nodes(fn.body):
        if not isinstance(item, ast.Call):
            continue
        name = qualified(item.func, aliases)
        if isinstance(item.func, ast.Name) and name == item.func.id:
            name = f"{module}.{name}"
        if name in functions and name.partition(".")[0] == module.partition(".")[0]:
            helper_module, helper = functions[name]
            if manager_guard(helper, helper_module, sources):
                return True
    return False


def manager_guard(fn, module, sources):
    _, _, tree, _, _, package = sources[module]
    nodes = list(scope_nodes(fn.body))
    aliases = imported_aliases(tree.body, package) | imported_aliases(nodes, package)
    bindings = stable_bindings(fn.body, stable_bindings(tree.body))
    for item in nodes:
        if not isinstance(item, ast.Call):
            continue
        called = qualified(item.func, aliases)
        if called == "platform_core.mobile.request.identity_sync_response":
            return True
        if called == "frappe.only_for":
            role = (
                item.args[0]
                if item.args
                else next((arg.value for arg in item.keywords if arg.arg == "roles"), None)
            )
            role = resolve(role, bindings)
            roles = role.elts if isinstance(role, (ast.List, ast.Tuple, ast.Set)) else [role]
            if roles and all(
                string(value, bindings) in ("Administrator", "System Manager", "PLT AI Manager")
                for value in roles
            ):
                return True
    return False


def binding_changes(nodes, name):
    return any(
        (not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load)) and name in node_names(node)
        for node in scope_nodes(nodes)
    )


def stable_package_reexports(sources):
    return {
        f"{module}.{alias}": target
        for module, (path, _, tree, _, _, package) in sources.items()
        if path.stem == "__init__"
        for index, stmt in enumerate(tree.body)
        for alias, target in imported_aliases([stmt], package).items()
        if not binding_changes(tree.body[index + 1 :], alias)
    }


def current_website_endpoint(endpoint, endpoints, sources):
    module, _, name = endpoint.rpartition(".")
    if module not in sources:
        return False
    _, _, tree, _, _, _ = sources[module]
    _, line = endpoints[endpoint]
    for index, stmt in enumerate(tree.body):
        defined = isinstance(stmt, FUNCTIONS) and stmt.name == name and stmt.lineno == line
        assigned = any(target == name and value.lineno == line for target, value in assignments(stmt))
        if defined or assigned:
            return not binding_changes(tree.body[index + 1 :], name)
    return False


def website_method_checks(entries, endpoints, functions, sources, reexports, overrides, emit):
    for name, module, path, line in entries:
        if name not in WEBSITE_CORE_METHODS and (
            not METHOD_PATH.fullmatch(name) or name.partition(".")[0] != module.partition(".")[0]
        ):
            emit(
                path,
                line,
                "website-user",
                f"Website User method is outside the app or core allowlist: {name}.",
            )
            continue
        targets = [name] if name not in WEBSITE_CORE_METHODS else []
        targets.extend(target for target, _, _ in overrides.get(name, ()))
        for target in dict.fromkeys(targets):
            endpoint = resolve_app_export(target, endpoints, reexports)
            if privileged_website_method(endpoint or target, functions, sources):
                emit(
                    path,
                    line,
                    "website-user",
                    f"Website User method is restricted to managers or services: {target}.",
                )
                break
            if endpoint is None or not current_website_endpoint(endpoint, endpoints, sources):
                emit(path, line, "website-user", f"No whitelisted Website User method for {target}.")
                break


def shellcheck_checks(root, excluded_roots, findings):
    diagnostics = run_shellcheck(root, source_files(root, lambda *_: None, exclude=excluded_roots))
    if diagnostics is None:
        return "not_run"
    if not diagnostics:
        return "pass"

    from interfaces import folder_owner, folder_owners

    try:
        apps = {path.name for path in (root / "apps").iterdir()} if (root / "apps").is_dir() else set()
        owners = folder_owners(root / "AGENTS.md", apps)
    except (OSError, UnicodeError):
        owners = {}
    for path, line, rule, message in diagnostics:
        relative = path.relative_to(root).as_posix()
        findings.add(Finding(relative, line, rule, message, "warning", folder_owner(relative, owners)))
    return "warn"


def scan(root, commit_base=None, frappe_root=None, coverage=None):
    findings = set()
    functions = {}
    endpoints = {}
    sources = {}
    translation_paths = []
    app_manifests = []
    registered = {}
    overrides = {}
    override_candidates = {}
    website_entries = []
    hook_roots = set()
    module_writes = {}
    referenced = set()
    providers = PROVIDERS
    coverage = Coverage() if coverage is None else coverage

    def emit(path, line, rule, message):
        findings.add(Finding(path.relative_to(root).as_posix(), line, rule, message))

    decision_number_checks(root / "docs/decisions", emit)
    try:
        policy, ai_paths, additional = boundary_policy(root)
        providers = providers | additional
    except (OSError, TypeError, ValueError):
        ai_paths = {}
        emit(root / "dev", 1, "input", "Could not resolve the AI module from boundary policy.")

    if not (root / "apps").is_dir():
        emit(root / "apps", 1, "input", "Backend apps directory is missing.")
    default_frappe_checkout = root / "apps" / "frappe"
    frappe_checkout = frappe_root or default_frappe_checkout
    frappe_package = frappe_checkout / "frappe" if (frappe_checkout / "frappe").is_dir() else frappe_checkout
    frappe_manifest = frappe_checkout / "pyproject.toml"
    if (
        not frappe_manifest.is_file()
        and frappe_checkout == frappe_package
        and (frappe_package / "__init__.py").is_file()
    ):
        frappe_manifest = frappe_package.parent / "pyproject.toml"
    excluded_roots = {default_frappe_checkout, frappe_checkout}
    if frappe_manifest.parent.parent == root / "apps":
        excluded_roots.add(frappe_manifest.parent)
    for path in source_files(root / "apps", emit, exclude=excluded_roots):
        if path.name == "pyproject.toml" and path.parent.parent == root / "apps":
            app_manifests.append(path)
        if (
            path.suffix == ".csv"
            and path.parent.name == "translations"
            and len(path.relative_to(root).parts) in {4, 5}
        ):
            translation_paths.append(path)
        try:
            if path.suffix == ".json":
                coverage.json_file(path, doctype_checks(path, emit))
            if path.suffix in MODEL_ASSETS:
                model_checks(path, path.read_text(encoding="utf-8"), emit)
            if path.suffix in (".pyc", ".pyo"):
                emit(path, 1, "bytecode", "Compiled Python files cannot be inspected and are forbidden.")
            if path.suffix != ".py":
                continue
            with tokenize.open(path) as stream:
                source = stream.read()
            tree = ast.parse(source, filename=str(path))
        except (OSError, UnicodeError, SyntaxError, ValueError) as error:
            emit(path, getattr(error, "lineno", None) or 1, "input", "Could not read or parse source.")
            coverage.unreadable(path, path.suffix == ".py" and test_module(module_name(path, root)))
            continue

        module = module_name(path, root)
        if not test_module(module):
            coverage.module(tree, module, path.relative_to(root / "apps").parts[0])
        package = module if path.stem == "__init__" else module.rpartition(".")[0]
        aliases = imported_aliases(ast.walk(tree), package)
        bindings = dict(pair for item in tree.body for pair in assignments(item))
        local, exposed = whitelist_checks(tree, bindings, module, path, emit)
        endpoints.update(exposed)
        if exposed:
            referenced.add(module)
        functions.update((f"{module}.{name}", (module, fn)) for name, fn in local.items())
        provider_checks(path, tree, package, aliases, bindings, providers, emit)
        relative_path = path.relative_to(root).as_posix()
        allowed_names = ALLOWED_NAMES.get(relative_path, {})
        for line, name in sorted(scheduled_name_hits(tree)):
            if name not in allowed_names:
                emit(path, line, "scheduler", "Code that names a scheduled record type is forbidden.")
        hook_writes = set() if relative_path in ALLOWED_HOOK_WRITES else hook_module_write_lines(tree)
        module_writes[module] = path, hook_writes - scheduler_write_lines(tree)
        sources[module] = path, source, tree, aliases, bindings, package
        relative = path.relative_to(root).as_posix()
        imported = frozenset()
        if app_hooks_file(relative):
            # The app package starts before its hooks module. Both are load-time roots.
            hook_roots.update({module, module.rpartition(".")[0]})
            imported = frozenset(import_lines(tree))
        elif app_package_file(relative):
            load_time_form_checks(path, undeclared_hook_lines(tree), import_lines(tree), emit)
        if not app_hooks_file(relative):
            for line in sorted(scheduler_write_lines(tree)):
                emit(path, line, "scheduler", "Scheduler registration is forbidden.")
        if hooks_file(path):
            hook_tools, hook_overrides = hook_checks(path, tree, bindings, emit, relative, imported)
            registered.update(hook_tools)
            for public, candidates in hook_overrides.items():
                overrides[public] = candidates[-1]
                override_candidates.setdefault(public, []).extend(candidates)
            website_entries.extend(
                (name, module, path, line) for name, line in website_methods(path, bindings, emit)
            )
            referenced.update(
                item.value
                for item in ast.walk(tree)
                if isinstance(item, ast.Constant) and isinstance(item.value, str)
            )

    for public, (target, path, line) in overrides.items():
        if target not in endpoints:
            emit(path, line, "endpoint", f"No whitelisted override target for {public}.")

    reexports = {
        f"{module}.{alias}": name
        for module, (path, _, tree, _, _, package) in sources.items()
        if path.stem == "__init__"
        for alias, name in imported_aliases(tree.body, package).items()
    }
    stable_reexports = stable_package_reexports(sources)
    website_method_checks(
        website_entries,
        endpoints,
        functions,
        sources,
        stable_reexports,
        override_candidates,
        emit,
    )
    roles = {}
    targets = tool_registration_checks(
        registered, functions, sources, stable_reexports, endpoints, emit, roles
    )
    coverage.link(roles)

    referenced.update(tool_sql_checks(targets, functions, sources, reexports, emit))

    for owner in set(ai_paths.values()):
        if not any(matches(module, owner) for module in sources):
            emit(policy, 1, "input", f"No Python source found for AI owner {owner}.")
    scopes = ai_paths.keys() | set(ai_paths.values())
    # Follow static imports transitively from production modules and exposed test modules.
    dependencies = {
        module: {name for item in ast.walk(tree) for _, name in imports(item, package)}
        for module, (_, _, tree, _, _, package) in sources.items()
    }
    for module in sorted(load_time_modules(hook_roots, dependencies)):
        path, _, tree = sources[module][:3]
        relative = path.relative_to(root).as_posix()
        if app_hooks_file(relative) or app_package_file(relative):
            continue
        for line in sorted(load_time_write_lines(tree)):
            emit(path, line, "hook-dynamic", "A module that loads with app hooks cannot change a namespace.")
    loaded = load_time_modules(hook_roots, dependencies)
    for module, (path, lines) in module_writes.items():
        if module not in loaded:
            for line in sorted(lines):
                emit(path, line, "scheduler", "Writing to a hooks module or frappe.get_hooks is forbidden.")
    production = {module for module in sources if not test_module(module)}
    for module in production:
        referenced.update(dependencies[module])
    while pending := {
        module for module in sources.keys() - production if any(matches(name, module) for name in referenced)
    }:
        production.update(pending)
        referenced.update(name for module in pending for name in dependencies[module])

    tests = test_classes(sources)
    for module, (path, source, tree, aliases, bindings, _) in sources.items():
        excluded = tests.get(module, set()) if module not in production else set()
        if module in production:
            runtime_whitelist_checks(tree, bindings, path, emit)
        model_checks(path, source, emit, excluded, tree)
        if any(matches(module, scope) for scope in scopes):
            for line in sql_calls(walk(tree, excluded), aliases):
                emit(path, line, "sql", "Raw SQL is forbidden in AI tools.")

    contracted = set()
    originals_by_target = {}
    for path in (
        source_files(root / "contracts", emit)
        if (root / "contracts").exists() or (root / "contracts").is_symlink()
        else ()
    ):
        if path.suffix not in {".yaml", ".yml", ".json"} or path.parent != root / "contracts":
            continue
        try:
            for name, line, missing, originals in operations(path):
                if name not in endpoints and (name.startswith("frappe.") or name in overrides):
                    continue
                contracted.add(name)
                originals_by_target.setdefault(name, set()).update(originals)
                if name not in endpoints:
                    emit(path, line, "endpoint", f"No whitelisted function for {name}.")
                for field in missing:
                    emit(path, line, "endpoint", f"{name} needs a non-empty {field}.")
        except (OSError, UnicodeError, ValueError) as error:
            emit(path, getattr(error, "lineno", 1), "endpoint", str(error))
    for name, (path, line) in endpoints.items():
        if name not in contracted:
            emit(path, line, "endpoint", f"Missing OpenAPI operation for {name}.")

    for public, (target, path, line) in overrides.items():
        if target in endpoints and public not in originals_by_target.get(target, set()):
            emit(path, line, "endpoint", f"Missing x-frappe-original for {public} on {target}.")

    for tracked in tracked_frappe_files(root):
        emit(root / tracked, 1, "frappe-tracked", "A tracked file under apps/frappe is forbidden.")
    for path, line, message in tracked_findings(root, commit_base):
        findings.add(Finding(path, line, "forbidden-name", message))
    checks = naming_checks(root, findings)
    checks["translation_core"] = translation_checks(translation_paths, frappe_package, emit)
    checks["sdk_source_language"] = sdk_source_language_checks(root, emit)
    checks.update(dependency_checks(app_manifests, frappe_manifest, frappe_package, root, emit))
    checks["shellcheck"] = shellcheck_checks(root, excluded_roots, findings)
    return sorted(findings, key=lambda item: (item.owner is not None, item.owner or "", item)), checks


def tracked_frappe_files(root):
    """Files Git tracks under apps/frappe. The checkout belongs outside the repository."""
    try:
        listing = git_output(root, "ls-files", "-z", "--", "apps/frappe")
    except (OSError, subprocess.CalledProcessError):
        return []
    return [name for name in listing.decode("utf-8", "replace").split("\0") if name][:1]


def supports_python():
    return sys.version_info >= (3, 14)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--list-interfaces", action="store_true", help="List backend module interfaces as Markdown."
    )
    parser.add_argument("--path-code", help="Locate a redacted path by its Git index slot.")
    parser.add_argument("--commit-base", help="Check commit messages after this revision through HEAD.")
    parser.add_argument(
        "--frappe-root",
        type=Path,
        help="Read core translation catalogs and dependency pins from this Frappe checkout.",
    )
    args = parser.parse_args()
    if args.list_interfaces and (args.json or args.path_code or args.commit_base or args.frappe_root):
        parser.error("--list-interfaces only accepts --root.")
    if not supports_python():
        print("ai-readiness requires Python 3.14 or newer.", file=sys.stderr)
        return 2
    try:
        require_git_executable()
    except FileNotFoundError as error:
        print(str(error), file=sys.stderr)
        return 2
    root = args.root.resolve()
    if args.list_interfaces:
        from interfaces import list_interfaces

        try:
            print(list_interfaces(root, source_files, whitelist_checks))
        except (OSError, TypeError, ValueError) as error:
            parser.error(f"Could not list module interfaces: {error}.")
        return 0
    if args.path_code:
        try:
            location = find_path_code(root, args.path_code)
        except (OSError, subprocess.CalledProcessError):
            location = None
        if location is None:
            print("No tracked path found for that code.", file=sys.stderr)
            return 1
        print(json.dumps(location))
        return 0
    frappe_source = args.frappe_root or os.environ.get("FRAPPE_SOURCE")
    frappe_root = Path(frappe_source).expanduser().resolve() if frappe_source else None
    coverage = Coverage()
    raw_findings, checks = scan(root, args.commit_base, frappe_root, coverage)
    findings = [
        Finding(
            redact_path(finding.path),
            finding.line,
            finding.rule if next(match_lines([finding.rule]), None) is None else "redacted",
            finding.message if next(match_lines([finding.message]), None) is None else "Details redacted.",
            finding.severity,
            redact_path(finding.owner) if finding.owner is not None else None,
        )
        for finding in raw_findings
    ]
    if args.json:
        records = [
            {key: value for key, value in asdict(finding).items() if value is not None}
            for finding in findings
        ]
        inventory = coverage.inventory(lambda text: "redacted" if any(match_lines([text])) else text)
        report = {"findings": records, "checks": checks, "coverage": coverage.report()}
        print(json.dumps(report | {"inventory": inventory}))
    else:
        if checks["naming"] == "not_run":
            print("naming: not_run (checker unavailable)", file=sys.stderr)
        if checks["naming_mode_source"] == "default":
            print("naming mode: advisory (enforcement.json missing)", file=sys.stderr)
        if checks["translation_core"] == "not_run":
            print("translation_core: not_run (Frappe core catalog unavailable)", file=sys.stderr)
        if checks["dependency_core"] == "not_run":
            print(f"dependency_core: not_run (Frappe {FRAPPE_VERSION} manifest unavailable)", file=sys.stderr)
        if checks["shellcheck"] == "not_run":
            print("shellcheck: not_run (pinned container unavailable or no shell scripts)", file=sys.stderr)
        print(coverage.summary(), file=sys.stderr)
        owner = None
        for finding in findings:
            if finding.owner is not None and finding.owner != owner:
                owner = finding.owner
                print(f"ShellCheck [{owner}]")
            prefix = "Warning: " if finding.severity == "warning" else ""
            print(f"{prefix}{finding.path}:{finding.line} [{finding.rule}] {finding.message}")
    return int(any(finding.severity == "error" for finding in findings))


if __name__ == "__main__":
    sys.exit(main())
