# SPDX-License-Identifier: MIT
"""Cross-script person name matching, ICAO Doc 9303 MRZ transliteration and phonetic indexing (CC-P283).

`NameMatchKey` is the SDK contract for converting person names to ICAO Doc 9303 Machine Readable
Zone (MRZ) format and computing cross-script search keys.

`IcaoNameMatchKey` is the built-in implementation:
- Latin, Cyrillic and Greek characters are transliterated in-process per ICAO Doc 9303 Part 3
  Section 6 (and ELOT 743 / ISO 843 Type 1 for Greek travel documents).
- Equivalent spellings configured by a tenant are read from the active site's
  `name_variation_dictionary` setting through an injected `NameVariationDictionary`.
- Arabic, Hebrew and Chinese characters stand behind an injected `ScriptTransliterationProvider`
  (or the active site's allow-listed `name_transliteration_provider` setting). When no provider
  answers for those scripts, `MissingTransliterationProviderError` is raised without guessing.

Error messages never include raw person names so personal data does not leak into logs.

Responsibilities are split across three modules (CC-P501). `name_match_transliteration` holds
contracts, errors and ICAO script transliteration. `name_match_adapters` holds variation
dictionaries and Frappe site adapters. This module holds `IcaoNameMatchKey`, `NamePhoneticIndex`,
the SDK entrypoints and re-exports every name of the other two modules.
"""

import re

from platform_core.sdk.name_match_adapters import (
	SiteNameVariationDictionary,
	SiteScriptTransliterationProvider,
	StaticNameVariationDictionary,
	_active_site_conf,
	_build_equivalence_set,
	_EquivalenceDisjointSet,
)
from platform_core.sdk.name_match_transliteration import (
	BUILTIN_SCRIPTS,
	MAX_NAME_LENGTH,
	MAX_VARIATION_ENTRIES,
	PROVIDER_SCRIPTS,
	SCRIPT_ARABIC,
	SCRIPT_CHINESE,
	SCRIPT_CYRILLIC,
	SCRIPT_GREEK,
	SCRIPT_HEBREW,
	SCRIPT_LATIN,
	TRANSLITERATION_PROVIDER_HOOK,
	TRANSLITERATION_PROVIDER_SETTING,
	VARIATION_DICTIONARY_SETTING,
	MissingTransliterationProviderError,
	NameMatchError,
	NameMatchKey,
	NameVariationDictionary,
	ScriptTransliterationProvider,
	UnsupportedScriptError,
	_ARABIC_TATWEEL,
	_COMBINING_DIAERESIS,
	_CYRILLIC_MAP,
	_GERMAN_UMLAUT_MAP,
	_GREEK_ACCENTS,
	_GREEK_DIPHTHONG_PREFIXES,
	_GREEK_GAMMA_DIGRAPHS,
	_GREEK_SINGLE_MAP,
	_GREEK_VOICED_FOLLOWERS,
	_HEBREW_PUNCTUATION_MARKS,
	_IGNORABLE_CODES,
	_LATIN_FIXED_MAP,
	_NORDIC_RING_MAP,
	_OMITTED_APOSTROPHES,
	_SEPARATOR_CHARACTERS,
	_base_locale,
	_classify_letter_script,
	_clean_name_input,
	_script_runs,
	_split_raw_tokens,
	_transliterate_builtin_only,
	_transliterate_cyrillic_run,
	_transliterate_greek_run,
	_transliterate_latin_run,
	_transliterate_tokens,
)

_ASCII_VOWELS = frozenset({"A", "E", "I", "O", "U", "Y"})
_PHONETIC_DIGRAPH_RULES: tuple[tuple[str, str], ...] = (
	("SHCH", "SH"),
	("TCH", "CH"),
	("PH", "F"),
	("KH", "H"),
	("CK", "K"),
	("KS", "X"),
	("QU", "KW"),
	("AE", "A"),
	("OE", "O"),
	("UE", "U"),
	("OU", "U"),
	("W", "V"),
)
_SOFT_C_FOLLOWERS = re.compile(r"C(?=[EIY])")
_HARD_C_NOT_CH = re.compile(r"C(?!H)")


def _phonetic_token(token: str) -> str:
	if not token:
		return ""
	word = token.upper()
	if word.startswith("IU"):
		word = "YU" + word[2:]
	elif word.startswith("IA"):
		word = "YA" + word[2:]
	elif word.startswith("IE"):
		word = "YE" + word[2:]
	for source_seq, target_seq in _PHONETIC_DIGRAPH_RULES:
		word = word.replace(source_seq, target_seq)
	word = _SOFT_C_FOLLOWERS.sub("S", word)
	word = _HARD_C_NOT_CH.sub("K", word)
	word = word.replace("Q", "K")
	if not word:
		return ""
	skeleton_chars = [word[0]]
	for character in word[1:]:
		if character in _ASCII_VOWELS:
			continue
		if character != skeleton_chars[-1]:
			skeleton_chars.append(character)
	return "".join(skeleton_chars)


