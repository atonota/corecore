# SPDX-License-Identifier: MIT
"""Versioned mobile language pack assembly with constructor-injected collaborators."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import frappe

from platform_core.collation import CollationVersionProvider, UnicodeCollationVersionProvider
from platform_core.notification_email import OPEN_LANGUAGES

from .protocol import MobileError, content_digest, validate_language_tag

LOCALES_FILENAME = "locales.json"
PO_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}


@dataclass(frozen=True, slots=True)
class LanguagePack:
	"""Immutable mobile language pack representation and its SHA-256 version digest."""

	language: str
	root_language: str
	version: str
	collation_version: str
	catalogs: dict[str, dict[str, str]]
	messages: dict[str, str]

	def to_dict(self) -> dict[str, object]:
		return {
			"language": self.language,
			"root_language": self.root_language,
			"version": self.version,
			"collation_version": self.collation_version,
			"catalogs": self.catalogs,
			"messages": self.messages,
		}


class OpenLanguageProvider(Protocol):
	"""Return the set of root language codes opened by the platform contract."""

	def open_languages(self) -> frozenset[str]: ...


class CatalogProvider(Protocol):
	"""Read unmerged translation entries for a single language tag."""

	def read_catalog(self, language_tag: str) -> Mapping[str, str]: ...


def _catalog_key(source_text: str, context_name: str) -> str:
	return f"{source_text}:{context_name}" if context_name else source_text


def _unescape_po_literal(quoted_line: str) -> str:
	body = quoted_line[1:-1]
	characters: list[str] = []
	position = 0
	length = len(body)
	while position < length:
		current = body[position]
		if current == "\\" and position + 1 < length:
			next_char = body[position + 1]
			characters.append(PO_ESCAPES.get(next_char, next_char))
			position += 2
		else:
			characters.append(current)
			position += 1
	return "".join(characters)


def _read_csv_catalog(csv_path: Path) -> dict[str, str]:
	entries: dict[str, str] = {}
	if not csv_path.is_file():
		return entries
	with csv_path.open(encoding="utf-8", newline="") as stream:
		for row in csv.reader(stream):
			if len(row) < 2 or not row[0] or row[0].startswith("#"):
				continue
			source_text = row[0]
			translated_text = row[1]
			if not translated_text.strip():
				continue
			context_name = row[2].strip() if len(row) > 2 else ""
			entries[_catalog_key(source_text, context_name)] = translated_text
	return entries


def _read_po_catalog(po_path: Path) -> dict[str, str]:
	entries: dict[str, str] = {}
	if not po_path.is_file():
		return entries
	active_section: str | None = None
	msgctxt_parts: list[str] | None = None
	msgid_parts: list[str] | None = None
	msgstr_parts: list[str] | None = None
	fuzzy_flag = False

	def flush_entry() -> None:
		nonlocal active_section, msgctxt_parts, msgid_parts, msgstr_parts, fuzzy_flag
		if msgid_parts is not None and msgstr_parts is not None and not fuzzy_flag:
			source_text = "".join(msgid_parts)
			translated_text = "".join(msgstr_parts)
			context_name = "".join(msgctxt_parts).strip() if msgctxt_parts is not None else ""
			if source_text and translated_text.strip():
				entries[_catalog_key(source_text, context_name)] = translated_text
		active_section = None
		msgctxt_parts = None
		msgid_parts = None
		msgstr_parts = None
		fuzzy_flag = False

	for raw_line in po_path.read_text(encoding="utf-8").splitlines():
		stripped = raw_line.strip()
		if not stripped:
			flush_entry()
			continue
		if stripped.startswith("#,") and "fuzzy" in {flag.strip() for flag in stripped[2:].split(",")}:
			fuzzy_flag = True
			continue
		if stripped.startswith("#"):
			continue
		if stripped.startswith("msgctxt "):
			if msgid_parts is not None:
				flush_entry()
			rest = stripped[len("msgctxt ") :].strip()
			if rest.startswith('"') and rest.endswith('"'):
				msgctxt_parts = [_unescape_po_literal(rest)]
				active_section = "msgctxt"
			continue
		if stripped.startswith("msgid "):
			if msgid_parts is not None and msgstr_parts is not None:
				flush_entry()
			rest = stripped[len("msgid ") :].strip()
			if rest.startswith('"') and rest.endswith('"'):
				msgid_parts = [_unescape_po_literal(rest)]
				active_section = "msgid"
			continue
		if stripped.startswith("msgstr "):
			rest = stripped[len("msgstr ") :].strip()
			if rest.startswith('"') and rest.endswith('"'):
				msgstr_parts = [_unescape_po_literal(rest)]
				active_section = "msgstr"
			continue
		if stripped.startswith('"') and stripped.endswith('"'):
			fragment = _unescape_po_literal(stripped)
			if active_section == "msgctxt" and msgctxt_parts is not None:
				msgctxt_parts.append(fragment)
			elif active_section == "msgid" and msgid_parts is not None:
				msgid_parts.append(fragment)
			elif active_section == "msgstr" and msgstr_parts is not None:
				msgstr_parts.append(fragment)
	flush_entry()
	return entries


class ContractOpenLanguageProvider:
	"""Load open languages from contracts/locales.json with an installed-package fallback."""

	def __init__(self, locales_path: Path | None = None) -> None:
		self._locales_path = locales_path

	def _resolve_contract_file(self) -> Path | None:
		if self._locales_path is not None:
			return self._locales_path if self._locales_path.is_file() else None
		anchor = Path(__file__).resolve()
		for parent in (anchor.parents[2], anchor.parents[4]):
			candidate = parent / "contracts" / LOCALES_FILENAME
			if candidate.is_file():
				return candidate
		return None

	def open_languages(self) -> frozenset[str]:
		contract_path = self._resolve_contract_file()
		if contract_path is not None:
			parsed = json.loads(contract_path.read_text(encoding="utf-8"))
			return frozenset(
				code for code in parsed.get("open_languages", ()) if isinstance(code, str) and code
			)
		return frozenset(OPEN_LANGUAGES)


class SiteTranslationCatalogProvider:
	"""Read translation catalogs from active site applications and custom site rows."""

	def __init__(self, app_paths: Sequence[Path] | None = None) -> None:
		self._app_paths = tuple(Path(folder) for folder in app_paths) if app_paths is not None else None

	def _closed_modules(self) -> set[str]:
		site_conf = getattr(frappe, "conf", None)
		if not hasattr(site_conf, "get"):
			local_ctx = getattr(frappe, "local", None)
			site_conf = getattr(local_ctx, "conf", None)
		closed = site_conf.get("closed_app_modules") if hasattr(site_conf, "get") else None
		if not isinstance(closed, list):
			return set()
		return {name for name in closed if isinstance(name, str) and name}

	def _active_app_directories(self) -> tuple[Path, ...]:
		if self._app_paths is not None:
			return self._app_paths
		get_installed = getattr(frappe, "get_installed_apps", None)
		get_path = getattr(frappe, "get_app_path", None)
		closed = self._closed_modules()
		directories: list[Path] = []
		if callable(get_installed) and callable(get_path):
			for app_name in get_installed() or ():
				if not isinstance(app_name, str) or not app_name or app_name in closed:
					continue
				app_folder = Path(get_path(app_name))
				if app_folder.is_dir():
					directories.append(app_folder)
		if directories:
			return tuple(directories)
		if "platform_core" in closed:
			return ()
		return (Path(__file__).resolve().parents[1],)

	def _read_site_overrides(self, language_tag: str) -> dict[str, str]:
		if self._app_paths is not None:
			return {}
		local_ctx = getattr(frappe, "local", None)
		database = getattr(frappe, "db", None)
		if (
			not getattr(local_ctx, "site", None)
			or database is None
			or not callable(getattr(database, "exists", None))
			or not callable(getattr(database, "get_all", None))
			or not database.exists("DocType", "Translation")
		):
			return {}
		rows = database.get_all(
			"Translation",
			filters={"language": language_tag},
			fields=["source_text", "translated_text", "context"],
			order_by="name asc",
		)
		overrides: dict[str, str] = {}
		for row in rows or ():
			source_text = (
				row.get("source_text") if isinstance(row, Mapping) else getattr(row, "source_text", None)
			)
			translated_text = (
				row.get("translated_text")
				if isinstance(row, Mapping)
				else getattr(row, "translated_text", None)
			)
			context_raw = row.get("context") if isinstance(row, Mapping) else getattr(row, "context", None)
			if (
				isinstance(source_text, str)
				and source_text
				and isinstance(translated_text, str)
				and translated_text.strip()
			):
				context_name = context_raw.strip() if isinstance(context_raw, str) else ""
				overrides[_catalog_key(source_text, context_name)] = translated_text
		return overrides

	def read_catalog(self, language_tag: str) -> dict[str, str]:
		validated_tag, _root = validate_language_tag(language_tag)
		entries: dict[str, str] = {}
		for app_folder in self._active_app_directories():
			entries.update(_read_po_catalog(app_folder / "locale" / f"{validated_tag}.po"))
			entries.update(_read_csv_catalog(app_folder / "translations" / f"{validated_tag}.csv"))
		entries.update(self._read_site_overrides(validated_tag))
		return entries


class LanguagePackService:
	"""Assemble versioned mobile language packs from open-language, catalog and collation services."""

	def __init__(
		self,
		language_provider: OpenLanguageProvider | None = None,
		catalog_provider: CatalogProvider | None = None,
		collation_provider: CollationVersionProvider | None = None,
	) -> None:
		if language_provider is not None and not callable(getattr(language_provider, "open_languages", None)):
			raise TypeError("language_provider must define open_languages().")
		if catalog_provider is not None and not callable(getattr(catalog_provider, "read_catalog", None)):
			raise TypeError("catalog_provider must define read_catalog(language_tag).")
		if collation_provider is not None and not callable(
			getattr(collation_provider, "collation_version", None)
		):
			raise TypeError("collation_provider must define collation_version(root_language).")
		self._language_provider = (
			ContractOpenLanguageProvider() if language_provider is None else language_provider
		)
		self._catalog_provider = (
			SiteTranslationCatalogProvider() if catalog_provider is None else catalog_provider
		)
		self._collation_provider = (
			UnicodeCollationVersionProvider() if collation_provider is None else collation_provider
		)

	def build_pack(self, raw_language: object, *, site: str = "") -> LanguagePack:
		language_tag, root_language = validate_language_tag(raw_language)
		if root_language not in self._language_provider.open_languages():
			raise MobileError("language_not_open", 400)
		root_catalog = dict(sorted(self._catalog_provider.read_catalog(root_language).items()))
		if language_tag == root_language:
			catalogs = {root_language: root_catalog}
			merged_messages = dict(root_catalog)
		else:
			variant_catalog = dict(sorted(self._catalog_provider.read_catalog(language_tag).items()))
			catalogs = {
				root_language: root_catalog,
				language_tag: variant_catalog,
			}
			merged_messages = {**root_catalog, **variant_catalog}
		collation_version = self._collation_provider.collation_version(root_language)
		version_digest = content_digest(
			[
				"mobile-language-pack-v1",
				site,
				language_tag,
				root_language,
				collation_version,
				catalogs,
				merged_messages,
			]
		)
		return LanguagePack(
			language=language_tag,
			root_language=root_language,
			version=version_digest,
			collation_version=collation_version,
			catalogs=catalogs,
			messages=merged_messages,
		)
