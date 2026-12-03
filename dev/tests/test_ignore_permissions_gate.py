"""Gate: every `ignore_permissions` bypass in app code complies with G-4.

Rule G-4 requires two safeguards for every production bypass under `apps/`
(excluding test files):

1. Every `ignore_permissions=True` call and every
   `*.flags.ignore_permissions = True` assignment must have a non-empty
   `# ignore-permissions: <reason>` comment on the same line or directly above
   the statement.
2. Every `*.flags.ignore_permissions = True` assignment must restore that flag
   in a `try ... finally` block so the flag cannot leak onto later operations.

Run without Frappe:

    python3.14 -B -m unittest dev/tests/test_ignore_permissions_gate.py
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import io
import re
import sys
import tempfile
import tokenize
import types
import unittest
from pathlib import Path
from unittest import mock

APPS = Path(__file__).resolve().parents[2] / "apps"
MARKER = "# ignore-permissions:"
PRAGMA_RE = re.compile(r"#\s*(?:nosemgrep|noqa|type:|ruff:|pylint:)")


def _comments_by_line(source: str) -> dict[int, str]:
    comments: dict[int, str] = {}
    reader = io.StringIO(source).readline
    for token in tokenize.generate_tokens(reader):
        if token.type == tokenize.COMMENT:
            comments[token.start[0]] = token.string
    return comments


def _has_valid_marker(comment: str) -> bool:
    index = comment.find(MARKER)
    if index == -1:
        return False
    if index > 0 and not comment[index - 1].isspace():
        return False
    reason = comment[index + len(MARKER) :]
    reason = PRAGMA_RE.split(reason, maxsplit=1)[0]
    return bool(reason.strip())


def _has_reason(
    lines: list[str],
    comments: dict[int, str],
    target_lines: set[int],
    statement_line: int,
) -> bool:
    for lineno in target_lines:
        comment = comments.get(lineno)
        if comment and _has_valid_marker(comment):
            return True

    index = statement_line - 2
    while index >= 0 and lines[index].strip().startswith("#"):
        comment = comments.get(index + 1)
        if comment and _has_valid_marker(comment):
            return True
        index -= 1

    for lineno in sorted(target_lines):
        if lineno <= statement_line:
            continue
        index = lineno - 2
        while index >= statement_line - 1 and lines[index].strip().startswith("#"):
            comment = comments.get(index + 1)
            if comment and _has_valid_marker(comment):
                return True
            index -= 1

    return False


def _is_truthy_constant(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value)


def _is_flags_attr(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "flags"


def _is_flags_ignore_permissions(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "ignore_permissions" and _is_flags_attr(node.value)
    if isinstance(node, ast.Subscript):
        return (
            _is_flags_attr(node.value)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == "ignore_permissions"
        )
    return False


def _flag_owner_expr(node: ast.Attribute | ast.Subscript) -> str:
    return ast.unparse(node.value)


def _flag_stores(node: ast.AST) -> list[ast.Attribute | ast.Subscript]:
    """Every flag that `node` writes, in any form."""
    return [
        part
        for part in ast.walk(node)
        if isinstance(part, (ast.Attribute, ast.Subscript))
        and isinstance(part.ctx, ast.Store)
        and _is_flags_ignore_permissions(part)
    ]


def _harmless_flag_targets(
    target: ast.expr, assigned: ast.expr | None
) -> list[ast.Attribute | ast.Subscript]:
    """Flag targets in `target` that provably get something other than a truthy constant from `assigned`."""
    if isinstance(target, (ast.Tuple, ast.List)):
        # A multiple assignment gives each target the value at the same place.
        # A starred part or a value of another shape cannot be paired, so nothing in it is proven.
        if (
            not isinstance(assigned, (ast.Tuple, ast.List))
            or len(target.elts) != len(assigned.elts)
            or any(isinstance(part, ast.Starred) for part in (*target.elts, *assigned.elts))
        ):
            return []
        return [
            found
            for part, part_value in zip(target.elts, assigned.elts)
            for found in _harmless_flag_targets(part, part_value)
        ]
    if _is_flags_ignore_permissions(target) and not _is_truthy_constant(assigned):
        return [target]
    return []


def _flag_assign_targets(stmt: ast.stmt) -> list[ast.Attribute | ast.Subscript]:
    """Flag targets that `stmt` may enable.

    The gate fails closed. Only a plain or evenly paired assignment can prove that a write does
    not enable the flag. Every other write counts as enabling it: a starred or unevenly paired
    assignment, a loop target, a with target or a comprehension target.
    """
    harmless: list[ast.Attribute | ast.Subscript] = []
    if isinstance(stmt, ast.Assign):
        harmless = [found for target in stmt.targets for found in _harmless_flag_targets(target, stmt.value)]
    elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
        # An annotation without a value assigns nothing.
        # An augmented assignment has one target and one value, like a plain assignment.
        harmless = _harmless_flag_targets(stmt.target, stmt.value)
    proven = {id(target) for target in harmless}
    return [
        target
        for expr in _iter_statement_exprs(stmt)
        for target in _flag_stores(expr)
        if id(target) not in proven
    ]


def _saved_flag_owner(snapshot_expr: ast.expr | None) -> str | None:
    flag_read = isinstance(snapshot_expr, (ast.Attribute, ast.Subscript))
    if flag_read and _is_flags_ignore_permissions(snapshot_expr):
        return _flag_owner_expr(snapshot_expr)
    if (
        isinstance(snapshot_expr, ast.Call)
        and isinstance(snapshot_expr.func, ast.Attribute)
        and snapshot_expr.func.attr == "get"
        and _is_flags_attr(snapshot_expr.func.value)
        and len(snapshot_expr.args) == 1
        and not snapshot_expr.keywords
        and isinstance(snapshot_expr.args[0], ast.Constant)
        and snapshot_expr.args[0].value == "ignore_permissions"
    ):
        return ast.unparse(snapshot_expr.func.value)
    return None


def _restores_flag(try_node: ast.stmt, owner_expr: str, saved: dict[str, str], enable: ast.stmt) -> bool:
    for index, stmt in enumerate(try_node.finalbody):
        if not isinstance(stmt, (ast.Assign, ast.AnnAssign)) or not isinstance(stmt.value, ast.Name):
            continue
        # Cleanup must reach the restore on every path. Any statement but another flag restore
        # may raise or leave, so only flag restores may come first.
        if not all(_is_flag_restore(earlier) for earlier in try_node.finalbody[:index]):
            continue
        name = stmt.value.id
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        if saved.get(name) != owner_expr or not any(
            _is_flags_ignore_permissions(target) and _flag_owner_expr(target) == owner_expr
            for target in targets
        ):
            continue
        # The last write in cleanup decides the value, so a later write to the same flag undoes the restore.
        if _writes_flag_after(try_node.finalbody[index + 1 :], owner_expr, name):
            continue
        # The snapshot must still hold its value when cleanup runs.
        # A branch that excludes the branch of the enable cannot run after it.
        excluded = _excluded_after(try_node, enable)
        # A loop around the enable runs its whole body again, so its order in the source does not count.
        repeated = _in_loops_around(try_node, enable)
        # The owner of the flag must also still be the same object, or the restore hits another one.
        if not any(
            (_bound_name(node) == name or _rebinds_owner(node, owner_expr))
            and id(node) not in excluded
            and (
                id(node) in repeated
                or (enable.lineno, enable.col_offset) <= (node.lineno, node.col_offset) < (stmt.lineno, stmt.col_offset)
            )
            for node in _executed_nodes([try_node])
        ):
            return True
    return False


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
# The names declared global in the scope that scan_source inspects now. None is the module scope.
_SCOPE_GLOBALS: list[frozenset[str] | None] = [None]


def _executed_nodes(stmts: list[ast.AST], escapes: bool = True):
    """Nodes that run in the scope of `stmts`. A function body runs only when the function is called.

    With `escapes`, a nested scope also yields a stored name for each outer name it may change.
    """
    pending: list[ast.AST] = list(reversed(stmts))
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, _SCOPES):
            # The decorators, default values and bases run when the definition runs.
            # Names bound in the body belong to the new scope.
            parts: list[ast.AST] = list(getattr(node, "decorator_list", []))
            if isinstance(node, ast.ClassDef):
                parts += [*node.bases, *node.keywords]
            else:
                parts += [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
            if escapes:
                module_names = _SCOPE_GLOBALS[-1]
                for name, is_global in sorted(_escaping_names(node)):
                    # A global write changes a local name only where that name is the module name.
                    if is_global and module_names is not None and name not in module_names:
                        continue
                    yield ast.copy_location(ast.Name(id=name, ctx=ast.Store()), node)
        elif isinstance(node, ast.comprehension):
            # The target of a comprehension is local to it. A walrus elsewhere in it still binds outside.
            parts = [node.iter, *node.ifs]
        else:
            parts = list(ast.iter_child_nodes(node))
        pending.extend(reversed(parts))


def _escaping_names(scope: ast.AST) -> set[tuple[str, bool]]:
    """(name, is_global) pairs that `scope` may bind in an enclosing scope.

    A class body runs at once. A function body may run once the function is called.
    """
    body = [scope.body] if isinstance(scope, ast.Lambda) else scope.body
    own = list(_executed_nodes(body, escapes=False))
    declared: dict[str, bool] = {}
    for node in own:
        if isinstance(node, (ast.Nonlocal, ast.Global)):
            for name in node.names:
                declared[name] = isinstance(node, ast.Global)
    bound = {_bound_name(node) for node in own if not isinstance(node, (ast.Nonlocal, ast.Global))}
    if not isinstance(scope, ast.ClassDef):
        # Parameters are local names of the function.
        arguments = scope.args
        parameters = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
        parameters += [arg for arg in (arguments.vararg, arguments.kwarg) if arg is not None]
        bound.update(parameter.arg for parameter in parameters)
    escaping = {(name, is_global) for name, is_global in declared.items() if name in bound}
    for child in own:
        if child is scope or not isinstance(child, _SCOPES):
            continue
        for name, is_global in _escaping_names(child):
            if is_global:
                escaping.add((name, True))
            elif name in declared:
                escaping.add((name, declared[name]))
            # A nonlocal name stops at the nearest function that binds it. Class scopes do not count.
            elif name not in bound or isinstance(scope, ast.ClassDef):
                escaping.add((name, False))
    return escaping


def _repeated_in_loop(loop: ast.stmt) -> set[int]:
    """Ids of the nodes that a later turn of `loop` runs again. Its else block runs once, after the last turn."""
    once = {id(inner) for part in loop.orelse for inner in ast.walk(part)}
    return {id(inner) for inner in ast.walk(loop) if inner is not loop and id(inner) not in once}


def _writes_flag_after(stmts: list[ast.stmt], owner_expr: str, saved_name: str) -> bool:
    """True when `stmts` write the flag of `owner_expr` with anything but the unchanged `saved_name`."""
    nodes = list(_executed_nodes(stmts))
    # A rebound snapshot or owner no longer holds the old value, so writing it again is no restore.
    rebinds = [node for node in nodes if _bound_name(node) == saved_name or _rebinds_owner(node, owner_expr)]
    # A loop runs its body again, so a rebind later in the body also runs before the next write.
    loops = [
        _repeated_in_loop(node)
        for root in stmts
        for node in ast.walk(root)
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While))
    ]

    # Only one branch of an if statement runs in one pass.
    branches = [
        ({id(inner) for part in node.body for inner in ast.walk(part)},
         {id(inner) for part in node.orelse for inner in ast.walk(part)})
        for root in stmts
        for node in ast.walk(root)
        if isinstance(node, ast.If)
    ]

    def in_other_branch(rebind: ast.AST, write: ast.stmt) -> bool:
        return any(
            (id(rebind) in body and id(write) in orelse) or (id(rebind) in orelse and id(write) in body)
            for body, orelse in branches
        )

    def rebound_before(write: ast.stmt) -> bool:
        return any(
            # A later loop turn may take the other branch, so a shared loop comes first.
            any(id(write) in loop and id(rebind) in loop for loop in loops)
            # A node without a position counts as earlier, which keeps the check strict.
            or (
                (getattr(rebind, "lineno", 0), getattr(rebind, "col_offset", 0)) < (write.lineno, write.col_offset)
                and not in_other_branch(rebind, write)
            )
            for rebind in rebinds
        )

    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            same_restore = (
                isinstance(node.value, ast.Name) and node.value.id == saved_name and not rebound_before(node)
            )
        elif isinstance(node, (ast.AugAssign, ast.Delete)):
            targets = node.targets if isinstance(node, ast.Delete) else [node.target]
            same_restore = False
        else:
            continue
        if not same_restore and any(
            _is_flags_ignore_permissions(target) and _flag_owner_expr(target) == owner_expr
            for target in targets
        ):
            return True
    return False


@functools.cache
def _owner_names(owner_expr: str) -> frozenset[str]:
    owner_tree = ast.parse(owner_expr, mode="eval")
    return frozenset(part.id for part in ast.walk(owner_tree) if isinstance(part, ast.Name))


def _rebinds_owner(node: ast.AST, owner_expr: str) -> bool:
    """True when `node` binds a name or a part of `owner_expr`, such as doc in doc.flags."""
    bound = _bound_name(node)
    if bound is not None:
        return bound in _owner_names(owner_expr)
    if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
        written = ast.unparse(node)
        return owner_expr == written or owner_expr.startswith((written + ".", written + "["))
    return False


def _without_stale(saved: dict[str, str], roots: list[ast.AST]) -> dict[str, str]:
    """The snapshots that `roots` leave valid: neither the snapshot nor its owner is rebound."""
    changes = list(_executed_nodes(roots))
    return {
        name: owner
        for name, owner in saved.items()
        if not any(_bound_name(node) == name or _rebinds_owner(node, owner) for node in changes)
    }


def _is_flag_restore(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if not isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        return False
    if not isinstance(stmt.value, (ast.Name, ast.Constant)):
        return False
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return all(_is_flags_ignore_permissions(target) for target in targets)


def _contains(roots: list[ast.AST], target: ast.AST) -> bool:
    return any(node is target for root in roots for node in ast.walk(root))


def _in_loops_around(try_node: ast.stmt, enable: ast.stmt) -> set[int]:
    """Ids of nodes inside the loops of `try_node` that hold `enable`."""
    repeated: set[int] = set()
    for node in ast.walk(try_node):
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            turn = _repeated_in_loop(node)
            if id(enable) in turn:
                repeated.update(turn)
    return repeated


def _excluded_after(try_node: ast.stmt, enable: ast.stmt) -> set[int]:
    """Ids of nodes in branches that cannot run once the branch holding `enable` ran."""
    excluded: set[int] = set()
    repeated = _in_loops_around(try_node, enable)

    def exclude(branches: list[list[ast.AST]]) -> None:
        for branch in branches:
            excluded.update(id(node) for root in branch for node in ast.walk(root))

    for node in ast.walk(try_node):
        # A later loop turn may take the other branch.
        if id(node) in repeated:
            continue
        if isinstance(node, ast.If):
            if _contains(node.body, enable):
                exclude([node.orelse])
            elif _contains(node.orelse, enable):
                exclude([node.body])
        elif _is_try_stmt(node):
            # The else block runs only when no handler ran. Only one plain except handler runs,
            # but several except* handlers can run for one exception group.
            for except_clause in node.handlers:
                if _contains([except_clause], enable):
                    others = [] if not isinstance(node, ast.Try) else [
                        [other] for other in node.handlers if other is not except_clause
                    ]
                    exclude([*others, node.orelse])
        elif hasattr(ast, "Match") and isinstance(node, ast.Match):
            for index, case in enumerate(node.cases):
                if _contains(case.body, enable):
                    exclude([other.body for other in node.cases if other is not case])
                    # Python stops at the first matching case, so later patterns and guards do not run.
                    exclude([
                        [later.pattern, *([later.guard] if later.guard is not None else [])]
                        for later in node.cases[index + 1 :]
                    ])
    return excluded


def _bound_name(node: ast.AST) -> str | None:
    """The name that `node` binds or deletes, or None."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return node.id
    # A def or class statement binds its name in the enclosing block. So does an import.
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.alias):
        return node.asname or node.name.split(".")[0]
    # An except handler binds its name and deletes it at the end of the handler.
    if isinstance(node, ast.ExceptHandler):
        return node.name
    # Capture patterns of a match statement bind names too.
    if hasattr(ast, "MatchAs") and isinstance(node, (ast.MatchAs, ast.MatchStar)):
        return node.name
    if hasattr(ast, "MatchMapping") and isinstance(node, ast.MatchMapping):
        return node.rest
    return None


