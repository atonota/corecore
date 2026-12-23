"""Static review of a Frappe app: structure (`app_inspect`) and rules (`app_check`).

Code is never imported or run; Python files are read with `ast` and JSON files with `json`.
Version-dependent rules return `unknown` when the target Frappe version (v15/v16) is not given.
Verified version facts (frappe/frappe version-15 b0b5b99, version-16 6b450a1):
- `override_doctype_class`: present in both versions; across several apps the last definition wins; v16 requires
  it to be a subclass of the original class (frappe/model/base_document.py v15:89-96, v16:110-123).
- `extend_doctype_class`: v16 only (mixin; base_document.py v16:180-207).
- patches.txt `[pre_model_sync]` / `[post_model_sync]` sections (frappe/modules/patch_handler.py).
- Test base: v15 `frappe.tests.utils.FrappeTestCase`, v16 `frappe.tests.IntegrationTestCase`.
"""
from __future__ import annotations

import ast
import json
import re
import sys

from .errors import WorkspaceError

OFFICIAL_MODULES = ("frappe", "erpnext", "hrms", "payments", "education", "lms", "crm", "helpdesk", "india_compliance",
                    "lending", "webshop", "builder", "insights", "raven", "wiki", "gameplan", "drive", "print_designer",
                    "press")


def min_python(spec) -> tuple | None:
    """Lowest version from a `requires-python` value (e.g. ">=3.10,<3.15" → (3, 10)); None if it cannot be read."""
    if not isinstance(spec, str):
        return None
    match = re.search(r">=\s*(\d+)\.(\d+)", spec) or re.search(r"~=\s*(\d+)\.(\d+)", spec)
    return (int(match.group(1)), int(match.group(2))) if match else None


def app_min_python(ws, app_location) -> tuple | None:
    if app_location.get("repo") and ws.exists(app_location["repo"] + "/pyproject.toml"):
        return min_python(_pyproject_summary(ws.read_text(app_location["repo"] + "/pyproject.toml")).get("requires_python"))
    return None


OFFICIAL_CASEFOLDED = frozenset(name.casefold() for name in OFFICIAL_MODULES)


def is_official(name) -> bool:
    """On a case-insensitive file system (the APFS default) `Erpnext` is also `erpnext`."""
    return isinstance(name, str) and name.casefold() in OFFICIAL_CASEFOLDED


def parse_python(source: str, filename: str, target_min):
    """Parses without running the code. Returns: (tree | None, status). Status is `ok`, `invalid` or `unknown`.

    When the server's Python reaches the app's lowest version, parsing uses that version's grammar
    (`feature_version`): e.g. 3.12-only `type X = ...` is invalid in an app that declares `>=3.10`. When the server is
    older (e.g. a 3.9 server, a 3.10+ target) a syntax error is not conclusive; the result is `unknown` and the caller
    falls back to the text scan and dual approval. When the target is unknown, the server's grammar is used and an
    error still counts as `unknown`."""
    authoritative = target_min is not None and sys.version_info[:2] >= tuple(target_min)
    try:
        if authoritative:
            return ast.parse(source, filename=filename, feature_version=tuple(target_min)), "ok"
        return ast.parse(source, filename=filename), "ok"
    except SyntaxError as error:
        if authoritative:
            return None, "invalid: line {}: {}".format(error.lineno, error.msg)
        return None, "unknown"


_TEXT_EXT001 = re.compile(r"^(?:setattr\(\s*)?(?:{})(?:\.[A-Za-z_]\w*)+\s*(?:=(?!=)|,)".format(
    "|".join(OFFICIAL_MODULES)), re.M)
