# SPDX-License-Identifier: MIT
"""Locale-aware letter case, collation keys and search text analysis (CC-158, CC-P255, CC-P318)."""

import re
import sys
import unicodedata
from collections.abc import Mapping
from typing import Any

import frappe

from platform_core.collation import (
	ALPHABET_RANKS,
	SEARCH_CASE_RULES,
	TURKISH_CIRCUMFLEX,
)
from platform_core.locale_chain import parse_language_tag
from platform_core.sdk.search import SearchAnalyzer, TurkishStemmer, WordSegmenter
from platform_core.shell.locale_number_money import parse_formatting_locale_tag

_THIS_MODULE = sys.modules[__name__]
_bound_runtime: Any = None


def bind_runtime(runtime_module: Any) -> None:
	"""Bind the `session_locale` module so `patch.object(session_locale, "frappe", ...)` applies here."""
	global _bound_runtime
	if _bound_runtime is None:
		_bound_runtime = runtime_module


def _runtime_owner() -> Any:
	if sys.modules.get(__name__) is _THIS_MODULE:
		return sys.modules.get("platform_core.shell.session_locale") or _bound_runtime
	return _bound_runtime or sys.modules.get("platform_core.shell.session_locale")


def _active_frappe() -> Any:
	owner = _runtime_owner()
	return getattr(owner, "frappe", frappe) if owner is not None else frappe


def _base_language(language_tag: str) -> str:
	parsed = parse_language_tag(language_tag)
	if parsed:
		return parsed[1]
	parsed_extended = parse_formatting_locale_tag(language_tag)
	return parsed_extended.language if parsed_extended else ""


def upper(text: str, language_tag: str) -> str:
	"""Apply Turkic dotted I before Unicode uppercasing."""
	if _base_language(language_tag) in SEARCH_CASE_RULES:
		text = unicodedata.normalize("NFC", text).replace("i", "İ")
	return text.upper()


def lower(text: str, language_tag: str) -> str:
	"""Lowercase the whole word to preserve contextual forms such as final sigma."""
	rule = SEARCH_CASE_RULES.get(_base_language(language_tag))
	if rule:
		text = unicodedata.normalize("NFC", text).translate(str.maketrans(rule))
	return text.lower()


def collation_key(text: str, language_tag: str) -> tuple:
	"""Use dictionary order for German and distinct letter ranks for local alphabets."""
	language = _base_language(language_tag)
	text = unicodedata.normalize("NFC", text)
	if language == "de":
		folded = text.casefold()
		base = "".join(c for c in unicodedata.normalize("NFD", folded) if not unicodedata.combining(c))
		return base, folded
	if ranks := ALPHABET_RANKS.get(language):
		folded = fold_search_text(text, language_tag)
		if language == "tr":
			folded = folded.translate(TURKISH_CIRCUMFLEX)
		return tuple((ranks.get(letter, len(ranks)), ord(letter)) for letter in folded)
	return (text,)


def fold_search_text(raw_text, language_tag: str = "tr-TR") -> str:
	"""Search form of a text: small letters by the language's case rule (CC-158).

	In Turkish the dotted capital I becomes i and the dotless capital I becomes the dotless i. A
	language without its own rule uses the Unicode default. Composed and decomposed forms of a letter give the same result.
	"""
	if not isinstance(raw_text, str):
		raise ValueError("The search text must be text.")
	text = lower(unicodedata.normalize("NFC", raw_text), language_tag)
	return unicodedata.normalize("NFC", text.casefold())


class SimpleTurkishStemmer:
	"""Small stand-in for a morphological provider. Only strip known suffixes."""

	def stem(self, word: str) -> str:
		for suffix in ("lardan", "lerden", "lar", "ler", "dan", "den"):
			if word.endswith(suffix) and len(word) >= len(suffix) + 3:
				return word.removesuffix(suffix)
		return word


class SimpleWordSegmenter:
	"""Stand-in for dictionary segmentation. Keep combining marks with their base."""

	def segment(self, text: str, language: str) -> tuple[str, ...]:
		parts = []
		for char in text:
			if parts and unicodedata.category(char).startswith("M"):
				parts[-1] += char
			elif char.isalnum():
				parts.append(char)
		return tuple(parts)


class DefaultSearchAnalyzer:
	def __init__(
		self,
		*,
		ignore_accents: bool = False,
		stemmer: TurkishStemmer | None = None,
		segmenter: WordSegmenter | None = None,
		synonyms: Mapping[str, list[str]] | None = None,
	):
		self.ignore_accents = ignore_accents
		self.stemmer = stemmer or SimpleTurkishStemmer()
		self.segmenter = segmenter or SimpleWordSegmenter()
		self.synonyms = synonyms or {}

	def normalize(self, text: str, language_tag: str) -> str:
		folded = fold_search_text(text, language_tag)
		if not self.ignore_accents:
			return folded
		# Fold Turkic I before decomposing accents. Keep marks in non-Latin scripts.
		letters = []
		latin = False
		for char in unicodedata.normalize("NFD", folded):
			if not unicodedata.category(char).startswith("M"):
				latin = unicodedata.name(char, "").startswith("LATIN ")
			elif latin:
				continue
			letters.append(char)
		return unicodedata.normalize("NFC", "".join(letters))

	def analyze(self, text: str, language_tag: str) -> tuple[frozenset[str], ...]:
		language = _base_language(language_tag)
		folded = self.normalize(text, language_tag)
		if language in {"ja", "zh", "th"}:
			words = self.segmenter.segment(folded, language)
		else:
			words = re.findall(r"\w+", folded)

		def key(word: str) -> str:
			return self.stemmer.stem(word) if language == "tr" else word

		groups = {}
		for name, aliases in self.synonyms.items():
			if not isinstance(name, str) or not isinstance(aliases, list):
				continue
			group = {
				key(self.normalize(alias.strip(), language_tag))
				for alias in (name, *aliases)
				if isinstance(alias, str) and alias.strip()
			}
			for member in group:
				groups.setdefault(member, set()).update(group)
		return tuple(frozenset(groups.get(root, (root,))) for root in map(key, words))


def search_text_matches(
	query,
	title,
	language_tag: str = "tr-TR",
	*,
	ignore_accents: bool = False,
	analyzer: SearchAnalyzer | None = None,
) -> bool:
	"""Preserve substring search and match contiguous sequences of equivalent words."""
	if analyzer is None:
		active_runtime = _active_frappe()
		synonyms = (getattr(active_runtime, "conf", None) or {}).get("search_synonyms")
		default = DefaultSearchAnalyzer(
			ignore_accents=ignore_accents,
			synonyms=synonyms if isinstance(synonyms, Mapping) else None,
		)
		if default.normalize(query, language_tag).strip() in default.normalize(title, language_tag):
			return True
		analyzer = default
	query_keys = analyzer.analyze(query, language_tag)
	title_keys = analyzer.analyze(title, language_tag)
	return bool(query_keys) and any(
		all(keys & title_keys[start + offset] for offset, keys in enumerate(query_keys))
		for start in range(len(title_keys) - len(query_keys) + 1)
	)
