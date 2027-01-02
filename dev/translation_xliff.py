# SPDX-License-Identifier: MIT
"""Move a Frappe ``tr.po`` catalog to XLIFF 2.1 and back (CC-P298).

Frappe 16 keeps translations as PO entries: source text, translation and an optional context.
The app catalogs moved from ``translations/tr.csv`` to ``locale/tr.po`` (CC-P425). A CSV catalog
is still read and written in its own format.
Translators and translation tools exchange XLIFF instead. This tool converts both ways.

- The context column travels as ``<note category="context">``.
- A side file next to the catalog holds the translator note and the character limit.
  ``locale/tr.po`` uses ``translations/tr.notes.json``. The side file is optional.
- The limit is written as ``slr:sizeRestriction`` with the ``xliff:codepoints`` profile.
  Import refuses a translation that is longer than the limit and names the row.
- Import refuses a file with a DOCTYPE or an entity declaration before parsing it.
  XLIFF 2.1 does not use a DTD, so an external entity is never resolved.

The tool uses only the Python standard library. It is a repository command, not a site command.
Decision note 0043 explains why it has no HTTP endpoint.

Usage::

    python3.14 dev/translation_xliff.py export apps/<app>/<app>/locale/tr.po tr.xlf
    python3.14 dev/translation_xliff.py import tr.xlf apps/<app>/<app>/locale/tr.po
    python3.14 dev/translation_xliff.py check apps/<app>/<app>/locale/tr.po
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from xml.parsers import expat

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

XLIFF_NS = "urn:oasis:names:tc:xliff:document:2.0"
SLR_NS = "urn:oasis:names:tc:xliff:sizerestriction:2.0"
XLIFF_VERSION = "2.1"
SOURCE_LANGUAGE = "en"
SIZE_PROFILE = "xliff:codepoints"
CONTEXT_CATEGORY = "context"
TRANSLATOR_CATEGORY = "translator"
SIDECAR_VERSION = 1
MAX_XLIFF_BYTES = 20 * 1024 * 1024
# A DTD is the only way to declare an entity. XLIFF 2.1 forbids neither by schema but never needs one.
DECLARATION = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
TEXT_ELEMENTS = {f"{XLIFF_NS} source", f"{XLIFF_NS} target", f"{XLIFF_NS} note"}


class TranslationExchangeError(ValueError):
    """The catalog, the side file or the XLIFF file cannot be converted."""


@dataclass(frozen=True)
class Row:
    source: str
    translation: str
    context: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.context)

    def label(self) -> str:
        if self.context:
            return f'"{self.source}" ({self.context})'
        return f'"{self.source}"'


@dataclass(frozen=True)
class UnitHint:
    note: str = ""
    max_length: int | None = None


def sidecar_path(catalog: Path) -> Path:
    if catalog.suffix == ".po" and catalog.parent.name == translation_catalog.CATALOG_FOLDER:
        # The side file stayed in translations/ when the catalog moved to locale/ (CC-P425).
        return catalog.parent.parent / translation_catalog.LEGACY_FOLDER / f"{catalog.stem}.notes.json"
    return catalog.with_name(f"{catalog.stem}.notes.json")


def read_catalog(path: Path) -> list[Row]:
    rows = []
    if path.suffix == ".po":
        try:
            entries = translation_catalog.numbered_rows(path.read_text(encoding="utf-8"), path)
        except ValueError as error:
            raise TranslationExchangeError(str(error)) from None
        rows = [Row(*fields) for _number, fields in entries]
    else:
        with path.open(encoding="utf-8", newline="") as handle:
            rows = _csv_rows(path, handle)
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if row.key in seen:
            raise TranslationExchangeError(f"{path}: the catalog repeats {row.key!r}.")
        seen.add(row.key)
    return rows


def _csv_rows(path: Path, handle) -> list[Row]:
    rows = []
    for number, fields in enumerate(csv.reader(handle), start=1):
        if not fields:
            continue
        if len(fields) not in (2, 3):
            raise TranslationExchangeError(f"{path}:{number}: a row needs 2 or 3 columns.")
        rows.append(Row(fields[0], fields[1], fields[2] if len(fields) == 3 else ""))
    return rows


def write_catalog(path: Path, rows: list[Row]) -> None:
    if path.suffix == ".po":
        translation_catalog.write_rows(path, [[row.source, row.translation, row.context] for row in rows], path.stem)
        return
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    for row in rows:
        writer.writerow([row.source, row.translation, row.context])
    path.write_text(buffer.getvalue(), encoding="utf-8", newline="")


def read_sidecar(path: Path, rows: list[Row] | None = None) -> dict[tuple[str, str], UnitHint]:
    """Read translator notes and limits. With rows, every entry must name one of them."""
    if not path.exists():
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise TranslationExchangeError(f"{path}: invalid JSON: {error}") from error
    if not isinstance(document, dict) or document.get("version") != SIDECAR_VERSION:
        raise TranslationExchangeError(f"{path}: version must be {SIDECAR_VERSION}.")
    entries = document.get("entries")
    if not isinstance(entries, list):
        raise TranslationExchangeError(f"{path}: entries must be a list.")
    known = None if rows is None else {row.key for row in rows}
    hints: dict[tuple[str, str], UnitHint] = {}
    for index, entry in enumerate(entries):
        where = f"{path}: entries[{index}]"
        if not isinstance(entry, dict) or not isinstance(entry.get("source"), str):
            raise TranslationExchangeError(f"{where}: source must be text.")
        unknown = set(entry) - {"source", "context", "note", "max_length"}
        if unknown:
            raise TranslationExchangeError(f"{where}: unknown field {sorted(unknown)[0]!r}.")
        context = entry.get("context", "")
        note = entry.get("note", "")
        max_length = entry.get("max_length")
        if not isinstance(context, str) or not isinstance(note, str):
            raise TranslationExchangeError(f"{where}: context and note must be text.")
        if max_length is not None and (
            isinstance(max_length, bool) or not isinstance(max_length, int) or max_length < 1
        ):
            raise TranslationExchangeError(f"{where}: max_length must be a positive whole number.")
        if not note and max_length is None:
            raise TranslationExchangeError(f"{where}: give a note, a max_length or both.")
        key = (entry["source"], context)
        if known is not None and key not in known:
            raise TranslationExchangeError(f"{where}: the catalog has no row {key!r}.")
        if key in hints:
            raise TranslationExchangeError(f"{where}: {key!r} is listed twice.")
        hints[key] = UnitHint(note, max_length)
    return hints


def limit_violations(rows: list[Row], hints: dict[tuple[str, str], UnitHint]) -> list[str]:
    problems = []
    for row in rows:
        limit = hints.get(row.key, UnitHint()).max_length
        if limit is not None and len(row.translation) > limit:
            problems.append(
                f"{row.label()}: the translation has {len(row.translation)} characters, the limit is {limit}."
            )
    return problems


def _escape(text: str, attribute: bool = False) -> str:
    if XML_FORBIDDEN.search(text):
        raise TranslationExchangeError(f"XML 1.0 cannot carry a control character in {text[:40]!r}.")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if attribute:
        text = text.replace('"', "&quot;").replace("\t", "&#9;").replace("\n", "&#10;").replace("\r", "&#13;")
    else:
        text = text.replace("\r", "&#13;")
    return text


def _element(name: str, text: str, attributes: dict[str, str] | None = None) -> str:
    rendered = "".join(
        f' {key}="{_escape(attribute, True)}"' for key, attribute in (attributes or {}).items()
    )
    return f"<{name}{rendered}>{_escape(text)}</{name}>"


def export_xliff(
    rows: list[Row],
    hints: dict[tuple[str, str], UnitHint],
    original: str,
    target_language: str = "tr",
) -> bytes:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<xliff xmlns="{XLIFF_NS}" xmlns:slr="{SLR_NS}" version="{XLIFF_VERSION}" '
        f'srcLang="{SOURCE_LANGUAGE}" trgLang="{_escape(target_language, True)}">',
        f'  <file id="f1" original="{_escape(original, True)}">',
        f'    <slr:profiles generalProfile="{SIZE_PROFILE}"/>',
    ]
    for number, row in enumerate(rows, start=1):
        hint = hints.get(row.key, UnitHint())
        limit = "" if hint.max_length is None else f' slr:sizeRestriction="{hint.max_length}"'
        lines.append(f'    <unit id="u{number}" name="{_escape(row.source, True)}"{limit}>')
        if row.context or hint.note:
            lines.append("      <notes>")
            if row.context:
                lines.append("        " + _element("note", row.context, {"category": CONTEXT_CATEGORY}))
            if hint.note:
                lines.append("        " + _element("note", hint.note, {"category": TRANSLATOR_CATEGORY}))
            lines.append("      </notes>")
        lines.append("      <segment>")
        lines.append("        " + _element("source", row.source))
        lines.append("        " + _element("target", row.translation))
        lines.append("      </segment>")
        lines.append("    </unit>")
    lines += ["  </file>", "</xliff>", ""]
    return "\n".join(lines).encode("utf-8")


@dataclass
class Unit:
    """One ``<unit>`` read from an XLIFF file."""

    attributes: dict[str, str]
    notes: list[tuple[str, str]] = field(default_factory=list)
    segments: list[dict[str, str]] = field(default_factory=list)


@dataclass
class XliffDocument:
    attributes: dict[str, str]
    units: list[Unit]


def _refuse(*_args) -> None:
    raise TranslationExchangeError("The XLIFF file declares a DOCTYPE or an entity.")


def parse_xliff(content: bytes) -> XliffDocument:
    """Read an XLIFF 2.1 file with expat. Refuse DTDs and entities before any XML parsing."""
    if len(content) > MAX_XLIFF_BYTES:
        raise TranslationExchangeError(f"The XLIFF file is larger than {MAX_XLIFF_BYTES} bytes.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise TranslationExchangeError("The XLIFF file must be UTF-8.") from error
    match = DECLARATION.search(text)
    if match:
        raise TranslationExchangeError(
            f"The XLIFF file declares a {match.group(1).upper()}. External and internal entities are refused."
        )

    root: dict[str, str] | None = None
    units: list[Unit] = []
    stack: list[str] = []
    buffer: list[str] = []
    note_category = ""

    def start(name: str, attributes: dict[str, str]) -> None:
        nonlocal root, note_category
        stack.append(name)
        if root is None:
            root = {"tag": name, **attributes}
        elif name == f"{XLIFF_NS} unit":
            units.append(Unit(dict(attributes)))
        elif name == f"{XLIFF_NS} segment" and units:
            units[-1].segments.append({})
        elif name == f"{XLIFF_NS} note":
            note_category = attributes.get("category", "")
        if name in TEXT_ELEMENTS:
            buffer.clear()

    def end(name: str) -> None:
        stack.pop()
        if name not in TEXT_ELEMENTS or not units:
            return
        element_text = "".join(buffer)
        if name == f"{XLIFF_NS} note" and stack[-2:] == [f"{XLIFF_NS} unit", f"{XLIFF_NS} notes"]:
            units[-1].notes.append((note_category, element_text))
        elif name != f"{XLIFF_NS} note" and stack[-1:] == [f"{XLIFF_NS} segment"] and units[-1].segments:
            units[-1].segments[-1][name.split(" ", 1)[1]] = element_text

    def characters(chunk: str) -> None:
        buffer.append(chunk)

    parser = expat.ParserCreate(namespace_separator=" ")
    # A second guard in the parser itself: any declaration that slipped past the text scan stops here.
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    try:
        parser.Parse(text.encode("utf-8"), True)
    except expat.ExpatError as error:
        raise TranslationExchangeError(f"The XLIFF file is not well-formed XML: {error}") from error
    if root is None:
        raise TranslationExchangeError("The XLIFF file is empty.")
    return XliffDocument(root, units)


def import_xliff(content: bytes, hints: dict[tuple[str, str], UnitHint] | None = None) -> list[Row]:
    """Return the catalog rows of an XLIFF 2.1 file. Refuse a translation over its limit."""
    document = parse_xliff(content)
    if (
        document.attributes["tag"] != f"{XLIFF_NS} xliff"
        or document.attributes.get("version") != XLIFF_VERSION
    ):
        raise TranslationExchangeError("The file is not XLIFF 2.1.")
    hints = hints or {}
    rows: list[Row] = []
    problems: list[str] = []
    for unit in document.units:
        unit_id = unit.attributes.get("id", "?")
        if len(unit.segments) != 1:
            raise TranslationExchangeError(f"Unit {unit_id}: a unit needs exactly one segment.")
        segment = unit.segments[0]
        if "source" not in segment or "target" not in segment:
            raise TranslationExchangeError(f"Unit {unit_id}: the segment needs a source and a target.")
        context = next((note for category, note in unit.notes if category == CONTEXT_CATEGORY), "")
        row = Row(segment["source"], segment["target"], context)
        limits = [hints.get(row.key, UnitHint()).max_length]
        restriction = unit.attributes.get(f"{SLR_NS} sizeRestriction")
        if restriction is not None:
            if not restriction.isdigit() or int(restriction) < 1:
                raise TranslationExchangeError(f"Unit {unit_id}: sizeRestriction must be a positive number.")
            limits.append(int(restriction))
        limit = min((known for known in limits if known is not None), default=None)
        if limit is not None and len(row.translation) > limit:
            problems.append(
                f"Unit {unit_id} {row.label()}: the translation has {len(row.translation)} characters, "
                f"the limit is {limit}."
            )
        rows.append(row)
    if problems:
        raise TranslationExchangeError("Import refused:\n" + "\n".join(problems))
    keys = [row.key for row in rows]
    if len(set(keys)) != len(keys):
        raise TranslationExchangeError("The XLIFF file repeats a source and context pair.")
    return rows


def _target_language(catalog: Path) -> str:
    return catalog.stem


def run_export(catalog: Path, output: Path) -> None:
    rows = read_catalog(catalog)
    hints = read_sidecar(sidecar_path(catalog), rows)
    output.write_bytes(export_xliff(rows, hints, catalog.as_posix(), _target_language(catalog)))


def run_import(source: Path, catalog: Path) -> None:
    content = source.read_bytes()
    side = sidecar_path(catalog)
    rows = import_xliff(content, read_sidecar(side))
    # The side file must still match the imported rows, so a renamed source does not lose its limit.
    read_sidecar(side, rows)
    write_catalog(catalog, rows)


def run_check(catalog: Path) -> None:
    rows = read_catalog(catalog)
    problems = limit_violations(rows, read_sidecar(sidecar_path(catalog), rows))
    if problems:
        raise TranslationExchangeError("\n".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert a Frappe tr.po catalog to XLIFF 2.1 and back.")
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="write the catalog as XLIFF 2.1")
    export.add_argument("catalog", type=Path)
    export.add_argument("xliff", type=Path)
    imported = commands.add_parser("import", help="write an XLIFF 2.1 file back to the catalog")
    imported.add_argument("xliff", type=Path)
    imported.add_argument("catalog", type=Path)
    check = commands.add_parser("check", help="check the side file and the character limits")
    check.add_argument("catalog", type=Path)
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "export":
            run_export(arguments.catalog, arguments.xliff)
        elif arguments.command == "import":
            run_import(arguments.xliff, arguments.catalog)
        else:
            run_check(arguments.catalog)
    except (TranslationExchangeError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