_TEXT_STRING = r"(?:[rRbBuU]{0,2}(?:\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"[^\"\n]*\"|'[^'\n]*'))"
_TEXT_SEC002 = re.compile(r"frappe\.db\.sql\(\s*(?:[rR]?[fF][rR]?[\"']|" + _TEXT_STRING +
                          r"\s*(?:%|\+|\.format\()|[A-Za-z_][\w.]*\s*(?:%|\+))")
_TEXT_GUEST = re.compile(r"allow_guest\s*=\s*True")
_TEXT_IGNORE_PERMISSIONS = re.compile(r"ignore_permissions\s*=\s*True")


def text_rule_scan(source: str) -> list:
    """Best-effort text scan for a file that cannot be parsed: module-level assignment or setattr to an official module
    (EXT001), formatted SQL (SEC002) and `ignore_permissions=True` in a file with a guest endpoint (SEC003; cautious
    because function boundaries are not visible). It does not see import aliases; dual approval therefore goes with it."""
    found = []
    line = lambda match: source.count("\n", 0, match.start()) + 1  # noqa: E731
    for rule, severity, pattern in (("EXT001", "warning", _TEXT_EXT001), ("SEC002", "error", _TEXT_SEC002)):
        for match in pattern.finditer(source):
            found.append({"rule": rule, "severity": severity, "line": line(match),
                          "message": "text scan: " + match.group(0).strip()[:80]})
    if _TEXT_GUEST.search(source):
        for match in _TEXT_IGNORE_PERMISSIONS.finditer(source):
            found.append({"rule": "SEC003", "severity": "error", "line": line(match),
                          "message": "text scan: ignore_permissions in a file with a guest endpoint (allow_guest=True); "
                                     "run press-ai with the app's Python for an exact check"})
    return found
RESERVED_FIELDS = {"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx", "parent", "parentfield",
                   "parenttype", "doctype", "_user_tags", "_comments", "_assign", "_liked_by", "_seen"}
LIFECYCLE = {"validate", "before_validate", "before_save", "after_save", "on_update", "before_insert", "after_insert",
             "on_submit", "before_submit", "on_cancel", "before_cancel", "on_trash", "after_delete", "on_change",
             "before_rename", "after_rename", "on_update_after_submit", "autoname", "before_naming"}
_FIELDNAME = re.compile(r"[a-z][a-z0-9_]{0,139}")
_TABLE_TYPES = ("Table", "Table MultiSelect")


def scrub(text: str) -> str:
    return text.replace(" ", "_").replace("-", "_").lower()


def classname(doctype: str) -> str:
    return doctype.replace(" ", "").replace("-", "")


# -- structure -----------------------------------------------------------------------------------
def locate_app(ws, app_path: str) -> dict:
    """`app_path` may be the app repository root (pyproject.toml/setup.py and inner package) or the inner package itself."""
    if ws.exists(app_path + "/hooks.py"):
        package = app_path
        repo = app_path.rsplit("/", 1)[0] if "/" in app_path else None
        name = app_path.rsplit("/", 1)[-1]
    else:
        candidates = []
        for rel in ws.walk(app_path, max_files=20000):
            parts = rel[len(app_path) + 1:].split("/")
            if len(parts) == 2 and parts[1] == "hooks.py":
                candidates.append(parts[0])
        if len(candidates) != 1:
            raise WorkspaceError("Expected exactly one package with hooks.py under " + app_path,
                                 code="not_an_app", details={"candidates": candidates})
        name = candidates[0]
        package = app_path + "/" + name
        repo = app_path
    return {"name": name, "package": package, "repo": repo}


def parse_hooks(source: str) -> dict:
    """Returns the top-level constant assignments in hooks.py; non-constant values are flagged."""
    tree = ast.parse(source)
    hooks = {}
    lines = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            try:
                hooks[key] = ast.literal_eval(node.value)
            except ValueError:
                hooks[key] = "<non-literal>"
            lines[key] = node.lineno
    return {"values": hooks, "lines": lines}


def _patches(text: str) -> list:
    section = "pre_model_sync"
    entries = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        entries.append({"line": number, "section": section, "entry": line.split()[0], "raw": line})
    return entries


def _doctype_files(files: list, package: str) -> list:
    out = []
    for rel in files:
        parts = rel[len(package) + 1:].split("/")
        if len(parts) == 4 and parts[1] == "doctype" and parts[3] == parts[2] + ".json":
            out.append({"module_dir": parts[0], "folder": parts[2], "path": rel})
    return out


def inspect(ws, app_path: str) -> dict:
    app = locate_app(ws, app_path)
    package = app["package"]
    files = ws.walk(package, max_files=20000)
    hooks = parse_hooks(ws.read_text(package + "/hooks.py"))
    modules = [m.strip() for m in ws.read_text(package + "/modules.txt").splitlines() if m.strip()] \
        if ws.exists(package + "/modules.txt") else []
    patches = _patches(ws.read_text(package + "/patches.txt")) if ws.exists(package + "/patches.txt") else []
    doctypes = []
    for doctype_entry in _doctype_files(files, package):
        try:
            meta = json.loads(ws.read_text(doctype_entry["path"]))
        except ValueError:
            doctypes.append({"path": doctype_entry["path"], "error": "invalid JSON"})
            continue
        fields = [f for f in meta.get("fields", []) if isinstance(f, dict)]
        doctypes.append({
            "name": meta.get("name"), "module": meta.get("module"), "path": doctype_entry["path"],
            "istable": bool(meta.get("istable")), "issingle": bool(meta.get("issingle")),
            "is_submittable": bool(meta.get("is_submittable")), "autoname": meta.get("autoname"),
            "fields": len(fields),
            "child_tables": [{"fieldname": f.get("fieldname"), "options": f.get("options")}
                             for f in fields if f.get("fieldtype") in _TABLE_TYPES],
            "links": sorted({f.get("options") for f in fields if f.get("fieldtype") == "Link" and f.get("options")}),
            "permissions": [p.get("role") for p in meta.get("permissions", []) if isinstance(p, dict)],
        })
    pyproject = ws.read_text(app["repo"] + "/pyproject.toml") if app["repo"] and ws.exists(
        app["repo"] + "/pyproject.toml") else None
    values = hooks["values"]
    return {
        "app": app["name"], "package_path": package, "repo_path": app["repo"],
        "hooks": {key: values.get(key) for key in ("app_name", "app_title", "app_publisher", "app_license",
                                                   "required_apps") if key in values},
        "hook_keys": sorted(values),
        "extension_hooks": {key: values[key] for key in ("doc_events", "override_doctype_class",
                                                         "extend_doctype_class", "override_whitelisted_methods",
                                                         "fixtures", "scheduler_events", "permission_query_conditions",
                                                         "has_permission") if key in values},
        "modules": modules,
        "patches": patches,
        "doctypes": doctypes,
        "tests": [f for f in files if f.rsplit("/", 1)[-1].startswith("test_") and f.endswith(".py")],
        "pyproject": _pyproject_summary(pyproject) if pyproject else None,
        "files_scanned": len(files),
    }


def _pyproject_summary(text: str) -> dict:
    """Python 3.9 has no tomllib: only the needed keys are read from plain text."""
    out = {}
    match = re.search(r'^requires-python\s*=\s*"([^"]+)"', text, re.M)
    if match:
        out["requires_python"] = match.group(1)
    match = re.search(r"^\[tool\.bench\.frappe-dependencies\]\s*\n((?:[^\[\n].*\n?)*)", text, re.M)
    if match:
        deps = dict(re.findall(r'^\s*([A-Za-z0-9_-]+)\s*=\s*"([^"]+)"', match.group(1), re.M))
        out["frappe_dependencies"] = deps
    match = re.search(r'^name\s*=\s*"([^"]+)"', text, re.M)
    if match:
        out["name"] = match.group(1)
    return out


# -- kurallar ------------------------------------------------------------------------------------
class _Finder(ast.NodeVisitor):
    def __init__(self, path, findings, official_imports):
        self.path = path
        self.findings = findings
        self.official = official_imports
        self.function_stack = []

    def add(self, rule, severity, node, message):
        self.findings.append({"rule": rule, "severity": severity, "file": self.path,
                              "line": getattr(node, "lineno", None), "message": message})

    def _root(self, node):
        while isinstance(node, ast.Attribute):
            node = node.value
        return node.id if isinstance(node, ast.Name) else None

    def visit_FunctionDef(self, node):
        guest = False
        whitelisted = False
        for dec in node.decorator_list:
            text = ast.dump(dec)
            if "whitelist" in text:
                whitelisted = True
                if "allow_guest" in text and "value=True" in text:
                    guest = True
        if guest:
            self.add("SEC001", "warning", node, "Guest-callable endpoint (allow_guest=True): validate every input "
                                                "and never touch documents without explicit checks.")
        self.function_stack.append({"name": node.name, "whitelisted": whitelisted, "guest": guest})
        self.generic_visit(node)
        self.function_stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Attribute) and self._root(target) in self.official and not self.function_stack:
                # An official module patch in custom code is not blocked: it is a risk warning (same severity as the write flow).
                self.add("EXT001", "warning", node, "Module-level assignment to an official app attribute "
                                                  "(monkey patch). Use hooks (doc_events, extend/override class).")
            if (isinstance(target, ast.Attribute) and target.attr == "ignore_permissions"
                    and isinstance(node.value, ast.Constant) and node.value.value is True):
                self._permission_bypass(node)
        self.generic_visit(node)

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "setattr" and node.args and \
                self._root(node.args[0]) in self.official and not self.function_stack:
            self.add("EXT001", "warning", node, "setattr on an official app module at import time (monkey patch).")
        for kw in node.keywords:
            if kw.arg == "ignore_permissions" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                self._permission_bypass(node)
        if isinstance(func, ast.Attribute) and func.attr == "sql" and self._root(func) == "frappe" and node.args:
            query = node.args[0]
            if isinstance(query, ast.JoinedStr) or (isinstance(query, ast.BinOp) and isinstance(query.op, (ast.Mod, ast.Add))) \
                    or (isinstance(query, ast.Call) and isinstance(query.func, ast.Attribute) and query.func.attr == "format"):
                self.add("SEC002", "error", node, "frappe.db.sql built with string formatting; pass values as "
                                                  "parameters (%s / %(name)s) instead.")
        self.generic_visit(node)

    def _permission_bypass(self, node):
        current = self.function_stack[-1] if self.function_stack else None
        if current and current["guest"]:
            self.add("SEC003", "error", node, "ignore_permissions inside a guest endpoint.")
        elif current and current["whitelisted"]:
            self.add("SEC003", "warning", node, "ignore_permissions inside a whitelisted method: confirm an explicit "
                                                "permission check runs first.")
        else:
            self.add("SEC004", "info", node, "ignore_permissions used; acceptable for system records only.")


