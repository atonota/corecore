# SPDX-License-Identifier: MIT
"""Check translation files against the translation glossary (CC-P356).

The glossary is apps/platform_core/docs/translation-glossary.yaml.
A translation fails when its source holds a glossary term and the translation
does not use an approved form, or uses a rejected form.
A translation also fails when its source holds a brand, product or command name
and the translation does not keep that name exactly.

Translation files are apps/*/*/translations/<lang>.csv and apps/*/*/locale/<lang>.po.
GitHub CI runs this check through dev/tests/test_cc_p356.py in the dev-tests job.
"""

import ast
import csv
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GLOSSARY = ROOT / "apps/platform_core/docs/translation-glossary.yaml"
BRAND_FILE = ROOT / "brand.env"
WORD = r"\w"
CODE_EXPRESSION = re.compile(r"\$?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
TECHNICAL_RECORD = re.compile(r"\b(?:PLT|PTR|ERB|HRB|PTF|TRL)(?:\s+[A-Z][A-Za-z0-9-]*)+")
QUOTED_TEXT = re.compile(r'“[^”]*”|"[^"]*"')


@dataclass(frozen=True)
class Entry:
    path: Path
    line: int
    language: str
    source: str
    translation: str
    context: str = ""


@dataclass(frozen=True)
class Term:
    sources: tuple[str, ...]
    approved: dict[str, tuple[str, ...]]
    rejected: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class ContextConflict:
    contexts: tuple[str, ...]
    sources: tuple[str, ...]
    conflicting: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class Glossary:
    terms: tuple[Term, ...]
    protected: tuple[str, ...]
    context_conflicts: tuple[ContextConflict, ...] = ()


def turkish_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def _forms(by_language, where: str) -> dict[str, tuple[str, ...]]:
    if by_language is None:
        return {}
    if not isinstance(by_language, dict):
        raise ValueError(f"{where} must map a language code to a list of forms.")
    forms_by_language = {}
    for language, forms in by_language.items():
        valid = isinstance(forms, list) and all(isinstance(f, str) and f.strip() for f in forms)
        if not valid or not forms:
            raise ValueError(f"{where}.{language} must be a list of non-empty strings.")
        forms_by_language[str(language)] = tuple(forms)
    return forms_by_language


def brand_names(path: Path = BRAND_FILE) -> list[str]:
    """Return the product name from brand.env. The brand check forbids writing it elsewhere."""
    if not path.is_file():
        return []
    names = []
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, setting = line.partition("=")
        if separator and key.strip() == "PRODUCT_NAME" and setting.strip():
            names.append(setting.strip())
    return names


def load_glossary(path: Path = GLOSSARY, brand_file: Path = BRAND_FILE) -> Glossary:
    glossary = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(glossary, dict):
        raise ValueError(f"{path}: the glossary must be a mapping.")
    terms = []
    for number, term in enumerate(glossary.get("terms") or [], 1):
        where = f"{path.name} terms[{number}]"
        sources = term.get("source") if isinstance(term, dict) else None
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s for s in sources):
            raise ValueError(f"{where}.source must be a list of English words.")
        approved = _forms(term.get("approved"), f"{where}.approved")
        if not approved:
            raise ValueError(f"{where}.approved needs at least one language.")
        terms.append(Term(tuple(sources), approved, _forms(term.get("rejected"), f"{where}.rejected")))
    protected = []
    for number, untranslated in enumerate(glossary.get("do_not_translate") or [], 1):
        name = untranslated.get("name") if isinstance(untranslated, dict) else None
        if not isinstance(name, str) or not name.strip() or not untranslated.get("kind"):
            raise ValueError(f"{path.name} do_not_translate[{number}] needs a name and a kind.")
        protected.append(name)
    protected.extend(name for name in brand_names(brand_file) if name not in protected)
    conflicts = []
    for number, rule in enumerate(glossary.get("context_conflicts") or [], 1):
        where = f"{path.name} context_conflicts[{number}]"
        contexts = rule.get("contexts") if isinstance(rule, dict) else None
        sources = rule.get("source") if isinstance(rule, dict) else None
        if not isinstance(contexts, list) or not contexts or not isinstance(sources, list) or not sources:
            raise ValueError(f"{where} needs non-empty contexts and source lists.")
        conflicts.append(
            ContextConflict(tuple(str(c) for c in contexts), tuple(str(s) for s in sources), _forms(rule.get("conflicting"), f"{where}.conflicting"))
        )
    return Glossary(tuple(terms), tuple(protected), tuple(conflicts))