def _is_try_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Try):
        return True
    return hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)


def _iter_statement_exprs(stmt: ast.stmt):
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.ExceptHandler):
            # The exception type of a handler is evaluated as part of the try statement.
            if child.type is not None:
                yield child.type
            continue
        if isinstance(child, ast.stmt):
            continue
        if hasattr(ast, "match_case") and isinstance(child, ast.match_case):
            # The guard runs before the body, so its calls belong to the match statement.
            if child.guard is not None:
                yield child.guard
            continue
        yield child


def scan_source(source: str) -> list[tuple[int, str]]:
    """Return sorted (line, code) pairs for G-4 violations in `source`."""
    tree = ast.parse(source)
    lines = source.splitlines()
    comments = _comments_by_line(source)
    findings: set[tuple[int, str]] = set()

    def inspect_block(
        stmts: list[ast.stmt], active_tries: tuple[ast.stmt, ...], snapshots: dict[str, str]
    ) -> dict[str, str]:
        """Inspect `stmts` and return the snapshots that still hold after the block."""
        saved = snapshots.copy()
        for index, stmt in enumerate(stmts):
            for target in _flag_assign_targets(stmt):
                owner_expr = _flag_owner_expr(target)
                target_lines = {stmt.lineno, target.lineno}
                if not _has_reason(lines, comments, target_lines, stmt.lineno):
                    findings.add((stmt.lineno, "missing-reason"))

                restored = any(_restores_flag(enclosing, owner_expr, saved, stmt) for enclosing in active_tries)
                if not restored and index + 1 < len(stmts) and _is_try_stmt(stmts[index + 1]):
                    restored = _restores_flag(stmts[index + 1], owner_expr, saved, stmt)
                if not restored:
                    findings.add((stmt.lineno, "missing-finally"))

            for expr in _iter_statement_exprs(stmt):
                for node in ast.walk(expr):
                    if not isinstance(node, ast.Call):
                        continue
                    for keyword in node.keywords:
                        if keyword.arg == "ignore_permissions" and _is_truthy_constant(keyword.value):
                            target_lines = {stmt.lineno, node.lineno, keyword.lineno}
                            if not _has_reason(lines, comments, target_lines, stmt.lineno):
                                findings.add((keyword.lineno, "missing-reason"))

            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                declared_global = frozenset(
                    name
                    for node in _executed_nodes(stmt.body, escapes=False)
                    if isinstance(node, ast.Global)
                    for name in node.names
                )
                _SCOPE_GLOBALS.append(declared_global)
                try:
                    inspect_block(stmt.body, (), {})
                finally:
                    _SCOPE_GLOBALS.pop()
            elif _is_try_stmt(stmt):
                protected = (*active_tries, stmt)
                after_body = inspect_block(stmt.body, protected, saved)
                # A handler may run after any part of the try body, so a name the body rebinds is no snapshot.
                in_handler = _without_stale(saved, stmt.body)
                # Python tries the except headers in order, so a body runs after its own and every earlier header.
                earlier: list[ast.AST] = []
                for except_clause in stmt.handlers:
                    if except_clause.type is not None:
                        earlier.append(except_clause.type)
                    # "except ... as name" rebinds the name for its own block.
                    in_clause = {
                        name: owner
                        for name, owner in _without_stale(in_handler, earlier).items()
                        if except_clause.name not in {name, *_owner_names(owner)}
                    }
                    inspect_block(except_clause.body, protected, in_clause)
                    if not isinstance(stmt, ast.Try):
                        # Several except* blocks can run for one exception group, so a later block
                        # also runs after the earlier blocks and their names.
                        earlier.append(except_clause)
                # The else block runs after the whole try body.
                inspect_block(stmt.orelse, protected, after_body)
                # Cleanup may run after any part of the body, a handler or the else block.
                in_finally = _without_stale(saved, [*stmt.body, *stmt.handlers, *stmt.orelse])
                inspect_block(stmt.finalbody, active_tries, in_finally)
            else:
                is_match = hasattr(ast, "Match") and isinstance(stmt, ast.Match)
                # The header runs first: a loop target, a with name or a walrus can rebind a snapshot.
                # In a match statement only the subject runs first. The cases run in order below.
                header = [stmt.subject] if is_match else list(_iter_statement_exprs(stmt))
                in_block = _without_stale(saved, header)
                # A loop turn may run after the rest of the previous turn changed a snapshot.
                if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                    in_block = _without_stale(in_block, stmt.body)
                for field_name in ("body", "orelse", "finalbody"):
                    nested = getattr(stmt, field_name, None)
                    if isinstance(nested, list):
                        inspect_block(nested, active_tries, in_block)
                if is_match:
                    # A case body runs after its own pattern and guard. A case whose guard failed has
                    # already bound its pattern names and run its guard, so a later case sees those too.
                    # A later case never runs before an earlier body, so its pattern and guard do not count.
                    tried: list[ast.AST] = []
                    for case in stmt.cases:
                        tried.append(case.pattern)
                        if case.guard is not None:
                            tried.append(case.guard)
                        inspect_block(case.body, active_tries, _without_stale(in_block, tried))

            if saved:
                saved = _without_stale(saved, [stmt])
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                owner = _saved_flag_owner(stmt.value)
                if owner is not None:
                    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            saved[target.id] = owner
        return saved

    inspect_block(tree.body, (), {})
    return sorted(findings)