def _imports(tree) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in OFFICIAL_MODULES:
                    names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in OFFICIAL_MODULES:
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
    return names | {"frappe"}


def _module_file(ws, package_parent: str, dotted: str) -> str | None:
    rel = package_parent + "/" + dotted.replace(".", "/") if package_parent else dotted.replace(".", "/")
    # As in Python, a package (directory/__init__.py) comes before a module file of the same name.
    for candidate in (rel + "/__init__.py", rel + ".py"):
        if ws.exists(candidate):
            return candidate
    return None


def _defines(ws, path: str, name: str):
    try:
        tree = ast.parse(ws.read_text(path))
    except SyntaxError:
        return None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == name:
            return node
    return None


def _resolve(ws, app_location, dotted: str):
    """Resolves the `app.module.attr` path in this app. Returns None ('external') when it belongs to another app."""
    if not isinstance(dotted, str) or "." not in dotted:
        return "invalid", None
    if dotted.split(".")[0] != app_location["name"]:
        return "external", None
    module, attr = dotted.rsplit(".", 1)
    parent = app_location["package"].rsplit("/", 1)[0] if "/" in app_location["package"] else ""
    path = _module_file(ws, parent, module)
    if not path:
        return "missing_module", None
    node = _defines(ws, path, attr)
    return ("ok" if node else "missing_attr"), (path, node)


