"""Validate the declaration form of statically inspected Frappe hooks."""

import ast

HOOK_RULES = {
    "ai_tools": "sql",
    "override_whitelisted_methods": "endpoint",
    "website_user_allowed_methods": "website-user",
}


def node_names(node):
    if isinstance(node, ast.Name):
        yield node.id
    elif isinstance(node, ast.alias):
        yield node.asname or node.name.split(".")[0]
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
        yield node.name
    elif isinstance(node, ast.arg):
        yield node.arg
    elif isinstance(node, (ast.MatchAs, ast.MatchStar)):
        yield node.name
    elif isinstance(node, ast.MatchMapping):
        yield node.rest
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        yield from node.names


def invalid_hook_uses(tree):
    first_assignments = {}
    for statement in tree.body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        if isinstance(target, ast.Name) and target.id in HOOK_RULES:
            first_assignments.setdefault(target.id, target)

    valid_targets = set(first_assignments.values())
    findings = {
        (name, node.lineno)
        for node in ast.walk(tree)
        if node not in valid_targets
        for name in node_names(node)
        if name in HOOK_RULES
    }
    return sorted(findings, key=lambda finding: (finding[1], finding[0]))


DYNAMIC_CALLS = {"globals", "vars", "locals", "setattr", "__import__", "import_module"}
NAMESPACE_ATTRIBUTES = {"modules", "__dict__"}


def dynamic_getattr(node):
    """getattr whose name is not a literal, or names a module namespace attribute."""
    if not (
        isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            or isinstance(node.func, ast.Attribute)
            and node.func.attr == "getattr"
        )
    ):
        return False
    name = node.args[1] if len(node.args) > 1 else None
    if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
        return True
    return name.value in NAMESPACE_ATTRIBUTES


def module_aliases(tree):
    """Return local names bound to sys.modules or to a dynamic helper such as import_module."""
    sources = {"sys": NAMESPACE_ATTRIBUTES, "importlib": DYNAMIC_CALLS, "builtins": DYNAMIC_CALLS | {"getattr"}}
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in sources
        for alias in node.names
        if alias.name in sources[node.module]
    }


def opaque_hook_lines(tree):
    """Lines that change the module namespace without a plain top-level assignment."""
    modules = module_aliases(tree)
    return {
        node.lineno
        for node in ast.walk(tree)
        if (isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names))
        or (
            isinstance(node, ast.Call)
            and (
                isinstance(node.func, ast.Name)
                and node.func.id in DYNAMIC_CALLS
                or isinstance(node.func, ast.Attribute)
                and node.func.attr in DYNAMIC_CALLS
            )
        )
        or dynamic_getattr(node)
        or isinstance(node, ast.Attribute)
        and node.attr in NAMESPACE_ATTRIBUTES
        or isinstance(node, ast.Name) and node.id in modules
    }


# AJA-3758: an app hooks.py is an allow list, not a block list. Blocking forms one by one kept
# missing new ones (exec, __getattribute__, frame globals). Frappe reads hooks as module globals,
# so only imports and plain name assignments with inert values may appear at the top level.
DECLARATION_VALUE_NODES = (
    ast.expr_context,
    ast.Constant,
    ast.Name,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.Dict,
    ast.BinOp,
    ast.UnaryOp,
    ast.operator,
    ast.unaryop,
)


def declaration_value(node):
    return node is None or all(isinstance(child, DECLARATION_VALUE_NODES) for child in ast.walk(node))


def declaration_statement(statement, first):
    if isinstance(statement, ast.Import):
        return True
    if isinstance(statement, ast.ImportFrom):
        return all(alias.name != "*" for alias in statement.names)
    if isinstance(statement, ast.Expr):
        return first and isinstance(statement.value, ast.Constant) and isinstance(statement.value.value, str)
    if isinstance(statement, ast.Assign):
        targets = statement.targets
    elif isinstance(statement, (ast.AnnAssign, ast.AugAssign)):
        targets = [statement.target]
        if isinstance(statement, ast.AnnAssign) and not declaration_value(statement.annotation):
            return False
    else:
        return False
    return all(isinstance(target, ast.Name) for target in targets) and declaration_value(statement.value)


def undeclared_hook_lines(tree):
    """Top-level statements of an app hooks.py outside the declaration allow list."""
    return {
        statement.lineno
        for index, statement in enumerate(tree.body)
        if not declaration_statement(statement, index == 0)
    }


