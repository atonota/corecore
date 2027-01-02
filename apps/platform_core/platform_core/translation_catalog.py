# SPDX-License-Identifier: MIT
"""Server translation catalogs in the gettext PO format (CC-P425).

An app keeps its translations in `<app>/locale/<language>.po`, the folder Frappe 16 compiles
(`frappe/gettext/translate.py`, `get_po_path` and `compile_translations`). Weblate reads PO
files; it does not read the three-column `translations/<language>.csv` files they replace.

A row is `[source, translation, context]`, the same list that `csv.reader` gave for the old
files. The context is "" when a row has none. Two rows with the same source and different
contexts stay two PO entries, so Frappe keys them `source:context` as before.

Lines are not wrapped, so a changed translation changes one line. The module has no Frappe
import: tests and repository checks read the catalogs without a bench.

Move the CSV files of an app folder to PO files:

    python3.14 -B apps/platform_core/platform_core/translation_catalog.py migrate apps/<app>/<app>
"""

import argparse
import csv
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

CATALOG_FOLDER = "locale"
LEGACY_FOLDER = "translations"
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r"}
_UNESCAPES = {"\\": "\\", '"': '"', "n": "\n", "t": "\t", "r": "\r"}


def catalog_path(app_folder: Path, language: str) -> Path:
	"""PO file of one language in an app package folder, such as `platform_core/locale/tr.po`."""
	return Path(app_folder) / CATALOG_FOLDER / f"{language.replace('-', '_')}.po"


def catalog_paths(app_folder: Path) -> list[Path]:
	"""Every PO catalog of an app package folder."""
	return sorted((Path(app_folder) / CATALOG_FOLDER).glob("*.po"))


def _quote(text: str) -> str:
	return '"' + "".join(_ESCAPES.get(char, char) for char in text) + '"'


def _unquote(quoted: str, path: Path, number: int) -> str:
	quoted = quoted.strip()
	if len(quoted) < 2 or quoted[0] != '"' or quoted[-1] != '"':
		raise ValueError(f"{path}:{number}: a PO string must be quoted.")
	body, text, index = quoted[1:-1], [], 0
	while index < len(body):
		char = body[index]
		if char == "\\":
			escaped = body[index + 1 : index + 2]
			if escaped not in _UNESCAPES:
				raise ValueError(f"{path}:{number}: unknown escape \\{escaped}.")
			text.append(_UNESCAPES[escaped])
			index += 2
		else:
			text.append(char)
			index += 1
	return "".join(text)


def numbered_rows(text: str, path: Path = Path("<po>")) -> list[tuple[int, list[str]]]:
	"""(first line, row) of each entry of a PO text in file order.

	The header and old (`#~`) entries are left out.
	"""
	rows: list[tuple[int, list[str]]] = []
	entry: dict[str, str] = {}
	field = None
	start = 0

	def close():
		if entry.get("msgid"):
			rows.append((start, [entry["msgid"], entry.get("msgstr", ""), entry.get("msgctxt", "")]))
		entry.clear()

	for number, raw_line in enumerate(text.splitlines(), start=1):
		line = raw_line.strip()
		if not line or line.startswith("#"):
			if line.startswith("#~") or not line:
				field = None
			continue
		if line.startswith('"'):
			if field is None:
				raise ValueError(f"{path}:{number}: a continued string has no keyword.")
			entry[field] += _unquote(line, path, number)
			continue
		keyword, _space, quoted = line.partition(" ")
		if keyword not in ("msgctxt", "msgid", "msgstr"):
			raise ValueError(f"{path}:{number}: unsupported keyword {keyword}.")
		if keyword in ("msgctxt", "msgid") and "msgstr" in entry:
			close()
		if not entry:
			start = number
		if keyword in entry:
			raise ValueError(f"{path}:{number}: {keyword} repeats in one entry.")
		field = keyword
		entry[keyword] = _unquote(quoted, path, number)
	close()
	return rows


def parse_rows(text: str, path: Path = Path("<po>")) -> list[list[str]]:
	"""Rows of a PO text in file order."""
	return [row for _line, row in numbered_rows(text, path)]


def read_rows(path: Path) -> list[list[str]]:
	"""Rows of a PO catalog; an empty list when the file does not exist."""
	path = Path(path)
	if not path.is_file():
		return []
	return parse_rows(path.read_text(encoding="utf-8"), path)


def format_rows(rows: Iterable[Sequence[str]], language: str) -> str:
	"""PO text of the rows. A (source, context) pair may appear only once."""
	language = language.replace("-", "_")
	lines = [
		'msgid ""',
		'msgstr ""',
		_quote(f"Language: {language}\n"),
		_quote("MIME-Version: 1.0\n"),
		_quote("Content-Type: text/plain; charset=UTF-8\n"),
		_quote("Content-Transfer-Encoding: 8bit\n"),
	]
	seen = set()
	for row in rows:
		source, translation, context = [*row, "", ""][:3]
		if not source:
			raise ValueError("A PO row needs a source text.")
		if (source, context) in seen:
			raise ValueError(f"The row {source!r} with context {context!r} repeats.")
		seen.add((source, context))
		lines.append("")
		if context:
			lines.append(f"msgctxt {_quote(context)}")
		lines += [f"msgid {_quote(source)}", f"msgstr {_quote(translation)}"]
	return "\n".join(lines) + "\n"


def write_rows(path: Path, rows: Iterable[Sequence[str]], language: str) -> None:
	path = Path(path)
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(format_rows(rows, language), encoding="utf-8")


def migrate(app_folder: Path) -> list[Path]:
	"""Move every `translations/<language>.csv` of an app package folder to `locale/`.

	A three-column CSV row becomes one PO entry, so every language keeps its row count and texts.
	The CSV file is removed after its PO file reads back the same rows. An existing PO file is
	never overwritten.
	"""
	written = []
	for csv_path in sorted((Path(app_folder) / LEGACY_FOLDER).glob("*.csv")):
		with csv_path.open(encoding="utf-8", newline="") as handle:
			rows = [[*row, "", ""][:3] for row in csv.reader(handle) if row]
		po_path = catalog_path(app_folder, csv_path.stem)
		if po_path.exists():
			raise FileExistsError(f"{po_path} exists. Merge {csv_path} by hand.")
		write_rows(po_path, rows, csv_path.stem)
		if read_rows(po_path) != rows:
			po_path.unlink()
			raise ValueError(f"{po_path} does not read back the rows of {csv_path}.")
		csv_path.unlink()
		written.append(po_path)
	return written


def main(argv: Sequence[str] | None = None) -> int:
	parser = argparse.ArgumentParser(description="Move CSV translation files to PO files.")
	parser.add_argument("command", choices=["migrate"])
	parser.add_argument("app_folders", nargs="+", type=Path)
	arguments = parser.parse_args(argv)
	for app_folder in arguments.app_folders:
		for path in migrate(app_folder):
			print(path)
	return 0


if __name__ == "__main__":
	sys.exit(main())
