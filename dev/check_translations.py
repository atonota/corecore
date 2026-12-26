# SPDX-License-Identifier: MIT
"""Report user messages in app code that skip the translation catalog (G-73).

A message passed to ``frappe.throw`` or ``frappe.msgprint`` must go through ``_()``.
A plain, formatted or joined string literal is reported with its line number.
Tests and patches are skipped, because they do not show text to users.

Two translated parts joined with ``+`` are reported too (CC-P259), for example
``_("Saved") + " " + _("record")``. Another language may need another word order.
Write one full message with variables and plural forms instead, and format it with
``platform_core.sdk.message_format.format_message``.
A message listed in PENDING is not reported. Each entry names a file outside this item's lane.
The owning lane fixes the message and removes the entry; a stale entry fails the test.
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
MESSAGE_FUNCTIONS = {"throw", "msgprint"}
MESSAGE_KEYWORDS = {"msg", "title"}
SKIPPED_PARTS = {"tests", "patches", "node_modules", "__pycache__"}
PENDING: dict[str, set[str]] = {}


def is_literal_text(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp):
        return is_literal_text(node.left) or is_literal_text(node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr == "format" and is_literal_text(node.func.value)
    return False


def message_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Return local names for the frappe module and for its message functions."""
    modules, functions = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == "frappe")
        elif isinstance(node, ast.ImportFrom) and node.module == "frappe":
            functions.update(
                alias.asname or alias.name for alias in node.names if alias.name in MESSAGE_FUNCTIONS
            )
    return modules, functions


def is_message_call(node: ast.Call, modules: set[str], functions: set[str]) -> bool:
    target = node.func
    if isinstance(target, ast.Name):
        return target.id in functions
    return (
        isinstance(target, ast.Attribute)
        and target.attr in MESSAGE_FUNCTIONS
        and isinstance(target.value, ast.Name)
        and target.value.id in modules
    )


def literal_messages(path: Path) -> list[tuple[int, str | None]]:
    """Return the line and, for a plain string, the text of each untranslated user message."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules, functions = message_names(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not is_message_call(node, modules, functions):
            continue
        keywords = [keyword.value for keyword in node.keywords if keyword.arg in MESSAGE_KEYWORDS]
        arguments = node.args[:1] + keywords
        literals = [argument for argument in arguments if is_literal_text(argument)]
        if literals:
            first = literals[0]
            text = first.value if len(literals) == 1 and isinstance(first, ast.Constant) else None
            found.append((node.lineno, text))
    return found


TRANSLATE_FUNCTIONS = {"_", "__"}


def is_translation_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    target = node.func
    if isinstance(target, ast.Name):
        return target.id in TRANSLATE_FUNCTIONS
    return isinstance(target, ast.Attribute) and target.attr == "_"


def added_parts(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return added_parts(node.left) + added_parts(node.right)
    return [node]


def joined_translations(path: Path) -> list[int]:
    """Return the lines where two translated parts are joined with + or +=."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    translated_names = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and is_translation_call(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    lines = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = added_parts(node)
            if sum(is_translation_call(part) for part in parts) >= 2:
                lines.add(node.lineno)
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id in translated_names
                and any(is_translation_call(part) for part in added_parts(node.value))
            ):
                lines.add(node.lineno)
    return sorted(lines)


def relative_name(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def violations(path: Path, pending: dict[str, set[str]] = PENDING) -> list[int]:
    allowed = pending.get(relative_name(path), set())
    return sorted({line for line, text in literal_messages(path) if text not in allowed})


def stale_pending(pending: dict[str, set[str]] = PENDING) -> list[tuple[str, str]]:
    """Return PENDING entries whose file no longer holds that literal message."""
    stale = []
    for name, messages in sorted(pending.items()):
        path = ROOT / name
        present = {text for _line, text in literal_messages(path)} if path.is_file() else set()
        stale.extend((name, message) for message in sorted(messages - present))
    return stale


def source_files() -> list[Path]:
    return sorted(
        path
        for path in APPS.rglob("*.py")
        if not SKIPPED_PARTS.intersection(path.relative_to(APPS).parts) and not path.name.startswith("test_")
    )


def main() -> int:
    failed = False
    for path in source_files():
        for line in violations(path):
            failed = True
            print(f"{path.relative_to(ROOT)}:{line}: user message must use _()")
        for line in joined_translations(path):
            failed = True
            print(
                f"{path.relative_to(ROOT)}:{line}: write one full message, not translated parts joined with +"
            )
    for name, message in stale_pending():
        failed = True
        print(f"{name}: PENDING entry is stale, remove it: {message}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
