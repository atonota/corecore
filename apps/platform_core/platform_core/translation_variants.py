# SPDX-License-Identifier: MIT
"""A language variant file keeps only the rows that differ from its root language (CC-P302).

A variant is a language with a region, such as `en-GB` or `tr-TR`. Its root is the language
without the region, such as `en` or `tr`. Frappe 16 reads the root catalogue first and lays the
variant over it (`frappe/translate.py`, `get_all_translations` and `get_translations_from_apps`).
So a row that is missing from the variant comes from the root, and a variant row that repeats the
root adds nothing. This check reports such repeated rows.

The check reads the same files Frappe reads:

- `<app>/translations/<language>.csv` with the rows `source,translation[,context]`,
- `<app>/locale/<language>.po` with `_` between language and region, such as `tr_TR.po`.

The key of a row is the source text, then `:` and the context when the row has one, as in Frappe.
English is the source language. A root `en` row that is missing means the source text itself.

Run the check from the repository root. It exits with 1 when a variant file has a redundant row:

    python3.14 -B apps/platform_core/platform_core/translation_variants.py
"""

import ast
import csv
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

SOURCE_LANGUAGE = "en"
CSV_FOLDER = "translations"
PO_FOLDER = "locale"


@dataclass(frozen=True)
class RedundantRow:
	"""One variant row whose text is the same as the root language text."""

	path: Path
	language: str
	root_language: str
	key: str
	text: str

	def describe(self) -> str:
		return (
			f"{self.path}: {self.key!r} is the same in {self.language} and {self.root_language}."
			f" Remove the row from the {self.language} file."
		)


def language_of(path: Path) -> str:
	"""Frappe language code of a translation file, such as "tr-TR" for `tr_TR.po`."""
	return path.stem.replace("_", "-")


def root_of(language: str) -> str | None:
	"""Root language of a variant, as `frappe.translate.get_parent_language` finds it."""
	for separator in ("_", "-"):
		if separator in language:
			return language.split(separator)[0]
	return None


def _row_key(source: str, context: str | None) -> str:
	return f"{source}:{context}" if context else source


@dataclass(frozen=True)
class CatalogRow:
	"""The source text and the translation of one row."""

	source: str
	translation: str


def read_csv_rows(path: Path) -> dict[str, CatalogRow]:
	"""Rows of one CSV translation file, keyed as Frappe keys them."""
	rows = {}
	with path.open(encoding="utf-8", newline="") as source_file:
		for row in csv.reader(source_file):
			if len(row) not in (2, 3):
				continue
			source = row[0].replace("\\n", "\n")
			translation = row[1].replace("\\n", "\n").strip()
			rows[_row_key(source, row[2] if len(row) == 3 else None)] = CatalogRow(source, translation)
	return rows


def _po_string(text: str) -> str:
	return ast.literal_eval(text.strip())


def read_po_rows(path: Path) -> dict[str, CatalogRow]:
	"""Rows of one PO translation file, keyed as Frappe keys them.

	The header, fuzzy rows, plural rows and old rows (`#~`) are skipped, as when Frappe compiles
	the file. A string may go on over several quoted lines.
	"""
	rows = {}
	entry: dict[str, str] = {}
	state = {"fuzzy": False, "field": None}

	def close_entry():
		if entry.get("msgid") and "msgid_plural" not in entry and not state["fuzzy"]:
			key = _row_key(entry["msgid"], entry.get("msgctxt"))
			rows[key] = CatalogRow(entry["msgid"], entry.get("msgstr", ""))
		entry.clear()
		state.update(fuzzy=False, field=None)

	for raw_line in path.read_text(encoding="utf-8").splitlines():
		line = raw_line.strip()
		if not line:
			close_entry()
		elif line.startswith("#"):
			if entry:
				close_entry()
			if line.startswith("#,") and "fuzzy" in line:
				state["fuzzy"] = True
		elif line.startswith('"'):
			if state["field"]:
				entry[state["field"]] += _po_string(line)
		else:
			keyword, _space, quoted_text = line.partition(" ")
			if keyword in ("msgctxt", "msgid") and "msgstr" in entry:
				close_entry()
			state["field"] = keyword
			entry[keyword] = _po_string(quoted_text)
	close_entry()
	return rows


class TranslationFiles:
	"""Translation files of some app folders, read the way Frappe reads them."""

	def __init__(self, apps: Iterable[Path]):
		self.apps = [Path(app) for app in apps]

	@staticmethod
	def files(app: Path) -> list[Path]:
		return sorted((app / CSV_FOLDER).glob("*.csv")) + sorted((app / PO_FOLDER).glob("*.po"))

	@staticmethod
	def file_for(app: Path, language: str, suffix: str) -> Path:
		if suffix == ".po":
			return app / PO_FOLDER / f"{language.replace('-', '_')}.po"
		return app / CSV_FOLDER / f"{language}.csv"

	@staticmethod
	def rows(path: Path) -> dict[str, CatalogRow]:
		if not path.is_file():
			return {}
		return read_po_rows(path) if path.suffix == ".po" else read_csv_rows(path)

	def exact_catalog(self, language: str) -> dict[str, str]:
		"""Translations of exactly this language in every app. The root language is not merged in."""
		catalog = {}
		for app in self.apps:
			for suffix in (".csv", ".po"):
				rows = self.rows(self.file_for(app, language, suffix))
				catalog.update({key: row.translation for key, row in rows.items()})
		return catalog

	def redundant_rows(self) -> list[RedundantRow]:
		findings = []
		for app in self.apps:
			for path in self.files(app):
				findings.extend(self._redundant_rows_in(app, path))
		return findings

	def _redundant_rows_in(self, app: Path, path: Path) -> list[RedundantRow]:
		language = language_of(path)
		root = root_of(language)
		if root is None:
			return []
		root_rows = self.rows(self.file_for(app, root, path.suffix))
		findings = []
		for key, row in self.rows(path).items():
			root_row = root_rows.get(key)
			if root_row is not None:
				root_text = root_row.translation
			elif root == SOURCE_LANGUAGE:
				# English is the source language. Without a root row the reader sees the source text.
				root_text = row.source
			else:
				continue
			if row.translation and row.translation == root_text:
				findings.append(RedundantRow(path, language, root, key, row.translation))
		return findings


def redundant_variant_rows(apps: Iterable[Path]) -> list[RedundantRow]:
	"""Variant rows that repeat the root language in the given app folders."""
	return TranslationFiles(apps).redundant_rows()


def repository_apps(repository: Path) -> list[Path]:
	"""App folders of this repository that hold translation files, such as apps/platform_core/platform_core."""
	apps = []
	for app in sorted((repository / "apps").glob("*/*")):
		if (app / CSV_FOLDER).is_dir() or (app / PO_FOLDER).is_dir():
			apps.append(app)
	return apps


def main(argv: Sequence[str] | None = None) -> int:
	"""Check the given app folders, or every app of the repository. Exit 1 on a redundant row."""
	arguments = list(sys.argv[1:] if argv is None else argv)
	repository = Path(__file__).resolve().parents[3]
	apps = [Path(argument) for argument in arguments] or repository_apps(repository)
	findings = redundant_variant_rows(apps)
	for finding in findings:
		print(finding.describe())
	if findings:
		return 1
	print(f"Variant translation files keep only differences ({len(apps)} apps checked).")
	return 0


if __name__ == "__main__":
	sys.exit(main())
