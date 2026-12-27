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

The second check compares every tr.csv row with contracts/termbase.json (CC-P297).
A row fails when its translation uses a forbidden form of an approved term.
A row also fails when a name that stays untranslated is missing from the translation.
A row listed under "pending" in the termbase is not reported. A stale pending entry fails.
"""

import ast
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
MESSAGE_FUNCTIONS = {"throw", "msgprint"}
MESSAGE_KEYWORDS = {"msg", "title"}
SKIPPED_PARTS = {"tests", "patches", "node_modules", "__pycache__"}
PENDING: dict[str, set[str]] = {}
TERMBASE = ROOT / "contracts" / "termbase.json"
QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"|‘[^’]*’")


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


def turkish_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def word_pattern(phrase: str, flags: int = 0) -> re.Pattern[str]:
    """Match the phrase as whole words. A code name such as change_email is not a match."""
    body = r"\s+".join(re.escape(part) for part in phrase.split())
    return re.compile(rf"(?<![\w-]){body}(?![\w-])", flags)


def catalog_files() -> list[Path]:
    return sorted(APPS.glob("*/*/translations/tr.csv"))


def catalog_rows(path: Path) -> list[tuple[int, str, str]]:
    """Return the first line, the source and the translation of each catalog row."""
    rows = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        start = 1
        for row in reader:
            if len(row) >= 2:
                rows.append((start, row[0], row[1]))
            start = reader.line_num + 1
    return rows


def compiled_terms(termbase: dict) -> list[tuple[dict, list[re.Pattern[str]], list]]:
    """Return each term with its source patterns and its forbidden forms."""
    compiled = []
    for term in termbase.get("terms", []):
        spellings = [term["source"], *term.get("variants", [])]
        sources = [word_pattern(text, re.IGNORECASE) for text in spellings]
        forbidden = [(form, word_pattern(turkish_lower(form))) for form in term["forbidden"]]
        compiled.append((term, sources, forbidden))
    return compiled


def termbase_findings(path: Path, termbase: dict) -> list[tuple[int, str, str, str]]:
    """Return line, source, rule and message for each row that breaks the termbase."""
    terms = compiled_terms(termbase)
    names = [(name, word_pattern(name)) for name in termbase.get("do_not_translate", [])]
    findings = []
    for line, source, target in catalog_rows(path):
        checked = turkish_lower(QUOTED.sub(" ", target))
        for term, sources, forbidden in terms:
            if not any(pattern.search(source) for pattern in sources):
                continue
            used = next((form for form, pattern in forbidden if pattern.search(checked)), None)
            if used is not None:
                message = f'"{source}" uses "{used}" for "{term["source"]}"; use "{term["target"]}"'
                findings.append((line, source, term["source"], message))
        for name, pattern in names:
            if pattern.search(source) and name not in target:
                findings.append((line, source, name, f'"{source}": "{name}" must stay untranslated'))
    return findings


def check_termbase(files: list[Path] | None = None, termbase_path: Path = TERMBASE, root: Path = ROOT) -> int:
    """Print each tr.csv row that breaks the termbase and each stale pending entry."""
    termbase = json.loads(termbase_path.read_text(encoding="utf-8"))
    pending = {(entry["file"], entry["source"], entry["rule"]) for entry in termbase.get("pending", [])}
    seen = set()
    failed = False
    for path in catalog_files() if files is None else files:
        name = relative_name(path) if root == ROOT else path.resolve().relative_to(root.resolve()).as_posix()
        for line, source, rule, message in termbase_findings(path, termbase):
            key = (name, source, rule)
            if key in pending:
                seen.add(key)
                continue
            failed = True
            print(f"{name}:{line}: {message}")
    for name, source, rule in sorted(pending - seen):
        failed = True
        print(f"{name}: termbase pending entry is stale, remove it: {source} ({rule})")
    return int(failed)


def main() -> int:
    failed = bool(check_termbase())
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
