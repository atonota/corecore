# SPDX-License-Identifier: MIT
"""Report user messages in app code that skip the translation catalog (G-73, CC-P303).

A message passed to ``frappe.throw`` or ``frappe.msgprint`` must go through ``_()``.
The title of ``frappe.log_error`` must go through ``_()`` too, because the Error Log list shows it.
A plain, formatted or joined string literal is reported with its line number.
Tests and patches are skipped, because they do not show text to users.
A message listed in PENDING is not reported. Each entry names a file outside this item's lane.
The owning lane fixes the message and removes the entry; a stale entry fails the test.

Each ``translations/<language>.csv`` row must still have its source text in the code.
Code text is any string in app Python or JSON, ``__()`` text in JavaScript and HTML, and the
summary, description and title of the OpenAPI contracts. A row without such text is an orphan
and fails the check. The check also prints the translation coverage of each open language.
Coverage counts ``_()`` texts and the DocType names, labels, descriptions and Select options.
Coverage is a report only. It does not fail the check.
"""

import ast
import csv
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
MESSAGE_FUNCTIONS = {"throw", "msgprint", "log_error"}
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


def relative_name(path: Path, root: Path = ROOT) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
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


def app_files(root: Path, pattern: str, folder: str = "apps") -> list[Path]:
    """Return shipped files. Tests, patches and build folders are not shipped text."""
    base = root / folder
    return sorted(
        path
        for path in base.rglob(pattern)
        if not SKIPPED_PARTS.intersection(path.relative_to(base).parts) and not path.name.startswith("test_")
    )


def source_files(root: Path = ROOT) -> list[Path]:
    return app_files(root, "*.py")


TRANSLATE_FUNCTIONS = {"_", "_lt"}
SCRIPT_SUFFIXES = {".js", ".mjs", ".ts", ".vue", ".html"}
SCRIPT_TEXT = re.compile(r"""\b__?\(\s*(['"`])((?:\\.|(?!\1).)*)\1""", re.S)
CONTRACT_KEYS = {"summary", "description", "title"}
# The sign-in service under identity/ shows texts that the platform_core catalog translates.
TEXT_FOLDERS = ("apps", "identity")


def module_strings(tree: ast.Module) -> dict[str, str]:
    """Return names bound to one string, so "text" + NAME can be joined."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                names.update(
                    (target.id, node.value.value) for target in node.targets if isinstance(target, ast.Name)
                )
    return names


def joined_text(node: ast.AST, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = joined_text(node.left, names), joined_text(node.right, names)
        if left is not None and right is not None:
            return left + right
    return None


def is_translate_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not node.args:
        return False
    target = node.func
    name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", None)
    return name in TRANSLATE_FUNCTIONS


def python_texts(path: Path) -> tuple[set[str], set[str]]:
    """Return the ``_()`` texts and every string text of one Python file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names = module_strings(tree)
    translated, texts = set(), set()
    for node in ast.walk(tree):
        if is_translate_call(node) and (text := joined_text(node.args[0], names)) is not None:
            translated.add(text)
        if isinstance(node, (ast.Constant, ast.BinOp)) and (text := joined_text(node, names)) is not None:
            texts.add(text)
    return translated, texts


def json_strings(node) -> Iterator[str]:
    if isinstance(node, str):
        yield node
        yield from node.splitlines()
    elif isinstance(node, dict):
        for child in node.values():
            yield from json_strings(child)
    elif isinstance(node, list):
        for child in node:
            yield from json_strings(child)


def doctype_texts(definition: dict) -> Iterator[str]:
    """Yield the DocType texts that Frappe shows through the translation catalog."""
    yield definition.get("name")
    yield definition.get("description")
    for field in definition.get("fields") or []:
        yield field.get("label")
        yield field.get("description")
        if field.get("fieldtype") == "Select":
            yield from (field.get("options") or "").splitlines()