def app_files(root: Path = APPS) -> list[Path]:
    files = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).parts
        if (
            any(part in ("tests", "test") for part in parts)
            or path.name.startswith("test_")
            or path.name.endswith("_test.py")
        ):
            continue
        files.append(path)
    return files


def gate_problems(root: Path = APPS) -> list[str]:
    """Every G-4 violation under `root`, formatted as `path:line [code]`."""
    problems = []
    for path in app_files(root):
        rel = path.relative_to(root).as_posix()
        for line, code in scan_source(path.read_text(encoding="utf-8")):
            problems.append(f"{rel}:{line} [{code}]")
    return problems


class IgnorePermissionsGateTest(unittest.TestCase):
    def test_app_code_complies_with_g4(self):
        self.maxDiff = None
        message = (
            "Every ignore_permissions=True call and *.flags.ignore_permissions = True "
            "assignment must have a '# ignore-permissions: <reason>' comment, and flag "
            "assignments must restore the previous value in a try/finally block (G-4)."
        )
        self.assertEqual(gate_problems(), [], message)

    def test_scan_finds_app_files(self):
        self.assertGreater(len(app_files()), 50)


class DetectorTest(unittest.TestCase):
    def test_call_without_reason_is_caught(self):
        source = (
            "import frappe\n"
            "doc.save(ignore_permissions=True)\n"
            "frappe.delete_doc('ToDo', '1', ignore_permissions=True)\n"
        )
        self.assertEqual(
            scan_source(source),
            [(2, "missing-reason"), (3, "missing-reason")],
        )

    def test_ignore_permissions_false_is_allowed(self):
        source = "import frappe\nfrappe.get_list('ToDo', ignore_permissions=False)\n"
        self.assertEqual(scan_source(source), [])

    def test_empty_reason_and_pragma_only_reason_fail(self):
        source = (
            "# ignore-permissions:\n"
            "doc.save(ignore_permissions=True)\n"
            "# ignore-permissions:   \n"
            "doc.insert(ignore_permissions=True)\n"
            "doc.delete(ignore_permissions=True)  "
            "# ignore-permissions:  # nosemgrep: frappe-ignore-permissions\n"
        )
        self.assertEqual(
            scan_source(source),
            [(2, "missing-reason"), (4, "missing-reason"), (5, "missing-reason")],
        )

    def test_far_comment_and_string_literal_marker_fail(self):
        source = (
            "# ignore-permissions: separated by code.\n"
            "x = 1\n"
            "doc.save(ignore_permissions=True)\n"
            "# ignore-permissions: separated by blank line.\n"
            "\n"
            "doc.insert(ignore_permissions=True)\n"
            "doc.save('# ignore-permissions: inside string', ignore_permissions=True)\n"
        )
        self.assertEqual(
            scan_source(source),
            [(3, "missing-reason"), (6, "missing-reason"), (7, "missing-reason")],
        )

    def test_valid_call_comments_pass(self):
        source = (
            "# ignore-permissions: internal system write after role check.\n"
            "doc.save(ignore_permissions=True)\n"
            "# Additional context line.\n"
            "# ignore-permissions: verified webhook inserts internal notice.\n"
            "doc.insert(\n"
            "\tignore_permissions=True,\n"
            ")\n"
            "doc.delete(ignore_permissions=True)  "
            "# ignore-permissions: retention purge.  # nosemgrep: frappe-ignore-permissions\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_flag_assignment_without_finally_is_caught(self):
        source = (
            "# ignore-permissions: Tenant Admin syncs plain-role users.\n"
            "user.flags.ignore_permissions = True\n"
            "user.save()\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-finally")])

    def test_flag_assignment_with_gap_before_try_finally_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "prepare(doc)\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_flag_enabled_in_a_multiple_assignment_is_caught(self):
        for source in (
            "doc.flags.ignore_permissions, doc.status = True, 'Open'\n",
            "[doc.status, doc.flags.ignore_permissions] = ['Open', True]\n",
            "(doc.status, (doc.flags.ignore_permissions, count)) = ('Open', (1, 0))\n",
            "other = doc.flags.ignore_permissions, doc.status = True, 'Open'\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [(1, "missing-finally"), (1, "missing-reason")])
        # The value paired with the flag decides. A truthy value for another name does not enable the flag.
        self.assertEqual(scan_source("doc.flags.ignore_permissions, doc.status = False, 'Open'\n"), [])

    def test_flag_in_a_starred_assignment_is_caught(self):
        source = (
            "def enable(doc):\n"
            "\tdoc.flags.ignore_permissions, *rest = True, 1, 2\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-finally"), (2, "missing-reason")])

    def test_flag_written_in_an_unknown_form_is_caught(self):
        # The gate cannot pair these writes with a value, so each one counts as enabling the flag.
        for source in (
            "*rest, doc.flags.ignore_permissions = 1, 2, True\n",
            "doc.status, (doc.flags.ignore_permissions, *rest) = 'Open', (True, 1)\n",
            "doc.flags.ignore_permissions, doc.status = load()\n",
            "doc.status, (doc.flags.ignore_permissions, count) = 'Open', load()\n",
            "doc.flags.ignore_permissions, doc.status = True, 'Open', 1\n",
            "doc.flags['ignore_permissions'], *rest = True, 1, 2\n",
            "doc.flags.ignore_permissions |= True\n",
            "for doc.flags.ignore_permissions in (True,):\n\tdoc.save()\n",
            "with grant() as doc.flags.ignore_permissions:\n\tdoc.save()\n",
            "with grant() as (doc.flags.ignore_permissions, other):\n\tdoc.save()\n",
            "names = [0 for doc.flags.ignore_permissions in (True,)]\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [(1, "missing-finally"), (1, "missing-reason")])

    def test_flag_written_in_a_known_form_with_another_value_is_allowed(self):
        for source in (
            "doc.flags.ignore_permissions = previous\n",
            "doc.flags.ignore_permissions = False\n",
            "doc.flags.ignore_permissions: bool\n",
            "doc.flags.ignore_permissions, doc.status = previous, 'Open'\n",
            "doc.status, *rest = 'Open', True, 1\n",
            "doc.flags.ignore_permissions |= previous\n",
            "del doc.flags.ignore_permissions\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(scan_source(source), [])

    def test_flag_assignment_without_reason_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-reason")])

    def test_flag_assignment_with_invalid_finally_restore_is_caught(self):
        empty_finally = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tpass\n"
        )
        wrong_target = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tother.flags.ignore_permissions = previous\n"
        )
        stays_true = (
            "# ignore-permissions: internal write.\n"
            "doc.flags.ignore_permissions = True\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = True\n"
        )
        self.assertEqual(scan_source(empty_finally), [(2, "missing-finally")])
        self.assertEqual(scan_source(wrong_target), [(2, "missing-finally")])
        self.assertEqual(
            scan_source(stays_true),
            [(2, "missing-finally"), (6, "missing-finally"), (6, "missing-reason")],
        )

    def test_flag_assignment_inside_nested_function_in_try_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "\tdef helper():\n"
            "\t\t# ignore-permissions: internal write.\n"
            "\t\tdoc.flags.ignore_permissions = True\n"
            "\t\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_restore_requires_a_saved_value_from_the_same_flag(self):
        for restored_expr in ("doc.flags.ignore_permissions", "unrelated", "other_previous", "False"):
            with self.subTest(restored_expr=restored_expr):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "other_previous = other.flags.ignore_permissions\n"
                    "try:\n"
                    "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    "finally:\n"
                    f"    doc.flags.ignore_permissions = {restored_expr}\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_finally_restores_flag_enabled_in_handler_or_else(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        for handler_body, else_body in ((enable, "    pass\n"), ("    pass\n", enable)):
            with self.subTest(handler_body=handler_body):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n    prepare()\n"
                    f"except ValueError:\n{handler_body}"
                    f"else:\n{else_body}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [])

    def test_try_body_overwrite_of_the_saved_value_is_caught_in_handler_and_else(self):
        # The try body may rebind the snapshot before the handler or the else block runs.
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        for handler_body, else_body, enable_line in ((enable, "    pass\n", 6), ("    pass\n", enable, 8)):
            with self.subTest(enable_line=enable_line):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n    previous = True\n    prepare()\n"
                    f"except ValueError:\n{handler_body}"
                    f"else:\n{else_body}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(enable_line, "missing-finally")])

    def test_try_body_overwrite_of_the_saved_value_is_caught_in_finally(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    previous = True\n"
            "finally:\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(6, "missing-finally")])

    def test_overwrite_in_a_branch_that_cannot_follow_the_enable_passes(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        branches = {
            "other handler": (
                f"    prepare()\nexcept ValueError:\n    {enable}except TypeError:\n    previous = None\n"
            ),
            "else after handler": (
                f"    prepare()\nexcept ValueError:\n    {enable}else:\n    previous = None\n"
            ),
            "if and else": f"    if ready:\n        {enable}    else:\n        previous = None\n",
        }
        for branch, try_part in branches.items():
            with self.subTest(branch=branch):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    f"try:\n{try_part}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [])

    def test_overwrite_in_another_branch_on_a_later_loop_turn_is_caught(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        overwrite = "previous = None\n"
        # The overwrite may come after or before the enable in the source.
        for first, second, enable_line in ((enable, overwrite, 5), (overwrite, enable, 7)):
            with self.subTest(enable_line=enable_line):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    "try:\n"
                    "    for record in records:\n"
                    "        if record.ready:\n"
                    f"            {first}"
                    "        else:\n"
                    f"            {second}"
                    "finally:\n    doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(enable_line, "missing-finally")])

    @unittest.skipUnless(hasattr(ast, "TryStar"), "except* needs Python 3.11")
    def test_overwrite_in_another_except_star_block_is_caught(self):
        # Several except* blocks can run for one exception group.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    prepare()\n"
            "except* ValueError:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "except* TypeError:\n    previous = None\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_only_flag_restores_may_come_before_the_restore_in_finally(self):
        # Any other statement may raise or leave, so the restore must not wait for it.
        before_restore = (
            "audit()\n",
            "if done:\n            return\n",
            "raise RuntimeError()\n",
            "try:\n            raise ValueError()\n        except ValueError:\n            pass\n",
            "def report():\n            return None\n",
        )
        for statement in before_restore:
            with self.subTest(statement=statement):
                source = (
                    "def write(doc, done):\n"
                    "    previous = doc.flags.ignore_permissions\n"
                    "    try:\n"
                    "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    "    finally:\n"
                    f"        {statement}"
                    "        doc.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_pass_may_come_before_the_restore_in_finally(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n    pass\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_rebinding_the_flag_owner_before_the_restore_is_caught(self):
        # The restore would write the old value to another document.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    doc = other_doc\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_rebinding_the_flag_owner_after_the_snapshot_is_caught(self):
        # The snapshot belongs to the first document, so it cannot restore the second one.
        for rebind in ("doc = other_doc\n", "self.doc = other_doc\n"):
            owner = "self.doc" if rebind.startswith("self.") else "doc"
            with self.subTest(rebind=rebind):
                source = (
                    f"previous = {owner}.flags.ignore_permissions\n"
                    f"{rebind}"
                    "try:\n"
                    f"    {owner}.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                    f"finally:\n    {owner}.flags.ignore_permissions = previous\n"
                )
                self.assertEqual(scan_source(source), [(4, "missing-finally")])

    def test_loop_target_that_rebinds_the_flag_owner_is_caught(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        sources = {
            "loop in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    for doc in records:\n        {enable}finally:\n    {restore}",
                [(4, "missing-finally")],
            ),
            "try in loop": (
                "previous = doc.flags.ignore_permissions\n"
                f"for doc in records:\n    try:\n        {enable}    finally:\n        {restore}",
                [(4, "missing-finally")],
            ),
        }
        for layout, (source, expected) in sources.items():
            with self.subTest(layout=layout):
                self.assertEqual(scan_source(source), expected)

    def test_snapshot_changed_later_in_the_loop_body_is_caught(self):
        # A later loop turn restores the value that the end of the previous turn wrote.
        try_block = (
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n        doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            f"for record in records:\n{try_block}    previous = True\n"
        )
        fresh = f"for record in records:\n    previous = doc.flags.ignore_permissions\n{try_block}"
        self.assertEqual(scan_source(stale), [(4, "missing-finally")])
        self.assertEqual(scan_source(fresh), [])

    def test_other_flag_restores_may_come_before_the_restore_in_finally(self):
        source = (
            "def write(doc, other):\n"
            "    previous = doc.flags.ignore_permissions\n"
            "    other_previous = other.flags.ignore_permissions\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "        other.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        other.flags.ignore_permissions = other_previous\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_flag_written_again_after_the_restore_in_finally_is_caught(self):
        # The last write in cleanup decides the flag value for later operations.
        head = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        later_writes = {
            "name": "    doc.flags.ignore_permissions = stale_value\n",
            "subscript": '    doc.flags["ignore_permissions"] = stale_value\n',
            "augmented": "    doc.flags.ignore_permissions |= stale_value\n",
        }
        for name, write in later_writes.items():
            with self.subTest(write=name):
                self.assertEqual(scan_source(head + write), [(3, "missing-finally")])
        self.assertEqual(scan_source(head + "    doc.flags.ignore_permissions = previous\n"), [])
        self.assertEqual(scan_source(head + "    other.flags.ignore_permissions = stale_value\n"), [])

    def test_saved_value_changed_between_two_restores_in_finally_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
            "    previous = stale_value\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_flag_write_in_a_local_function_after_the_restore_is_ignored(self):
        # Defining a function does not run its body.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
            "    def later():\n"
            "        previous = doc.flags.ignore_permissions\n"
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [])

    def test_local_assignment_in_a_nested_function_does_not_spoil_the_snapshot(self):
        # A name assigned inside a function is local to it and the body runs only when called.
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        nested = "def later():\n{indent}    previous = None\n"
        layouts = {
            "in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}    " + nested.format(indent="    ") + f"finally:\n    {restore}"
            ),
            "between snapshot and try": (
                "previous = doc.flags.ignore_permissions\n"
                + nested.format(indent="")
                + f"try:\n    {enable}finally:\n    {restore}"
            ),
            "lambda in try": (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}    later = lambda: (previous := None)\nfinally:\n    {restore}"
            ),
        }
        for layout, source in layouts.items():
            with self.subTest(layout=layout):
                self.assertEqual(scan_source(source), [])
        # The function name itself is bound in the enclosing block.
        rebinds = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    def previous():\n        pass\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(rebinds), [(3, "missing-finally")])
        imports = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    import json as previous\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(imports), [(3, "missing-finally")])

    def test_comprehension_target_does_not_spoil_the_snapshot(self):
        # A comprehension target is local to it, but a walrus inside binds in the enclosing block.
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"
        for expression in (
            "[previous for previous in values]",
            "{previous for previous in values}",
            "{previous: 1 for previous in values}",
            "list(previous for previous in values)",
        ):
            with self.subTest(expression=expression):
                source = (
                    "previous = doc.flags.ignore_permissions\n"
                    f"try:\n    {enable}    {expression}\nfinally:\n    {restore}"
                )
                self.assertEqual(scan_source(source), [])
        walrus = (
            "previous = doc.flags.ignore_permissions\n"
            f"try:\n    {enable}    [(previous := item) for item in values]\nfinally:\n    {restore}"
        )
        self.assertEqual(scan_source(walrus), [(3, "missing-finally")])

    def test_scope_of_class_bodies_and_nonlocal_names_is_respected(self):
        enable = "doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "doc.flags.ignore_permissions = previous\n"

        def wrap(block: str) -> str:
            return (
                "previous = doc.flags.ignore_permissions\n"
                f"try:\n    {enable}{block}finally:\n    {restore}"
            )

        # A name assigned in a class body belongs to the class.
        self.assertEqual(scan_source(wrap("    class Holder:\n        previous = None\n")), [])
        # A nested function that declares the name nonlocal or global may change it when called.
        for declaration in ("nonlocal", "global"):
            with self.subTest(declaration=declaration):
                block = (
                    "    def reset():\n"
                    f"        {declaration} previous\n"
                    "        previous = None\n"
                    "    reset()\n"
                )
                self.assertEqual(scan_source(wrap(block)), [(3, "missing-finally")])
        # A declared name that the body only reads does not change.
        for declaration in ("nonlocal", "global"):
            with self.subTest(read_only=declaration):
                block = f"    def read():\n        {declaration} previous\n        return previous\n    read()\n"
                self.assertEqual(scan_source(wrap(block)), [])
        # Each name belongs to the scope that binds it. A nested function may have its own local name,
        # or it may pass a nonlocal name further out.
        own_local = (
            "    def read():\n"
            "        nonlocal previous\n"
            "        def inner():\n"
            "            previous = None\n"
            "        return previous\n"
        )
        passed_on = (
            "    def outer():\n"
            "        nonlocal previous\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        passes_through = (
            "    def outer():\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        stops_at_local = (
            "    def outer():\n"
            "        previous = None\n"
            "        def inner():\n"
            "            nonlocal previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        global_skips_local = (
            "    def outer():\n"
            "        previous = None\n"
            "        def inner():\n"
            "            global previous\n"
            "            previous = None\n"
            "        inner()\n"
        )
        layouts = {
            "own local": (own_local, []),
            "passed on": (passed_on, [(3, "missing-finally")]),
            "passes through": (passes_through, [(3, "missing-finally")]),
            "stops at local": (stops_at_local, []),
            "global skips local": (global_skips_local, [(3, "missing-finally")]),
        }
        for layout, (block, expected) in layouts.items():
            with self.subTest(scope=layout):
                self.assertEqual(scan_source(wrap(block)), expected)
        # A class body runs when the class is defined, so its nonlocal or global name changes outside.
        for declaration in ("nonlocal", "global"):
            with self.subTest(class_declaration=declaration):
                block = f"    class Holder:\n        {declaration} previous\n        previous = None\n"
                self.assertEqual(scan_source(wrap(block)), [(3, "missing-finally")])

    def test_parameters_and_global_writes_follow_python_scopes(self):
        enable = "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        restore = "        doc.flags.ignore_permissions = previous\n"

        def in_function(block: str, declaration: str = "") -> str:
            return (
                "def write(doc):\n"
                + (f"    {declaration}\n" if declaration else "")
                + "    previous = doc.flags.ignore_permissions\n"
                + f"    try:\n{enable}{block}    finally:\n{restore}"
            )

        # A parameter is a local name, so a nonlocal write inside stops there.
        parameter = (
            "        def helper(previous):\n"
            "            def inner():\n"
            "                nonlocal previous\n"
            "                previous = None\n"
            "            inner()\n"
        )
        # A global write changes the module name, not the local snapshot of a function.
        global_write = (
            "        def reset():\n"
            "            global previous\n"
            "            previous = None\n"
            "        reset()\n"
        )
        self.assertEqual(scan_source(in_function(parameter)), [])
        self.assertEqual(scan_source(in_function(global_write)), [])
        # When the function itself declares the name global, the snapshot is the module name.
        self.assertEqual(
            scan_source(in_function(global_write, "global previous")), [(5, "missing-finally")]
        )

    def test_restore_counts_only_rebinds_that_run_before_it(self):
        def finally_body(cleanup: str) -> str:
            return (
                "def write(doc, cond):\n"
                "    previous = doc.flags.ignore_permissions\n"
                "    try:\n"
                "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                "    finally:\n" + cleanup
            )

        # Both writes run before the snapshot changes, so both restore the old value.
        later_rebind = (
            "        doc.flags.ignore_permissions = previous\n"
            "        if cond:\n"
            "            doc.flags.ignore_permissions = previous\n"
            "        previous = None\n"
        )
        self.assertEqual(scan_source(finally_body(later_rebind)), [])
        # A write after the snapshot changes no longer restores the old value.
        earlier_rebind = (
            "        doc.flags.ignore_permissions = previous\n"
            "        previous = None\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(earlier_rebind)), [(4, "missing-finally")])
        # In a loop the later rebind runs before the next round of the write.
        loop_rebind = (
            "        for _ in range(2):\n"
            "            doc.flags.ignore_permissions = previous\n"
            "            previous = None\n"
        )
        self.assertEqual(scan_source(finally_body(loop_rebind)), [(4, "missing-finally")])

    def test_rebind_in_the_other_if_branch_does_not_spoil_the_restore(self):
        def finally_body(cleanup: str) -> str:
            return (
                "def write(doc, cond):\n"
                "    previous = doc.flags.ignore_permissions\n"
                "    try:\n"
                "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
                "    finally:\n"
                "        doc.flags.ignore_permissions = previous\n" + cleanup
            )

        # Only one of the two branches runs, so the write in else still sees the old value.
        other_branch = (
            "        if cond:\n"
            "            previous = None\n"
            "        else:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(other_branch)), [])
        # A loop may take the if branch first and the else branch on a later turn.
        looped = (
            "        for _ in range(2):\n"
            "            if cond():\n"
            "                previous = None\n"
            "            else:\n"
            "                doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(looped)), [(4, "missing-finally")])
        # A rebind in the same branch still runs before the write.
        same_branch = (
            "        if cond:\n"
            "            previous = None\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(finally_body(same_branch)), [(4, "missing-finally")])

    def test_else_block_of_a_loop_is_not_a_new_loop_turn(self):
        # The else block runs once after the loop, so its rebind comes after every write in the body.
        after_the_writes = (
            "def write(doc, items):\n"
            "    previous = doc.flags.ignore_permissions\n"
            "    try:\n"
            "        doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
            "        for _ in items:\n"
            "            doc.flags.ignore_permissions = previous\n"
            "        else:\n"
            "            previous = None\n"
        )
        self.assertEqual(scan_source(after_the_writes), [])
        # A write in the else block runs after a rebind in the loop body.
        write_in_else = after_the_writes.replace(
            "            doc.flags.ignore_permissions = previous\n"
            "        else:\n"
            "            previous = None\n",
            "            previous = None\n"
            "        else:\n"
            "            doc.flags.ignore_permissions = previous\n",
        )
        self.assertEqual(scan_source(write_in_else), [(4, "missing-finally")])
        # An enable in the else block runs once, after every rebind in the loop body.
        enable_in_else = (
            "def write(doc, items):\n"
            "    try:\n"
            "        for item in items:\n"
            "            previous = item\n"
            "        else:\n"
            "            previous = doc.flags.ignore_permissions\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    finally:\n"
            "        doc.flags.ignore_permissions = previous\n"
        )
        self.assertNotIn((7, "missing-finally"), scan_source(enable_in_else))

    def test_except_name_that_rebinds_the_saved_value_is_caught(self):
        # Python binds the exception to the name and deletes the name when the handler ends.
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    prepare()\n"
            "except ValueError as previous:\n    pass\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_enable_inside_a_handler_whose_name_rebinds_the_saved_value_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n    prepare()\n"
            "except ValueError as previous:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(5, "missing-finally")])

    def test_except_header_that_rebinds_the_saved_value_is_caught(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        start = "previous = doc.flags.ignore_permissions\ntry:\n    prepare()\n"
        end = "finally:\n    doc.flags.ignore_permissions = previous\n"
        # The header runs before the handler body, so the snapshot is gone when the body enables the flag.
        own_header = start + "except (previous := ValueError):\n" + enable + end
        self.assertEqual(scan_source(own_header), [(5, "missing-finally")])
        # Python tries the headers in order, so an earlier header also runs before a later body.
        earlier_header = start + "except (previous := ValueError):\n    pass\nexcept TypeError:\n" + enable + end
        self.assertEqual(scan_source(earlier_header), [(7, "missing-finally")])
        # A later header does not run once an earlier handler matched.
        later_header = start + "except TypeError:\n" + enable + "except (previous := ValueError):\n    pass\n" + end
        self.assertEqual(scan_source(later_header), [])

    def test_rebind_in_an_earlier_except_star_block_is_caught(self):
        enable = "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        start = "previous = doc.flags.ignore_permissions\ntry:\n    prepare()\n"
        end = "finally:\n    doc.flags.ignore_permissions = previous\n"
        # Several except* blocks can run for one exception group, each after the earlier ones.
        star = start + "except* ValueError:\n    previous = None\nexcept* TypeError:\n" + enable + end
        self.assertEqual(scan_source(star), [(7, "missing-finally")])
        named = start + "except* ValueError as previous:\n    pass\nexcept* TypeError:\n" + enable + end
        self.assertEqual(scan_source(named), [(7, "missing-finally")])
        # Only one plain except block runs, so an earlier block cannot run before a later one.
        plain = star.replace("except*", "except")
        self.assertEqual(scan_source(plain), [])

    def test_call_in_an_except_header_needs_a_reason(self):
        source = (
            "try:\n    prepare()\n"
            "except pick(doc.save(ignore_permissions=True)):\n"
            "    pass\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-reason")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_call_in_a_case_guard_needs_a_reason(self):
        source = (
            "match command:\n"
            "    case _ if doc.save(ignore_permissions=True):\n"
            "        pass\n"
        )
        self.assertEqual(scan_source(source), [(2, "missing-reason")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_capture_in_an_earlier_case_that_rebinds_the_saved_value_is_caught(self):
        # "case previous if allow" binds previous first. When allow is false, the next case runs
        # with the rebound name, so its cleanup does not restore the old flag value.
        body = (
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "            doc.save()\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case previous if allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        fresh = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case other if allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        self.assertEqual(scan_source(stale), [(7, "missing-finally")])
        self.assertEqual(scan_source(fresh), [])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_guard_of_a_later_case_does_not_reach_an_earlier_case(self):
        # Python stops at the first case that matches, so a later guard never runs before it.
        body = (
            "        try:\n"
            "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "            doc.save()\n"
            "        finally:\n"
            "            doc.flags.ignore_permissions = previous\n"
        )
        earlier = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            f"    case _ if allow:\n{body}"
            "    case _ if (previous := True):\n"
            "        pass\n"
        )
        later = (
            "previous = doc.flags.ignore_permissions\n"
            "match command:\n"
            "    case _ if (previous := True) and allow:\n"
            "        pass\n"
            f"    case _:\n{body}"
        )
        self.assertEqual(scan_source(earlier), [])
        self.assertEqual(scan_source(later), [(7, "missing-finally")])

    @unittest.skipUnless(hasattr(ast, "Match"), "match needs Python 3.10")
    def test_later_case_inside_the_protected_block_does_not_spoil_the_restore(self):
        # The try block holds the whole match. Once the first case ran, no later case is tried.
        enable = "            doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
        valid = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    match command:\n"
            f"        case _ if allow:\n{enable}"
            "        case _ if (previous := True):\n"
            "            pass\n"
            "        case previous:\n"
            "            pass\n"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        stale = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    match command:\n"
            "        case _ if (previous := True) and allow:\n"
            "            pass\n"
            f"        case _:\n{enable}"
            "finally:\n"
            "    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(valid), [])
        self.assertEqual(scan_source(stale), [(7, "missing-finally")])

    def test_overwrite_in_a_branch_that_can_follow_the_enable_is_caught(self):
        source = (
            "previous = doc.flags.ignore_permissions\n"
            "try:\n"
            "    doc.flags.ignore_permissions = True  # ignore-permissions: internal write.\n"
            "    prepare()\n"
            "except TypeError:\n    previous = None\n"
            "finally:\n    doc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(source), [(3, "missing-finally")])

    def test_valid_flag_assignments_pass(self):
        before_try = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal system record write.\n"
            "doc.flags.ignore_permissions = True  # nosemgrep: frappe-ignore-permissions\n"
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        inside_try = (
            "previous = frappe.flags.ignore_permissions\n"
            "try:\n"
            "\t# ignore-permissions: migration step.\n"
            "\tfrappe.flags.ignore_permissions = True\n"
            "\tapply_step()\n"
            "finally:\n"
            "\tfrappe.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(before_try), [])
        self.assertEqual(scan_source(inside_try), [])

    def test_gate_skips_test_files_and_catches_new_production_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app" / "tests").mkdir(parents=True)
            (root / "app" / "module.py").write_text(
                "doc.save(ignore_permissions=True)\n",
                encoding="utf-8",
            )
            (root / "app" / "test_module.py").write_text(
                "doc.save(ignore_permissions=True)\n",
                encoding="utf-8",
            )
            (root / "app" / "tests" / "helper.py").write_text(
                "doc.flags.ignore_permissions = True\n",
                encoding="utf-8",
            )
            self.assertEqual(gate_problems(root), ["app/module.py:1 [missing-reason]"])

    def test_conditional_finally_restore_is_caught(self):
        cases = {
            "if": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tif should_restore:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "for": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tfor _item in items:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "except": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\ttry:\n"
                "\t\tcleanup()\n"
                "\texcept RuntimeError:\n"
                "\t\tdoc.flags.ignore_permissions = previous\n"
            ),
            "match": (
                "# ignore-permissions: internal write.\n"
                "doc.flags.ignore_permissions = True\n"
                "try:\n"
                "\tdoc.save()\n"
                "finally:\n"
                "\tmatch state:\n"
                '\t\tcase "done":\n'
                "\t\t\tdoc.flags.ignore_permissions = previous\n"
            ),
        }
        for name, source in cases.items():
            with self.subTest(block=name):
                self.assertEqual(scan_source(source), [(2, "missing-finally")])

    def test_subscript_flag_assignment_is_caught_and_restored(self):
        unrestored = 'doc.flags["ignore_permissions"] = True\ndoc.save()\n'
        self.assertEqual(
            scan_source(unrestored),
            [(1, "missing-finally"), (1, "missing-reason")],
        )
        missing_finally = (
            '# ignore-permissions: internal write.\ndoc.flags["ignore_permissions"] = True\ndoc.save()\n'
        )
        self.assertEqual(scan_source(missing_finally), [(2, "missing-finally")])
        valid_subscript = (
            'previous = doc.flags.get("ignore_permissions")\n'
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            '\tdoc.flags["ignore_permissions"] = previous\n'
        )
        self.assertEqual(scan_source(valid_subscript), [])
        valid_mixed_restore = (
            "previous = doc.flags.ignore_permissions\n"
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            "\tdoc.flags.ignore_permissions = previous\n"
        )
        self.assertEqual(scan_source(valid_mixed_restore), [])
        stays_true = (
            "# ignore-permissions: internal write.\n"
            'doc.flags["ignore_permissions"] = True\n'
            "try:\n"
            "\tdoc.save()\n"
            "finally:\n"
            '\tdoc.flags["ignore_permissions"] = True\n'
        )
        self.assertEqual(
            scan_source(stays_true),
            [(2, "missing-finally"), (6, "missing-finally"), (6, "missing-reason")],
        )

    def test_truthy_constant_ignore_permissions_is_caught(self):
        truthy_calls = 'doc.save(ignore_permissions=1)\ndoc.insert(ignore_permissions="yes")\n'
        self.assertEqual(
            scan_source(truthy_calls),
            [(1, "missing-reason"), (2, "missing-reason")],
        )
        truthy_flags = 'doc.flags.ignore_permissions = 1\ndoc.flags["ignore_permissions"] = 1\n'
        self.assertEqual(
            scan_source(truthy_flags),
            [
                (1, "missing-finally"),
                (1, "missing-reason"),
                (2, "missing-finally"),
                (2, "missing-reason"),
            ],
        )
        falsy = (
            "doc.save(ignore_permissions=0)\n"
            "doc.save(ignore_permissions=None)\n"
            "doc.flags.ignore_permissions = 0\n"
            'doc.flags["ignore_permissions"] = False\n'
        )
        self.assertEqual(scan_source(falsy), [])


class _FakeFlags(dict):
    def __getattr__(self, name: str):
        return self.get(name)

    def __setattr__(self, name: str, flag_state) -> None:
        self[name] = flag_state


class _FakeExceptionDoc:
    def __init__(self, *, initial_ignore_permissions, fail_on_save: bool = False):
        self.name = "EIDP-0001"
        self.kind = "grant"
        self.provider_alias = "acme-entra"
        self.issuer = "https://login.microsoftonline.com/tenant/v2.0"
        self.organization = "acme"
        self.supersedes = None
        self.reason = "The provider omits email_verified."
        self.provider_document = "https://docs.example/provider"
        self.expires_on = None
        self.requested_by = "owner@example.test"
        self.approved_by = None
        self.approved_on = None
        self.approval_principal = None
        self.allowed_domains = []
        self.flags = _FakeFlags()
        if initial_ignore_permissions is not None:
            self.flags.ignore_permissions = initial_ignore_permissions
        self.save_calls: list[bool] = []
        self._fail_on_save = fail_on_save

    def get(self, field: str, default=None):
        return getattr(self, field, default)

    def save(self, *, ignore_permissions: bool = False):
        self.save_calls.append(ignore_permissions)
        if ignore_permissions:
            self.flags.ignore_permissions = True
        if self._fail_on_save:
            raise RuntimeError("save failed")
        return self


FORM_CODE = "session-form-code"


def _load_enterprise_membership(doc: _FakeExceptionDoc):
    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, context=None: text
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.PermissionError = type("PermissionError", (Exception,), {})
    # approve() takes the principal from the request: a cookie session with a checked CSRF token.
    frappe_mod.session = types.SimpleNamespace(user="security@example.test", data={"csrf_token": FORM_CODE})
    frappe_mod.local = types.SimpleNamespace(request=object())
    frappe_mod.get_request_header = {"X-Frappe-CSRF-Token": FORM_CODE}.get
    frappe_mod.only_for = lambda role: None
    frappe_mod.get_doc = lambda doctype, name: doc
    frappe_mod.get_all = lambda *args, **kwargs: []
    frappe_mod.whitelist = lambda *args, **kwargs: lambda fn: fn

    def _throw(message, exc=None):
        raise (exc or frappe_mod.ValidationError)(message)

    frappe_mod.throw = _throw

    utils_mod = types.ModuleType("frappe.utils")
    utils_mod.get_datetime = lambda moment: moment
    utils_mod.get_system_timezone = lambda: "UTC"
    utils_mod.now_datetime = lambda: None
    frappe_mod.utils = utils_mod

    # The membership module reads one role name from the sign-in package at import time.
    login_pkg = types.ModuleType("atonota_login")
    login_platforms = types.ModuleType("atonota_login.platforms")
    login_platforms.ENTERPRISE_SSO_ROLE = "enterprise-sso"
    login_pkg.platforms = login_platforms

    pkg_root = types.ModuleType("platform_core")
    pkg_identity = types.ModuleType("platform_core.identity")
    rules_mod = types.ModuleType("platform_core.identity.enterprise_rules")
    rules_mod.APPROVAL_PRINCIPAL = "human_session"
    rules_mod.EnterpriseRuleError = type("EnterpriseRuleError", (Exception,), {})
    rules_mod.check_record = lambda record: record
    pkg_identity.enterprise_rules = rules_mod
    pkg_root.identity = pkg_identity

    stubs = {
        "frappe": frappe_mod,
        "frappe.utils": utils_mod,
        "atonota_login": login_pkg,
        "atonota_login.platforms": login_platforms,
        "platform_core": pkg_root,
        "platform_core.identity": pkg_identity,
        "platform_core.identity.enterprise_rules": rules_mod,
    }
    module_path = APPS / "platform_core/platform_core/identity/enterprise_membership.py"
    spec = importlib.util.spec_from_file_location("_test_enterprise_membership", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load enterprise_membership module.")
    with mock.patch.dict(sys.modules, stubs):
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, stubs


class EnterpriseMembershipApproveFlagTest(unittest.TestCase):
    def test_approve_restores_ignore_permissions_on_returned_doc(self):
        for previous in (False, None):
            with self.subTest(previous=previous):
                doc = _FakeExceptionDoc(initial_ignore_permissions=previous)
                module, stubs = _load_enterprise_membership(doc)
                with mock.patch.dict(sys.modules, stubs):
                    returned = module.approve(doc.name)
                self.assertIs(returned, doc)
                self.assertEqual(doc.save_calls, [True])
                self.assertEqual(doc.approval_principal, "human_session")
                self.assertEqual(returned.flags.ignore_permissions, previous)

    def test_approve_restores_ignore_permissions_when_save_raises(self):
        doc = _FakeExceptionDoc(initial_ignore_permissions=False, fail_on_save=True)
        module, stubs = _load_enterprise_membership(doc)
        with mock.patch.dict(sys.modules, stubs):
            with self.assertRaisesRegex(RuntimeError, "save failed"):
                module.approve(doc.name)
        self.assertEqual(doc.save_calls, [True])
        self.assertFalse(doc.flags.ignore_permissions)


if __name__ == "__main__":
    unittest.main()