def read_csv(path: Path) -> list[Entry]:
    language = path.stem
    entries = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        for row in reader:
            if len(row) >= 2 and row[0] and row[1]:
                context = row[2].strip() if len(row) >= 3 else ""
                entries.append(Entry(path, reader.line_num, language, row[0], row[1], context))
    return entries


def _po_string(text: str) -> str:
    return ast.literal_eval(text) if text.startswith('"') else ""


def read_po(path: Path) -> list[Entry]:
    """Read msgid and msgstr pairs. A plural entry uses its first form."""
    language = path.stem
    entries = []
    values: dict[str, str] = {}
    field, start = None, 0

    def flush():
        source, translation = values.get("msgid", ""), values.get("msgstr", "")
        if source and translation:
            entries.append(Entry(path, start, language, source, translation, values.get("msgctxt", "")))

    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        keyword = re.match(r"^(msgctxt|msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+(.*)$", line)
        if keyword:
            name, index, text = keyword.groups()
            new_entry = "msgstr" in values or (name == "msgctxt" and "msgctxt" in values)
            if name in {"msgctxt", "msgid"} and new_entry:
                flush()
                values = {}
            if name in {"msgctxt", "msgid"} and not values:
                start = number
            field = "msgstr" if name.startswith("msgstr") and index in {None, "0"} else name
            if name.startswith("msgstr") and index not in {None, "0"}:
                field = None
            if field:
                values[field] = _po_string(text)
        elif line.startswith('"') and field:
            values[field] += _po_string(line)
    flush()
    return entries


def translation_files(root: Path = ROOT) -> list[Path]:
    apps = root / "apps"
    files = list(apps.glob("*/*/translations/*.csv")) + list(apps.glob("*/*/locale/*.po"))
    return sorted(path for path in files if "node_modules" not in path.parts)


def read_entries(path: Path) -> list[Entry]:
    return read_po(path) if path.suffix == ".po" else read_csv(path)


def _source_pattern(word: str) -> re.Pattern:
    return re.compile(rf"(?<!{WORD}){re.escape(word)}(?:e?s)?(?!{WORD})", re.IGNORECASE)


def _starts_word(form: str, text: str) -> bool:
    return re.search(rf"(?<!{WORD}){re.escape(turkish_lower(form))}", turkish_lower(text)) is not None


def _exact(name: str) -> re.Pattern:
    return re.compile(rf"(?<!{WORD}){re.escape(name)}(?!{WORD})")


def _prose_source(source: str, translation: str) -> str:
    cleaned = CODE_EXPRESSION.sub(" ", source)
    for match in TECHNICAL_RECORD.findall(cleaned):
        if match.strip() in translation:
            cleaned = cleaned.replace(match.strip(), " ")
    return cleaned


def entry_problems(entry: Entry, glossary: Glossary) -> list[str]:
    problems = []
    prose_source = _prose_source(entry.source, entry.translation)
    unquoted_translation = QUOTED_TEXT.sub(" ", entry.translation)
    for term in glossary.terms:
        if not any(_source_pattern(word).search(prose_source) for word in term.sources):
            continue
        approved = term.approved.get(entry.language)
        if approved and not any(_starts_word(form, entry.translation) for form in approved):
            problems.append(
                f"term {term.sources[0]!r} needs an approved {entry.language} form: {', '.join(approved)}"
            )
        for form in term.rejected.get(entry.language, ()):
            if _starts_word(form, unquoted_translation):
                problems.append(f"term {term.sources[0]!r} uses the rejected form {form!r}")
    for rule in glossary.context_conflicts:
        if entry.context in rule.contexts and any(_source_pattern(word).search(prose_source) for word in rule.sources):
            for form in rule.conflicting.get(entry.language, ()):
                if _starts_word(form, unquoted_translation):
                    problems.append(
                        f"context {entry.context!r} term {rule.sources[0]!r} uses conflicting form {form!r}"
                    )
    for name in glossary.protected:
        pattern = _exact(name)
        if pattern.search(entry.source) and not pattern.search(entry.translation):
            problems.append(f"{name!r} must not be translated")
    return problems


def violations(files: list[Path], glossary: Glossary, root: Path = ROOT) -> list[str]:
    found = []
    for path in files:
        try:
            name = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            name = path.as_posix()
        for entry in read_entries(path):
            for problem in entry_problems(entry, glossary):
                found.append(f"{name}:{entry.line}: {problem}: {entry.source!r} -> {entry.translation!r}")
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    files = [Path(argument) for argument in arguments] or translation_files()
    found = violations(files, load_glossary())
    for line in found:
        print(line)
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
