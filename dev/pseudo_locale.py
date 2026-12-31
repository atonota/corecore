# SPDX-License-Identifier: MIT
"""Build the `en-XA` pseudo-locale catalog for server messages (CC-P309).

The source texts come from the msgid of the app PO catalogs (`locale/<language>.po`, CC-P425).
Each text is turned into a pseudo text:

* letters get accents, so a text that skips the catalog stays plain;
* the text grows by 40 percent, so a narrow layout shows up early;
* a start mark and an end mark wrap the text, so a cut text shows up too.

Placeholders such as `{0}`, `{name}`, `%s` and `%(name)s` stay as they are.
HTML tags and entities stay as they are too.

The catalog never goes into the product translation files. `build` refuses an
output path under `apps/`. `load` writes the rows only to one trial site as
Translation records. The site must allow tests (`allow_tests` in its config).

`scan` reads a JSON response body. A message without the marks did not pass
through the catalog, so `scan` reports it as an embedded (hard-coded) text.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
sys.path.insert(0, str(APPS / "platform_core"))
from platform_core import translation_catalog  # noqa: E402

LANGUAGE = "en-XA"
START_MARK = "⟦"
END_MARK = "⟧"
PADDING = "~"
EXPANSION = 0.4
SKIPPED_PARTS = {"node_modules", "__pycache__"}

# Placeholders, HTML tags and entities. These parts are copied without change.
PROTECTED = re.compile(
    r"\{\{.*?\}\}"  # Jinja expressions
    r"|\{[^{}]*\}"  # str.format fields such as {0} and {name}
    r"|%\([^)]+\)[-#0 +]*\d*(?:\.\d+)?[sdifr]"  # %(name)s
    r"|%[-#0 +]*\d*(?:\.\d+)?[sdifr%]"  # %s and %d
    r"|<[^<>]+>"  # HTML tags
    r"|&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z]+);"  # HTML entities
)
ACCENTS = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "åƀçđéƒĝĥîĵķļɱñöþǫŕšţûṽŵẋýžÅƁÇĐÉƑĜĤÎĴĶĻṀÑÖÞǪŔŠŢÛṼŴẊÝŽ",
)


@dataclass(frozen=True, slots=True)
class CatalogRow:
    """One row of the pseudo catalog: source text, pseudo text and context."""

    source: str
    pseudo: str
    context: str = ""


def pseudo_text(text: str) -> str:
    """Return the pseudo text for one source message."""
    parts = []
    position = 0
    for match in PROTECTED.finditer(text):
        parts.append(text[position : match.start()].translate(ACCENTS))
        parts.append(match.group(0))
        position = match.end()
    parts.append(text[position:].translate(ACCENTS))
    padding = PADDING * math.ceil(len(text) * EXPANSION)
    return f"{START_MARK}{''.join(parts)}{padding}{END_MARK}"


def is_marked(text: str) -> bool:
    """Return True when the text came from the pseudo catalog."""
    return text.startswith(START_MARK) and text.endswith(END_MARK)


def protected_parts(text: str) -> list[str]:
    """Return the placeholders, tags and entities in a text, in order."""
    return PROTECTED.findall(text)


def source_catalogs(apps: Path = APPS) -> list[Path]:
    """Return the product translation catalogs that hold the source texts."""
    return sorted(
        path
        for path in apps.rglob(f"{translation_catalog.CATALOG_FOLDER}/*.po")
        if not SKIPPED_PARTS.intersection(path.relative_to(apps).parts)
    )


def source_messages(catalogs: Iterable[Path]) -> list[tuple[str, str]]:
    """Return each distinct (source text, context) pair of the catalogs."""
    seen: dict[tuple[str, str], None] = {}
    for path in catalogs:
        for source, _translation, context in translation_catalog.read_rows(path):
            if source.strip():
                seen.setdefault((source, context), None)
    return list(seen)


def build_catalog(messages: Iterable[tuple[str, str]]) -> list[CatalogRow]:
    return [CatalogRow(source, pseudo_text(source), context) for source, context in messages]


def is_product_path(path: Path, apps: Path = APPS) -> bool:
    try:
        path.resolve().relative_to(apps.resolve())
    except ValueError:
        return False
    return True


def write_catalog(rows: Iterable[CatalogRow], output: Path, apps: Path = APPS) -> None:
    """Write the catalog as CSV. A path under the product apps is refused."""
    if is_product_path(output, apps):
        raise ValueError(f"The pseudo catalog must stay out of the product files: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        for row in rows:
            writer.writerow([row.source, row.pseudo, row.context])


def read_catalog(path: Path) -> list[CatalogRow]:
    with path.open(encoding="utf-8", newline="") as handle:
        return [
            CatalogRow(row[0], row[1], row[2] if len(row) > 2 else "")
            for row in csv.reader(handle)
            if len(row) >= 2
        ]


class SiteRefusedError(RuntimeError):
    """Raised when a site is not marked as a trial site."""


class SiteCatalogLoader:
    """Load the pseudo catalog into one trial site as Translation records."""

    def __init__(self, frappe_module: object, sites_path: Path) -> None:
        self._frappe = frappe_module
        self._sites_path = sites_path

    def trial_site_config(self, site: str) -> dict:
        config_path = self._sites_path / site / "site_config.json"
        if not config_path.is_file():
            raise SiteRefusedError(f"Site not found: {site}")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if not config.get("allow_tests"):
            raise SiteRefusedError(
                f"Site {site} is not a trial site. Set allow_tests in its site_config.json."
            )
        return config

    def load(self, site: str, rows: Iterable[CatalogRow]) -> int:
        self.trial_site_config(site)
        frappe = self._frappe
        frappe.init(site=site, sites_path=str(self._sites_path))
        try:
            frappe.connect()
            # The loader writes as the site administrator, so the normal permission checks pass.
            frappe.set_user("Administrator")
            if not frappe.db.exists("Language", LANGUAGE):
                frappe.get_doc(
                    {"doctype": "Language", "language_code": LANGUAGE, "language_name": "Pseudo English"}
                ).insert()
            count = 0
            for row in rows:
                filters = {"language": LANGUAGE, "source_text": row.source, "context": row.context or None}
                name = frappe.db.get_value("Translation", filters, "name")
                if name:
                    frappe.db.set_value("Translation", name, "translated_text", row.pseudo)
                else:
                    frappe.get_doc(
                        {"doctype": "Translation", **filters, "translated_text": row.pseudo}
                    ).insert()
                count += 1
            frappe.db.commit()
            frappe.clear_cache()
            return count
        finally:
            frappe.destroy()


MESSAGE_KEYS = {"message", "error", "title"}


def response_messages(body: object) -> Iterator[str]:
    """Yield the user-facing texts of a JSON error body."""
    if isinstance(body, dict):
        for key, field in body.items():
            if key in MESSAGE_KEYS and isinstance(field, str):
                yield field
            elif key == "_server_messages" and isinstance(field, str):
                try:
                    entries = json.loads(field)
                except ValueError:
                    continue
                for entry in entries if isinstance(entries, list) else []:
                    try:
                        yield from response_messages(json.loads(entry))
                    except (TypeError, ValueError):
                        continue
            else:
                yield from response_messages(field)
    elif isinstance(body, list):
        for entry in body:
            yield from response_messages(entry)


def embedded_messages(body: object) -> list[str]:
    """Return the texts of a response that did not pass through the catalog."""
    return [text for text in response_messages(body) if text.strip() and not is_marked(text)]


def product_pseudo_rows(apps: Path = APPS) -> list[str]:
    """Return product translation lines that hold an en-XA file or pseudo text."""
    found = []
    for path in sorted(apps.rglob("*")):
        if SKIPPED_PARTS.intersection(path.relative_to(apps).parts) or not path.is_file():
            continue
        relative = path.relative_to(apps).as_posix()
        stem = path.stem.lower().replace("_", "-")
        if path.suffix in {".csv", ".po", ".json", ".mo"} and LANGUAGE.lower() in stem:
            found.append(f"{relative}: {LANGUAGE} catalog file")
            continue
        if path.suffix not in {".csv", ".po"}:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if LANGUAGE in line or START_MARK in line:
                found.append(f"{relative}:{number}: {LANGUAGE} row")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="write the en-XA catalog")
    build.add_argument("--output", type=Path, required=True)
    load = commands.add_parser("load", help="load the catalog into one trial site")
    load.add_argument("--site", required=True)
    load.add_argument("--catalog", type=Path, required=True)
    load.add_argument("--sites-path", type=Path, default=Path("sites"))
    scan = commands.add_parser("scan", help="report embedded texts in a JSON response body")
    scan.add_argument("response", type=Path)
    commands.add_parser("check-product", help="fail when product files hold en-XA rows")
    options = parser.parse_args(argv)

    if options.command == "build":
        rows = build_catalog(source_messages(source_catalogs()))
        write_catalog(rows, options.output)
        print(f"{len(rows)} {LANGUAGE} rows written to {options.output}")
        return 0
    if options.command == "load":
        import frappe

        loader = SiteCatalogLoader(frappe, options.sites_path)
        count = loader.load(options.site, read_catalog(options.catalog))
        print(f"{count} {LANGUAGE} rows loaded into {options.site}")
        return 0
    if options.command == "scan":
        body = json.loads(options.response.read_text(encoding="utf-8"))
        embedded = embedded_messages(body)
        for text in embedded:
            print(f"embedded text, not from the catalog: {text}")
        return int(bool(embedded))
    found = product_pseudo_rows()
    for line in found:
        print(line)
    return int(bool(found))


if __name__ == "__main__":
    sys.exit(main())