def contract_texts(node) -> Iterator[str]:
    if isinstance(node, dict):
        for key, child in node.items():
            if key in CONTRACT_KEYS and isinstance(child, str):
                yield child
            else:
                yield from contract_texts(child)
    elif isinstance(node, list):
        for child in node:
            yield from contract_texts(child)


def collect_texts(root: Path) -> tuple[set[str], set[str]]:
    """Return the texts that need a translation and all texts present in the code."""
    translated, texts = set(), set()
    for folder in TEXT_FOLDERS:
        if not (root / folder).is_dir():
            continue
        in_apps = folder == "apps"
        for path in app_files(root, "*.py", folder):
            found, present = python_texts(path)
            texts |= present
            if in_apps:
                translated |= found
        for path in app_files(root, "*.json", folder):
            try:
                definition = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            texts.update(json_strings(definition))
            if in_apps and isinstance(definition, dict) and definition.get("doctype") == "DocType":
                translated.update(text for text in doctype_texts(definition) if isinstance(text, str))
        for path in app_files(root, "*", folder):
            if path.suffix in SCRIPT_SUFFIXES:
                found = {match[1] for match in SCRIPT_TEXT.findall(path.read_text(encoding="utf-8"))}
                texts |= found
                if in_apps:
                    translated |= found
    contracts = root / "contracts"
    if contracts.is_dir():
        import yaml

        try:
            from yaml import CSafeLoader as SafeLoader
        except ImportError:
            from yaml import SafeLoader
        for path in sorted(contracts.glob("*.openapi.*")):
            source = path.read_text(encoding="utf-8")
            document = json.loads(source) if path.suffix == ".json" else yaml.load(source, Loader=SafeLoader)
            texts.update(contract_texts(document))
    translated = {text for text in translated if text.strip()}
    return translated, texts | translated


def code_texts(root: Path = ROOT) -> set[str]:
    return collect_texts(root)[1]


def catalog_files(root: Path = ROOT) -> list[Path]:
    return [path for path in app_files(root, "*.csv") if path.parent.name == "translations"]


def catalog_rows(path: Path) -> Iterator[tuple[int, list[str]]]:
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.reader(source)
        start = 1
        for row in reader:
            if row:
                yield start, row
            start = reader.line_num + 1


def orphan_rows(path: Path, texts: set[str]) -> list[tuple[int, str]]:
    """Return the line and source text of each catalog row whose text left the code."""
    return [(line, row[0]) for line, row in catalog_rows(path) if row[0] not in texts]


def open_languages(root: Path) -> list[str]:
    source = root / "contracts" / "locales.json"
    return json.loads(source.read_text(encoding="utf-8"))["open_languages"]


def coverage(root: Path, translated: set[str]) -> list[tuple[str, int, int]]:
    """Return translated and total source text counts for each open language."""
    counts = []
    for language in open_languages(root):
        if language == "en":
            done = len(translated)
        else:
            known = {
                row[0]
                for path in catalog_files(root)
                if path.stem == language
                for _line, row in catalog_rows(path)
                if len(row) > 1 and row[1].strip()
            }
            done = len(translated & known)
        counts.append((language, done, len(translated)))
    return counts


def main(root: Path = ROOT) -> int:
    failed = False
    for path in source_files(root):
        for line in violations(path):
            failed = True
            print(f"{relative_name(path, root)}:{line}: user message must use _()")
    if root == ROOT:
        for name, message in stale_pending():
            failed = True
            print(f"{name}: PENDING entry is stale, remove it: {message}")
    translated, texts = collect_texts(root)
    for path in catalog_files(root):
        for line, text in orphan_rows(path, texts):
            failed = True
            shown = text.replace("\n", "\\n")
            print(f"{relative_name(path, root)}:{line}: orphan translation row: {shown}")
    for language, done, total in coverage(root, translated):
        percent = 100 * done / total if total else 100.0
        print(f"Translation coverage {language}: {percent:.1f}% ({done} of {total} source texts)")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