def check(ws, app_path: str, target: str | None, extension_points: dict | None = None) -> dict:
    app_location = locate_app(ws, app_path)
    inspection = inspect(ws, app_path)
    findings = []
    package = app_location["package"]
    hooks = parse_hooks(ws.read_text(package + "/hooks.py"))
    values, lines = hooks["values"], hooks["lines"]
    hooks_file = package + "/hooks.py"

    def add(rule, severity, message, file=hooks_file, line=None):
        findings.append({"rule": rule, "severity": severity, "file": file, "line": line, "message": message})

    # Python sources (syntax is read for the target Python, see parse_python)
    target_python = app_min_python(ws, app_location)
    for rel in ws.walk(package, max_files=20000):
        if not rel.endswith(".py"):
            continue
        source = ws.read_text(rel)
        tree, status = parse_python(source, rel, target_python)
        if tree is None:
            if status == "unknown":
                add("PY002", "info", "Not parseable by the server's Python {}.{} (app requires {}); syntax unknown, "
                                     "only a text scan ran for this file".format(
                                         sys.version_info[0], sys.version_info[1],
                                         ">={}.{}".format(*target_python) if target_python else "an unknown version"),
                    rel)
                for found in text_rule_scan(source):
                    add(found["rule"], found["severity"], found["message"], rel, found["line"])
            else:
                add("PY001", "error", "Syntax error " + status[len("invalid: "):], rel)
            continue
        _Finder(rel, findings, _imports(tree)).visit(tree)

    # hooks: doc_events
    doc_events = values.get("doc_events")
    if isinstance(doc_events, dict):
        for doctype, events in doc_events.items():
            if doctype == "*":
                add("PERF001", "warning", "doc_events['*'] runs for every DocType write; scope it to the DocTypes you need.",
                    line=lines.get("doc_events"))
            for event, handlers in (events or {}).items() if isinstance(events, dict) else []:
                for event_path in handlers if isinstance(handlers, list) else [handlers]:
                    state, _ = _resolve(ws, app_location, event_path)
                    if state in ("missing_module", "missing_attr", "invalid"):
                        add("HOOK001", "error", "doc_events {}.{} handler {} not found in this app ({})".format(
                            doctype, event, event_path, state), line=lines.get("doc_events"))
    # hooks: class override and extension
    for key in ("override_doctype_class", "extend_doctype_class"):
        mapping = values.get(key)
        if not isinstance(mapping, dict):
            continue
        for doctype, paths in mapping.items():
            for dotted in paths if isinstance(paths, list) else [paths]:
                state, found = _resolve(ws, app_location, dotted)
                if state != "ok":
                    if state != "external":
                        add("HOOK002", "error", "{} {} -> {} not found ({})".format(key, doctype, dotted, state),
                            line=lines.get(key))
                    continue
                path, node = found
                if isinstance(node, ast.ClassDef):
                    for definition in node.body:
                        if isinstance(definition, ast.FunctionDef) and definition.name in LIFECYCLE and \
                                "super" not in {n.func.id for n in ast.walk(definition)
                                                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}:
                            add("EXT002", "warning", "{}.{} overrides a lifecycle hook without calling super(); the "
                                                     "official logic is skipped.".format(node.name, definition.name),
                                path, definition.lineno)
    if "override_doctype_class" in values:
        add("EXT003", "info", "override_doctype_class: when several apps override the same DocType only the last one "
                              "wins; prefer extend_doctype_class on v16 or doc_events.", line=lines.get(
                                  "override_doctype_class"))
    if "override_whitelisted_methods" in values:
        add("EXT004", "warning", "override_whitelisted_methods replaces a core/official endpoint; re-test it on "
                                 "every upgrade.", line=lines.get("override_whitelisted_methods"))
    # version-dependent rules
    version_rules = []
    if "extend_doctype_class" in values:
        version_rules.append(_versioned("VER001", "extend_doctype_class", target, {"v15": False, "v16": True},
                                        lines.get("extend_doctype_class"), hooks_file))
    for test in inspection["tests"]:
        text = ws.read_text(test)
        if "FrappeTestCase" in text:
            version_rules.append(_versioned("VER002", "frappe.tests.utils.FrappeTestCase", target,
                                            {"v15": True, "v16": None}, None, test))
        if "IntegrationTestCase" in text:
            version_rules.append(_versioned("VER003", "frappe.tests.IntegrationTestCase", target,
                                            {"v15": None, "v16": True}, None, test))
    deps = (inspection.get("pyproject") or {}).get("frappe_dependencies") or {}
    if target and deps.get("frappe"):
        major = target[1:]
        spec = deps["frappe"]
        bounds = re.findall(r"(>=|<=|<|>|==|~=)\s*(\d+)", spec)
        excluded = any((op == "<" and int(num) <= int(major)) or (op == ">=" and int(num) > int(major))
                       for op, num in bounds)
        if excluded:
            add("VER004", "error", "pyproject frappe dependency {!r} excludes the target {}".format(spec, target),
                (app_location["repo"] or package) + "/pyproject.toml")
    # patches.txt
    listed = set()
    for entry in inspection["patches"]:
        listed.add(entry["entry"])
        if entry["section"] not in ("pre_model_sync", "post_model_sync"):
            add("MIG001", "error", "Unknown patches.txt section [{}]".format(entry["section"]),
                package + "/patches.txt", entry["line"])
        if entry["entry"].startswith("execute:"):
            add("MIG002", "warning", "Inline execute: patch; prefer a patch module with execute()",
                package + "/patches.txt", entry["line"])
            continue
        state, found = _resolve(ws, app_location, entry["entry"] + ".execute")
        if state not in ("ok", "external"):
            add("MIG003", "error", "patches.txt entry {} has no execute() ({})".format(entry["entry"], state),
                package + "/patches.txt", entry["line"])
    for rel in ws.walk(package, max_files=20000):
        parts = rel[len(package) + 1:].split("/")
        if "patches" in parts[:-1] and rel.endswith(".py") and not rel.endswith("__init__.py"):
            dotted = app_location["name"] + "." + rel[len(package) + 1:-3].replace("/", ".")
            if dotted not in listed:
                add("MIG004", "warning", "Patch module {} is not listed in patches.txt (it will never run)".format(
                    dotted), rel)
    # fixtures
    fixtures = values.get("fixtures")
    for definition in fixtures if isinstance(fixtures, list) else []:
        name = definition if isinstance(definition, str) else definition.get("dt") if isinstance(definition, dict) else None
        has_filters = isinstance(definition, dict) and bool(definition.get("filters"))
        if name in ("Custom Field", "Property Setter", "Client Script", "Server Script") and not has_filters:
            add("FIX001", "warning", "fixtures exports every {} on the site, including other apps' records; add "
                                     "filters (e.g. module or name).".format(name), line=lines.get("fixtures"))
        if name == "Server Script":
            add("FIX002", "warning", "Server Script fixtures ship executable code outside version control review.",
                line=lines.get("fixtures"))
    # DocType JSON
    modules = set(inspection["modules"])
    by_name = {d.get("name"): d for d in inspection["doctypes"] if d.get("name")}
    for d in inspection["doctypes"]:
        _check_doctype(ws, d, modules, by_name, add)
    if inspection["doctypes"] and not inspection["tests"]:
        add("TST001", "warning", "No test_*.py files; DocType behaviour has no regression tests.", package)
    severities = {}
    for f in findings:
        severities[f["severity"]] = severities.get(f["severity"], 0) + 1
    return {"app": app_location["name"], "target_frappe": target or "unknown", "findings": findings,
            "version_rules": version_rules, "summary": severities,
            "not_checked": ["runtime behaviour (no code is executed)", "bench migrate / install on a real site",
                            "JavaScript and Vue sources", "translation completeness"],
            "extension_points_source": "contracts/frappe-extension-points.json" if extension_points else "builtin"}


