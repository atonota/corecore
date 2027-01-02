# SPDX-License-Identifier: MIT
"""G-4 detector for `ignore_permissions` bypasses, shared by the gate tests.

`scan_source` finds bypasses without a reason or a try/finally restore.
`gate_problems` runs it on every production file under `apps/`.
"""

from __future__ import annotations

import ast
import functools
import io
import re
import tokenize
from pathlib import Path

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