class IcaoNameMatchKey:
	"""Built-in `NameMatchKey` implementation using constructor-injected dictionary and provider."""

	def __init__(
		self,
		variation_dictionary: NameVariationDictionary | None = None,
		transliteration_provider: ScriptTransliterationProvider | None = None,
		*,
		locale: str | None = None,
	) -> None:
		if variation_dictionary is not None and not callable(
			getattr(variation_dictionary, "canonicalize", None)
		):
			raise TypeError(
				"IcaoNameMatchKey requires a variation_dictionary with a canonicalize(tokens) method."
			)
		if transliteration_provider is not None and not callable(
			getattr(transliteration_provider, "transliterate", None)
		):
			raise TypeError(
				"IcaoNameMatchKey requires a transliteration_provider with transliterate(text, script)."
			)
		self._locale = locale
		self._provider = transliteration_provider
		if variation_dictionary is None:
			self._dictionary: NameVariationDictionary = SiteNameVariationDictionary(
				token_normalizer=self._tokens_for
			)
		else:
			self._dictionary = variation_dictionary

	def _tokens_for(self, name: str) -> tuple[str, ...]:
		return _transliterate_tokens(name, provider=self._provider, locale=self._locale)

	def mrz(self, name: str) -> str:
		return "<".join(self._tokens_for(name))

	def key(self, name: str) -> str:
		tokens = self._tokens_for(name)
		canonical_tokens = self._dictionary.canonicalize(tokens)
		return " ".join(canonical_tokens)

	def phonetic_key(self, name: str) -> str:
		canonical_key = self.key(name)
		if not canonical_key:
			return ""
		return " ".join(
			folded for token in canonical_key.split(" ") if (folded := _phonetic_token(token))
		)

	def matches(self, first_name: str, second_name: str) -> bool:
		first_key = self.key(first_name)
		if not first_key:
			return False
		return first_key == self.key(second_name)


class NamePhoneticIndex:
	"""In-memory cross-script and phonetic search index backed by an injected `NameMatchKey`."""

	def __init__(self, matcher: NameMatchKey | None = None) -> None:
		if matcher is not None and not isinstance(matcher, NameMatchKey):
			raise TypeError("NamePhoneticIndex requires a NameMatchKey implementation.")
		self._matcher: NameMatchKey = site_name_match_key() if matcher is None else matcher
		self._by_key: dict[str, list[str]] = {}
		self._by_phonetic: dict[str, list[str]] = {}

	def add(self, record_id: str, name: str) -> None:
		if not isinstance(record_id, str) or not record_id.strip():
			raise NameMatchError("The record identifier must be a non-empty string.")
		cleaned_id = record_id.strip()
		exact_key = self._matcher.key(name)
		if exact_key:
			bucket = self._by_key.setdefault(exact_key, [])
			if cleaned_id not in bucket:
				bucket.append(cleaned_id)
		phonetic = self._matcher.phonetic_key(name)
		if phonetic:
			phonetic_bucket = self._by_phonetic.setdefault(phonetic, [])
			if cleaned_id not in phonetic_bucket:
				phonetic_bucket.append(cleaned_id)

	def search(self, query: str) -> tuple[str, ...]:
		exact_key = self._matcher.key(query)
		if not exact_key:
			return ()
		return tuple(self._by_key.get(exact_key, ()))

	def search_phonetic(self, query: str) -> tuple[str, ...]:
		phonetic = self._matcher.phonetic_key(query)
		if not phonetic:
			return ()
		return tuple(self._by_phonetic.get(phonetic, ()))


def site_name_match_key(*, locale: str | None = None) -> NameMatchKey:
	"""Build a `NameMatchKey` bound to the active Frappe site's dictionary and provider settings."""
	provider = SiteScriptTransliterationProvider()
	dictionary = SiteNameVariationDictionary(
		token_normalizer=lambda raw_entry: _transliterate_tokens(
			raw_entry,
			provider=provider,
			locale=locale,
		)
	)
	return IcaoNameMatchKey(
		variation_dictionary=dictionary,
		transliteration_provider=provider,
		locale=locale,
	)


def icao_mrz(
	name: str,
	*,
	locale: str | None = None,
	transliteration_provider: ScriptTransliterationProvider | None = None,
) -> str:
	"""Convert `name` to ICAO Doc 9303 MRZ format using the site or injected script provider."""
	active_provider = (
		SiteScriptTransliterationProvider()
		if transliteration_provider is None
		else transliteration_provider
	)
	matcher = IcaoNameMatchKey(
		variation_dictionary=StaticNameVariationDictionary(),
		transliteration_provider=active_provider,
		locale=locale,
	)
	return matcher.mrz(name)


def name_match_key(name: str, *, matcher: NameMatchKey | None = None) -> str:
	"""Compute the cross-script and dictionary-normalized search key of `name`."""
	active_matcher = site_name_match_key() if matcher is None else matcher
	return active_matcher.key(name)