def _versioned(rule, feature, target, support, line, file):
    if not target:
        return {"rule": rule, "feature": feature, "result": "unknown", "file": file, "line": line,
                "message": "Target Frappe version not given; compatibility is unknown."}
    supported = support.get(target)
    declaration_status = "unknown" if supported is None else ("ok" if supported else "error")
    message = {"ok": "{} is available on {}".format(feature, target),
               "error": "{} is not available on {}".format(feature, target),
               "unknown": "{} on {} was not verified".format(feature, target)}[declaration_status]
    return {"rule": rule, "feature": feature, "result": declaration_status, "file": file, "line": line, "message": message}


def _check_doctype(ws, d, modules, by_name, add):
    path = d.get("path")
    if d.get("error"):
        add("DOC000", "error", "DocType JSON is invalid", path)
        return
    meta = json.loads(ws.read_text(path))
    if modules and meta.get("module") not in modules:
        add("DOC001", "error", "module {!r} is not listed in modules.txt".format(meta.get("module")), path)
    seen = set()
    for field in [f for f in meta.get("fields", []) if isinstance(f, dict)]:
        name = field.get("fieldname")
        if field.get("fieldtype") in ("Section Break", "Column Break", "Tab Break") and not name:
            continue
        if not isinstance(name, str) or not _FIELDNAME.fullmatch(name):
            add("DOC002", "error", "invalid fieldname {!r}".format(name), path)
            continue
        if name in seen:
            add("DOC003", "error", "duplicate fieldname {}".format(name), path)
        seen.add(name)
        if name in RESERVED_FIELDS:
            add("DOC004", "error", "fieldname {} is reserved by Frappe".format(name), path)
        if field.get("fieldtype") in _TABLE_TYPES:
            child = by_name.get(field.get("options"))
            if child is None:
                add("DOC005", "info", "{} -> {} is not defined in this app (official or other app); confirm it is a "
                                      "child table".format(name, field.get("options")), path)
            elif not child.get("istable"):
                add("DOC006", "error", "{} -> {} is not a child table (istable)".format(name, field.get("options")), path)
    if meta.get("istable") and meta.get("permissions"):
        add("DOC007", "warning", "Child tables do not use their own permissions; they follow the parent.", path)
    if not meta.get("istable") and not meta.get("permissions"):
        add("DOC008", "warning", "No permission rules: only Administrator can use this DocType.", path)
