# SPDX-License-Identifier: MIT
"""Report user messages in app code that skip the translation catalog (G-73, CC-P303).

A message passed to ``frappe.throw`` or ``frappe.msgprint`` must go through ``_()``.
The title of ``frappe.log_error`` must go through ``_()`` too, because the Error Log list shows it.
A plain, formatted or joined string literal is reported with its line number.
Tests and patches are skipped, because they do not show text to users.

Two translated parts joined with ``+`` are reported too (CC-P259), for example
``_("Saved") + " " + _("record")``. Another language may need another word order.
Write one full message with variables and plural forms instead, and format it with
``platform_core.sdk.message_format.format_message``.
A message listed in PENDING is not reported. Each entry names a file outside this item's lane.
The owning lane fixes the message and removes the entry; a stale entry fails the test.

The second check compares every tr.po row with contracts/termbase.json (CC-P297).
A row fails when its translation uses a forbidden form of an approved term.
A row also fails when a name that stays untranslated is missing from the translation.
A row listed under "pending" in the termbase is not reported. A stale pending entry fails.

Each ``locale/<language>.po`` row must still have its source text in the code.
Code text is any string in app Python or JSON, ``__()`` text in JavaScript and HTML, and the
summary, description and title of the OpenAPI contracts. A row without such text is an orphan
and fails the check. The check also prints the translation coverage of each open language.
Coverage counts ``_()`` texts and the DocType names, labels, descriptions and Select options.
Coverage is a report only. It does not fail the check.
"""

import ast
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

APPS = ROOT / "apps"
MESSAGE_FUNCTIONS = {"throw", "msgprint", "log_error"}
MESSAGE_KEYWORDS = {"msg", "title"}
SKIPPED_PARTS = {"tests", "patches", "node_modules", "__pycache__"}
PENDING: dict[str, set[str]] = {}
TERMBASE = ROOT / "contracts" / "termbase.json"
# These apps kept PO files before CC-P425 moved the CSV catalogs. The orphan and termbase checks
# never covered them, so this item keeps that scope.
UNCHECKED_PO_APPS = {"tr_localization"}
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


CATALOG_FUNCTIONS = {"_", "_lt"}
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
    return name in CATALOG_FUNCTIONS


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
    return [
        path
        for path in app_files(root, "*.po")
        if path.parent.name == translation_catalog.CATALOG_FOLDER and path.parts[-3] not in UNCHECKED_PO_APPS
    ]


def csv_rows(path: Path) -> Iterator[tuple[int, list[str]]]:
    yield from translation_catalog.numbered_rows(path.read_text(encoding="utf-8"), path)


def orphan_rows(path: Path, texts: set[str]) -> list[tuple[int, str]]:
    """Return the line and source text of each catalog row whose text left the code."""
    return [(line, row[0]) for line, row in csv_rows(path) if row[0] not in texts]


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
                for _line, row in csv_rows(path)
                if len(row) > 1 and row[1].strip()
            }
            done = len(translated & known)
        counts.append((language, done, len(translated)))
    return counts


def turkish_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def word_pattern(phrase: str, flags: int = 0) -> re.Pattern[str]:
    """Match the phrase as whole words. A code name such as change_email is not a match."""
    body = r"\s+".join(re.escape(part) for part in phrase.split())
    return re.compile(rf"(?<![\w-]){body}(?![\w-])", flags)


def turkish_catalogs(root: Path = ROOT) -> list[Path]:
    return [path for path in catalog_files(root) if path.stem == "tr"]


def catalog_rows(path: Path) -> list[tuple[int, str, str]]:
    """Return the first line, the source and the translation of each catalog row."""
    return [(line, row[0], row[1]) for line, row in csv_rows(path) if len(row) >= 2]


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
    """Print each tr.po row that breaks the termbase and each stale pending entry."""
    termbase = json.loads(termbase_path.read_text(encoding="utf-8"))
    pending = {(entry["file"], entry["source"], entry["rule"]) for entry in termbase.get("pending", [])}
    seen = set()
    failed = False
    for path in turkish_catalogs() if files is None else files:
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


def main(root: Path = ROOT) -> int:
    failed = root == ROOT and bool(check_termbase())
    for path in source_files(root):
        for line in violations(path):
            failed = True
            print(f"{relative_name(path, root)}:{line}: user message must use _()")
        for line in joined_translations(path):
            failed = True
            print(f"{relative_name(path, root)}:{line}: write one full message, not translated parts joined with +")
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