# AJA-4067: a load-time file imports no module. Load-time files are the app hooks file and the app
# package __init__.py, which runs first. Scanning the imported modules for forbidden forms kept
# missing new ones (a hook name built from parts, caller frame globals), so the import itself is
# the finding. AJA-4137: the rule has no exception. `from . import __version__` runs
# <app>/__version__.py when the package sets no such value, so that line is a finding too.
def import_lines(tree):
    """Every import line of a load-time file."""
    return {node.lineno for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))}


# AJA-4024: a module that still loads with the hooks may not change a module namespace either.
CODE_CALLS = {"exec", "eval"}


def load_time_write_lines(tree):
    """Lines of a module imported by a hooks file that can change a module namespace."""
    return opaque_hook_lines(tree) | {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            isinstance(node.func, ast.Name)
            and node.func.id in CODE_CALLS
            or isinstance(node.func, ast.Attribute)
            and node.func.attr in CODE_CALLS
        )
    }


SCHEDULER_HOOK = "scheduler_events"
WRITE_CALLS = {"setattr", "__setattr__", "__setitem__", "setdefault"}


def scheduler_write_lines(tree):
    """Lines outside a hooks file that write scheduler_events onto another object."""

    def named(node):
        return isinstance(node, ast.Constant) and node.value == SCHEDULER_HOOK

    def call_name(node):
        return node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)

    return {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == SCHEDULER_HOOK
        and not isinstance(node.ctx, ast.Load)
        or isinstance(node, ast.Subscript)
        and named(node.slice)
        and not isinstance(node.ctx, ast.Load)
        or isinstance(node, ast.keyword)
        and node.arg == SCHEDULER_HOOK
        or isinstance(node, ast.Dict)
        and any(named(key) for key in node.keys)
        or isinstance(node, ast.Call)
        and call_name(node) in WRITE_CALLS
        and any(named(argument) for argument in node.args)
    }


# AJA-4232 path A and E: code can create scheduled records, so the names themselves are findings.
SCHEDULED_NAMES = {
    "Scheduled Job Type",
    "Auto Repeat",
    "Auto Email Report",
    "Scheduler Event",
    "Days Before",
    "Days After",
    "Scheduled Job Log",
}


def folded_text(node):
    """Return the text of a string expression built from literals, or None."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = folded_text(node.left), folded_text(node.right)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = [folded_text(piece) for piece in node.values]
        return "".join(parts) if None not in parts else None
    return None


def scheduled_name_hits(tree):
    """Pairs of line and name for each spelled scheduled record type, date notification event or job log."""
    hits = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.BinOp, ast.JoinedStr)):
            text = folded_text(node)
            if text is not None and text.strip() in SCHEDULED_NAMES:
                hits.add((node.lineno, text.strip()))
    return hits


def scheduled_name_lines(tree):
    """Lines that spell a scheduled record type, a date notification event or the job log."""
    return {line for line, _ in scheduled_name_hits(tree)}


# AJA-4232 path B: any write to a hooks module or to frappe.get_hooks changes what Frappe reads.
GET_HOOKS = "get_hooks"


def hooks_references(tree):
    """Dotted names bound to a hooks module by an import."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[-1] == "hooks":
                    names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "hooks":
                    names.add(alias.asname or alias.name)
    return names


def dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def hook_module_write_lines(tree):
    """Lines that write to an imported hooks module or replace frappe.get_hooks."""
    references = hooks_references(tree)

    def is_hooks(node):
        name = dotted(node)
        return name is not None and (name in references or name.split(".")[-1] == "hooks")

    def literal(node, expected):
        return isinstance(node, ast.Constant) and node.value == expected

    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            if node.attr == GET_HOOKS or is_hooks(node.value):
                lines.add(node.lineno)
        elif isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load):
            if is_hooks(node.value) or literal(node.slice, GET_HOOKS):
                lines.add(node.lineno)
        elif isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name not in WRITE_CALLS | {"update", "delattr", "__delattr__"} or not node.args:
                continue
            target = node.func.value if isinstance(node.func, ast.Attribute) else node.args[0]
            if is_hooks(target) or any(literal(argument, GET_HOOKS) for argument in node.args):
                lines.add(node.lineno)
    return lines
