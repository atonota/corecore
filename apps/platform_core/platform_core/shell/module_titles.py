# SPDX-License-Identifier: MIT
"""Titles of module screens and help topics in the reader's language (CC-P417).

A module declares each title in en-GB. The translation comes from the module's own translation
files. The tags of the fallback chain of the request language `frappe.local.lang` are tried in
order. The first non-empty translation wins, else the en-GB title stays. Catalogs are cached by
app and language only, so no reader gets another reader's language.
"""

from collections.abc import Callable, Mapping
from typing import Protocol

import frappe

from platform_core.locale_chain import DEFAULT_LANGUAGE_TAG, fallback_chain


class AppCatalogs(Protocol):
	"""Reads the translations of one app in one language. Keys are the en-GB source texts."""

	def messages(self, app: str, language: str) -> Mapping[str, str]: ...


class FrappeAppCatalogs:
	"""Production reader. It reads the app's own CSV and PO files the way Frappe reads them."""

	def __init__(self) -> None:
		self._cache: dict[tuple[str, str], Mapping[str, str]] = {}

	def messages(self, app: str, language: str) -> Mapping[str, str]:
		key = (app, language)
		if key not in self._cache:
			from frappe.translate import get_translations_from_apps

			try:
				self._cache[key] = get_translations_from_apps(language, apps=[app]) or {}
			except ImportError:
				# An app without an importable package has no translation files to read.
				self._cache[key] = {}
		return self._cache[key]


class ModuleTitles:
	"""Translate declared titles for one reader. Build one for each reader from its fallback chain."""

	def __init__(self, fallback_chain, catalogs: AppCatalogs) -> None:
		self._chain = tuple(fallback_chain) or (DEFAULT_LANGUAGE_TAG,)
		self._catalogs = catalogs

	def translate(self, app: str, title: str) -> str:
		"""Return the first non-empty translation of the chain, or the en-GB title."""
		for tag in self._chain:
			if tag == DEFAULT_LANGUAGE_TAG:
				break
			text = self._catalogs.messages(app, tag).get(title)
			if isinstance(text, str) and text.strip():
				return text
		return title

	def localize(self, app: str, entries: list[dict]) -> list[dict]:
		"""Copy each entry with its title in the reader's language."""
		return [{**entry, "title": self.translate(app, entry["title"])} for entry in entries]


class ModuleTitleService:
	"""Build the title translator of the current request. Services come through the constructor."""

	def __init__(
		self, catalogs: AppCatalogs | None = None, language: Callable[[], str | None] | None = None
	) -> None:
		self._catalogs = catalogs or FrappeAppCatalogs()
		self._language = language or _request_language

	def for_request(self) -> ModuleTitles:
		return ModuleTitles(fallback_chain(self._language() or DEFAULT_LANGUAGE_TAG), self._catalogs)

	def localize(self, manifest: dict) -> dict:
		"""Copy the manifest with each screen and help topic title in the request language."""
		titles = self.for_request()
		apps = [
			{
				**app,
				"screens": titles.localize(app["name"], app["screens"]),
				"help_topics": titles.localize(app["name"], app["help_topics"]),
			}
			for app in manifest["apps"]
		]
		return {**manifest, "apps": apps}


def _request_language() -> str | None:
	return getattr(frappe.local, "lang", None)
