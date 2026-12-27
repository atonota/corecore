# SPDX-License-Identifier: MIT
"""Move a Frappe ``tr.csv`` catalog to XLIFF 2.1 and back (CC-P298).

Frappe 16 keeps translations as CSV rows: source text, translation and an optional context.
Translators and translation tools exchange XLIFF instead. This tool converts both ways.

- The context column travels as ``<note category="context">``.
- A side file next to the catalog holds the translator note and the character limit.
  ``translations/tr.csv`` uses ``translations/tr.notes.json``. The side file is optional.
- The limit is written as ``slr:sizeRestriction`` with the ``xliff:codepoints`` profile.
  Import refuses a translation that is longer than the limit and names the row.
- Import refuses a file with a DOCTYPE or an entity declaration before parsing it.
  XLIFF 2.1 does not use a DTD, so an external entity is never resolved.

The tool uses only the Python standard library. It is a repository command, not a site command.
Decision note 0042 explains why it has no HTTP endpoint.

Usage::

    python3.14 dev/translation_xliff.py export apps/<app>/<app>/translations/tr.csv tr.xlf
    python3.14 dev/translation_xliff.py import tr.xlf apps/<app>/<app>/translations/tr.csv
    python3.14 dev/translation_xliff.py check apps/<app>/<app>/translations/tr.csv
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.parsers import expat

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

ET.register_namespace("", XLIFF_NS)
ET.register_namespace("slr", SLR_NS)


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


def _q(namespace: str, name: str) -> str:
    return f"{{{namespace}}}{name}"


def sidecar_path(catalog: Path) -> Path:
    return catalog.with_name(f"{catalog.stem}.notes.json")


def read_catalog(path: Path) -> list[Row]:
    rows = []
    with path.open(encoding="utf-8", newline="") as handle:
        for number, fields in enumerate(csv.reader(handle), start=1):
            if not fields:
                continue
            if len(fields) not in (2, 3):
                raise TranslationExchangeError(f"{path}:{number}: a row needs 2 or 3 columns.")
            rows.append(Row(fields[0], fields[1], fields[2] if len(fields) == 3 else ""))
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if row.key in seen:
            raise TranslationExchangeError(f"{path}: the catalog repeats {row.key!r}.")
        seen.add(row.key)
    return rows


def write_catalog(path: Path, rows: list[Row]) -> None:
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


def export_xliff(
    rows: list[Row],
    hints: dict[tuple[str, str], UnitHint],
    original: str,
    target_language: str = "tr",
) -> bytes:
    root = ET.Element(
        _q(XLIFF_NS, "xliff"),
        {"version": XLIFF_VERSION, "srcLang": SOURCE_LANGUAGE, "trgLang": target_language},
    )
    file_element = ET.SubElement(root, _q(XLIFF_NS, "file"), {"id": "f1", "original": original})
    ET.SubElement(file_element, _q(SLR_NS, "profiles"), {"generalProfile": SIZE_PROFILE})
    for number, row in enumerate(rows, start=1):
        hint = hints.get(row.key, UnitHint())
        attributes = {"id": f"u{number}", "name": row.source}
        if hint.max_length is not None:
            attributes[_q(SLR_NS, "sizeRestriction")] = str(hint.max_length)
        unit = ET.SubElement(file_element, _q(XLIFF_NS, "unit"), attributes)
        if row.context or hint.note:
            notes = ET.SubElement(unit, _q(XLIFF_NS, "notes"))
            if row.context:
                ET.SubElement(notes, _q(XLIFF_NS, "note"), {"category": CONTEXT_CATEGORY}).text = row.context
            if hint.note:
                ET.SubElement(notes, _q(XLIFF_NS, "note"), {"category": TRANSLATOR_CATEGORY}).text = hint.note
        segment = ET.SubElement(unit, _q(XLIFF_NS, "segment"))
        ET.SubElement(segment, _q(XLIFF_NS, "source")).text = row.source
        ET.SubElement(segment, _q(XLIFF_NS, "target")).text = row.translation
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def _refuse_declarations(data: bytes) -> str:
    """Return the text of a safe file. Refuse DTDs and entities before any XML parsing."""
    if len(data) > MAX_XLIFF_BYTES:
        raise TranslationExchangeError(f"The XLIFF file is larger than {MAX_XLIFF_BYTES} bytes.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise TranslationExchangeError("The XLIFF file must be UTF-8.") from error
    match = DECLARATION.search(text)
    if match:
        raise TranslationExchangeError(
            f"The XLIFF file declares a {match.group(1).upper()}. External and internal entities are refused."
        )

    # A second guard in the parser itself: any declaration that slipped past the text scan stops here.
    def refuse(*_args):
        raise TranslationExchangeError("The XLIFF file declares a DTD or an entity.")

    guard = expat.ParserCreate()
    guard.StartDoctypeDeclHandler = refuse
    guard.EntityDeclHandler = refuse
    guard.ExternalEntityRefHandler = refuse
    guard.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        guard.Parse(text.encode("utf-8"), True)
    except expat.ExpatError as error:
        raise TranslationExchangeError(f"The XLIFF file is not well-formed XML: {error}") from error
    return text


def _text(element: ET.Element | None) -> str:
    return "".join(element.itertext()) if element is not None else ""


def import_xliff(data: bytes, hints: dict[tuple[str, str], UnitHint] | None = None) -> list[Row]:
    """Return the catalog rows of an XLIFF 2.1 file. Refuse a translation over its limit."""
    root = ET.fromstring(_refuse_declarations(data))
    if root.tag != _q(XLIFF_NS, "xliff") or root.get("version") != XLIFF_VERSION:
        raise TranslationExchangeError("The file is not XLIFF 2.1.")
    hints = hints or {}
    rows: list[Row] = []
    problems: list[str] = []
    for unit in root.iter(_q(XLIFF_NS, "unit")):
        unit_id = unit.get("id", "?")
        segments = unit.findall(_q(XLIFF_NS, "segment"))
        if len(segments) != 1:
            raise TranslationExchangeError(f"Unit {unit_id}: a unit needs exactly one segment.")
        source_element = segments[0].find(_q(XLIFF_NS, "source"))
        target_element = segments[0].find(_q(XLIFF_NS, "target"))
        if source_element is None or target_element is None:
            raise TranslationExchangeError(f"Unit {unit_id}: the segment needs a source and a target.")
        context = ""
        for note in unit.iterfind(f"{_q(XLIFF_NS, 'notes')}/{_q(XLIFF_NS, 'note')}"):
            if note.get("category") == CONTEXT_CATEGORY:
                context = _text(note)
        row = Row(_text(source_element), _text(target_element), context)
        limits = [hints.get(row.key, UnitHint()).max_length]
        restriction = unit.get(_q(SLR_NS, "sizeRestriction"))
        if restriction is not None:
            if not restriction.isdigit() or int(restriction) < 1:
                raise TranslationExchangeError(f"Unit {unit_id}: sizeRestriction must be a positive number.")
            limits.append(int(restriction))
        limit = min((value for value in limits if value is not None), default=None)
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
    data = source.read_bytes()
    side = sidecar_path(catalog)
    rows = import_xliff(data, read_sidecar(side))
    # The side file must still match the imported rows, so a renamed source does not lose its limit.
    read_sidecar(side, rows)
    write_catalog(catalog, rows)


def run_check(catalog: Path) -> None:
    rows = read_catalog(catalog)
    problems = limit_violations(rows, read_sidecar(sidecar_path(catalog), rows))
    if problems:
        raise TranslationExchangeError("\n".join(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert a Frappe tr.csv catalog to XLIFF 2.1 and back.")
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
    except (TranslationExchangeError, OSError, ET.ParseError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
