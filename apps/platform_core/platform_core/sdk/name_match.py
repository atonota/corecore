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
"""

import json
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from platform_core.sdk.homoglyph import DEFAULT_IGNORABLE

SCRIPT_LATIN = "latin"
SCRIPT_CYRILLIC = "cyrillic"
SCRIPT_GREEK = "greek"
SCRIPT_ARABIC = "arabic"
SCRIPT_HEBREW = "hebrew"
SCRIPT_CHINESE = "chinese"

BUILTIN_SCRIPTS = frozenset({SCRIPT_LATIN, SCRIPT_CYRILLIC, SCRIPT_GREEK})
PROVIDER_SCRIPTS = frozenset({SCRIPT_ARABIC, SCRIPT_HEBREW, SCRIPT_CHINESE})

VARIATION_DICTIONARY_SETTING = "name_variation_dictionary"
TRANSLITERATION_PROVIDER_SETTING = "name_transliteration_provider"
TRANSLITERATION_PROVIDER_HOOK = "name_transliteration_providers"

MAX_NAME_LENGTH = 512
MAX_VARIATION_ENTRIES = 10_000

_IGNORABLE_CODES = frozenset(
	code for first, last in DEFAULT_IGNORABLE for code in range(first, last + 1)
)
_OMITTED_APOSTROPHES = frozenset({"'", "\u2019", "\u2018", "`", "\u02bc", "\u02b9", ".", ","})
_SEPARATOR_CHARACTERS = frozenset({"<", "/", "\\"})
_ASCII_VOWELS = frozenset({"A", "E", "I", "O", "U", "Y"})

# ICAO Doc 9303 Part 3 Section 6 Table A: non-decomposable Latin characters and ligatures.
_LATIN_FIXED_MAP: dict[str, str] = {
	"\u00c6": "AE",  # LATIN CAPITAL LETTER AE
	"\u00e6": "AE",  # LATIN SMALL LETTER AE
	"\u00d0": "D",  # LATIN CAPITAL LETTER ETH
	"\u00f0": "D",  # LATIN SMALL LETTER ETH
	"\u00d8": "OE",  # LATIN CAPITAL LETTER O WITH STROKE
	"\u00f8": "OE",  # LATIN SMALL LETTER O WITH STROKE
	"\u00de": "TH",  # LATIN CAPITAL LETTER THORN
	"\u00fe": "TH",  # LATIN SMALL LETTER THORN
	"\u00df": "SS",  # LATIN SMALL LETTER SHARP S
	"\u1e9e": "SS",  # LATIN CAPITAL LETTER SHARP S
	"\u0110": "D",  # LATIN CAPITAL LETTER D WITH STROKE
	"\u0111": "D",  # LATIN SMALL LETTER D WITH STROKE
	"\u0126": "H",  # LATIN CAPITAL LETTER H WITH STROKE
	"\u0127": "H",  # LATIN SMALL LETTER H WITH STROKE
	"\u0130": "I",  # LATIN CAPITAL LETTER I WITH DOT ABOVE
	"\u0131": "I",  # LATIN SMALL LETTER DOTLESS I
	"\u0132": "IJ",  # LATIN CAPITAL LIGATURE IJ
	"\u0133": "IJ",  # LATIN SMALL LIGATURE IJ
	"\u0138": "K",  # LATIN SMALL LETTER KRA
	"\u013f": "L",  # LATIN CAPITAL LETTER L WITH MIDDLE DOT
	"\u0140": "L",  # LATIN SMALL LETTER L WITH MIDDLE DOT
	"\u0141": "L",  # LATIN CAPITAL LETTER L WITH STROKE
	"\u0142": "L",  # LATIN SMALL LETTER L WITH STROKE
	"\u0149": "N",  # LATIN SMALL LETTER N PRECEDED BY APOSTROPHE
	"\u014a": "N",  # LATIN CAPITAL LETTER ENG
	"\u014b": "N",  # LATIN SMALL LETTER ENG
	"\u0152": "OE",  # LATIN CAPITAL LIGATURE OE
	"\u0153": "OE",  # LATIN SMALL LIGATURE OE
	"\u0166": "T",  # LATIN CAPITAL LETTER T WITH STROKE
	"\u0167": "T",  # LATIN SMALL LETTER T WITH STROKE
	"\u017f": "S",  # LATIN SMALL LETTER LONG S
	"\u0180": "B",  # LATIN SMALL LETTER B WITH STROKE
	"\u0181": "B",  # LATIN CAPITAL LETTER B WITH HOOK
	"\u0253": "B",  # LATIN SMALL LETTER B WITH HOOK
	"\u0187": "C",  # LATIN CAPITAL LETTER C WITH HOOK
	"\u0188": "C",  # LATIN SMALL LETTER C WITH HOOK
	"\u0189": "D",  # LATIN CAPITAL LETTER AFRICAN D
	"\u018a": "D",  # LATIN CAPITAL LETTER D WITH HOOK
	"\u0257": "D",  # LATIN SMALL LETTER D WITH HOOK
	"\u018f": "E",  # LATIN CAPITAL LETTER SCHWA (Azerbaijani)
	"\u0259": "E",  # LATIN SMALL LETTER SCHWA (Azerbaijani)
	"\u0191": "F",  # LATIN CAPITAL LETTER F WITH HOOK
	"\u0192": "F",  # LATIN SMALL LETTER F WITH HOOK
	"\u0193": "G",  # LATIN CAPITAL LETTER G WITH HOOK
	"\u0260": "G",  # LATIN SMALL LETTER G WITH HOOK
	"\u0197": "I",  # LATIN CAPITAL LETTER I WITH STROKE
	"\u0268": "I",  # LATIN SMALL LETTER I WITH STROKE
	"\u0198": "K",  # LATIN CAPITAL LETTER K WITH HOOK
	"\u0199": "K",  # LATIN SMALL LETTER K WITH HOOK
	"\u019a": "L",  # LATIN SMALL LETTER L WITH BAR
	"\u019d": "N",  # LATIN CAPITAL LETTER N WITH LEFT HOOK
	"\u019e": "N",  # LATIN SMALL LETTER N WITH LONG RIGHT LEG
	"\u0272": "N",  # LATIN SMALL LETTER N WITH LEFT HOOK
	"\u019f": "O",  # LATIN CAPITAL LETTER O WITH MIDDLE TILDE
	"\u01a2": "OI",  # LATIN CAPITAL LETTER OI
	"\u01a3": "OI",  # LATIN SMALL LETTER OI
	"\u01a4": "P",  # LATIN CAPITAL LETTER P WITH HOOK
	"\u01a5": "P",  # LATIN SMALL LETTER P WITH HOOK
	"\u01ab": "T",  # LATIN SMALL LETTER T WITH PALATAL HOOK
	"\u01ac": "T",  # LATIN CAPITAL LETTER T WITH HOOK
	"\u01ad": "T",  # LATIN SMALL LETTER T WITH HOOK
	"\u01ae": "T",  # LATIN CAPITAL LETTER T WITH RETROFLEX HOOK
	"\u0288": "T",  # LATIN SMALL LETTER T WITH RETROFLEX HOOK
	"\u01b2": "V",  # LATIN CAPITAL LETTER V WITH HOOK
	"\u028b": "V",  # LATIN SMALL LETTER V WITH HOOK
	"\u01b3": "Y",  # LATIN CAPITAL LETTER Y WITH HOOK
	"\u01b4": "Y",  # LATIN SMALL LETTER Y WITH HOOK
	"\u01b5": "Z",  # LATIN CAPITAL LETTER Z WITH STROKE
	"\u01b6": "Z",  # LATIN SMALL LETTER Z WITH STROKE
}

_GERMAN_UMLAUT_MAP: dict[str, str] = {
	"\u00c4": "AE",
	"\u00e4": "AE",
	"\u00d6": "OE",
	"\u00f6": "OE",
	"\u00dc": "UE",
	"\u00fc": "UE",
}

_NORDIC_RING_MAP: dict[str, str] = {
	"\u00c5": "AA",
	"\u00e5": "AA",
}

# ICAO Doc 9303 Part 3 Section 6.2 Table B: universal Cyrillic to basic Latin mappings.
_CYRILLIC_MAP: dict[str, str] = {
	"\u0410": "A",  # CYRILLIC CAPITAL LETTER A
	"\u0411": "B",  # CYRILLIC CAPITAL LETTER BE
	"\u0412": "V",  # CYRILLIC CAPITAL LETTER VE
	"\u0413": "G",  # CYRILLIC CAPITAL LETTER GHE
	"\u0490": "G",  # CYRILLIC CAPITAL LETTER GHE WITH UPTURN
	"\u0403": "GJ",  # CYRILLIC CAPITAL LETTER GJE
	"\u0414": "D",  # CYRILLIC CAPITAL LETTER DE
	"\u0402": "DJ",  # CYRILLIC CAPITAL LETTER DJE
	"\u0415": "E",  # CYRILLIC CAPITAL LETTER IE
	"\u0401": "E",  # CYRILLIC CAPITAL LETTER IO
	"\u0416": "ZH",  # CYRILLIC CAPITAL LETTER ZHE
	"\u0417": "Z",  # CYRILLIC CAPITAL LETTER ZE
	"\u0405": "DZ",  # CYRILLIC CAPITAL LETTER DZE
	"\u0418": "I",  # CYRILLIC CAPITAL LETTER I
	"\u0406": "I",  # CYRILLIC CAPITAL LETTER BYELORUSSIAN-UKRAINIAN I
	"\u0419": "I",  # CYRILLIC CAPITAL LETTER SHORT I
	"\u0408": "J",  # CYRILLIC CAPITAL LETTER JE
	"\u041a": "K",  # CYRILLIC CAPITAL LETTER KA
	"\u040c": "KJ",  # CYRILLIC CAPITAL LETTER KJE
	"\u041b": "L",  # CYRILLIC CAPITAL LETTER EL
	"\u0409": "LJ",  # CYRILLIC CAPITAL LETTER LJE
	"\u041c": "M",  # CYRILLIC CAPITAL LETTER EM
	"\u041d": "N",  # CYRILLIC CAPITAL LETTER EN
	"\u040a": "NJ",  # CYRILLIC CAPITAL LETTER NJE
	"\u041e": "O",  # CYRILLIC CAPITAL LETTER O
	"\u041f": "P",  # CYRILLIC CAPITAL LETTER PE
	"\u0420": "R",  # CYRILLIC CAPITAL LETTER ER
	"\u0421": "S",  # CYRILLIC CAPITAL LETTER ES
	"\u0422": "T",  # CYRILLIC CAPITAL LETTER TE
	"\u040b": "C",  # CYRILLIC CAPITAL LETTER TSHE
	"\u0423": "U",  # CYRILLIC CAPITAL LETTER U
	"\u040e": "U",  # CYRILLIC CAPITAL LETTER SHORT U
	"\u0424": "F",  # CYRILLIC CAPITAL LETTER EF
	"\u0425": "KH",  # CYRILLIC CAPITAL LETTER HA
	"\u0426": "TS",  # CYRILLIC CAPITAL LETTER TSE
	"\u0427": "CH",  # CYRILLIC CAPITAL LETTER CHE
	"\u040f": "DZ",  # CYRILLIC CAPITAL LETTER DZHE
	"\u0428": "SH",  # CYRILLIC CAPITAL LETTER SHA
	"\u0429": "SHCH",  # CYRILLIC CAPITAL LETTER SHCHA
	"\u042a": "IE",  # CYRILLIC CAPITAL LETTER HARD SIGN
	"\u042b": "Y",  # CYRILLIC CAPITAL LETTER YERU
	"\u042c": "",  # CYRILLIC CAPITAL LETTER SOFT SIGN (omitted in MRZ)
	"\u042d": "E",  # CYRILLIC CAPITAL LETTER E
	"\u042e": "IU",  # CYRILLIC CAPITAL LETTER YU
	"\u042f": "IA",  # CYRILLIC CAPITAL LETTER YA
	"\u04d8": "A",  # CYRILLIC CAPITAL LETTER SCHWA
	"\u0492": "GH",  # CYRILLIC CAPITAL LETTER GHE WITH STROKE
	"\u049a": "Q",  # CYRILLIC CAPITAL LETTER KA WITH DESCENDER
	"\u04a2": "NG",  # CYRILLIC CAPITAL LETTER EN WITH DESCENDER
	"\u04e8": "O",  # CYRILLIC CAPITAL LETTER BARRED O
	"\u04b0": "U",  # CYRILLIC CAPITAL LETTER STRAIGHT U WITH STROKE
	"\u04ae": "U",  # CYRILLIC CAPITAL LETTER STRAIGHT U
	"\u04ba": "H",  # CYRILLIC CAPITAL LETTER SHHA
	"\u0496": "ZH",  # CYRILLIC CAPITAL LETTER ZHE WITH DESCENDER
	"\u04aa": "S",  # CYRILLIC CAPITAL LETTER ES WITH DESCENDER
	"\u0498": "Z",  # CYRILLIC CAPITAL LETTER ZE WITH DESCENDER
	"\u0462": "E",  # CYRILLIC CAPITAL LETTER YAT
	"\u0472": "F",  # CYRILLIC CAPITAL LETTER FITA
	"\u0474": "I",  # CYRILLIC CAPITAL LETTER IZHITSA
	"\u0494": "GH",  # CYRILLIC CAPITAL LETTER GHE WITH MIDDLE HOOK
	"\u049c": "K",  # CYRILLIC CAPITAL LETTER KA WITH VERTICAL STROKE
	"\u04a0": "K",  # CYRILLIC CAPITAL LETTER BASHKIR KA
	"\u04a4": "NG",  # CYRILLIC CAPITAL LETTER LIGATURE EN GHE
	"\u04ac": "T",  # CYRILLIC CAPITAL LETTER TE WITH DESCENDER
	"\u04b2": "H",  # CYRILLIC CAPITAL LETTER HA WITH DESCENDER (Tajik)
	"\u04b4": "TS",  # CYRILLIC CAPITAL LETTER LIGATURE TE TSE
	"\u04b6": "J",  # CYRILLIC CAPITAL LETTER CHE WITH DESCENDER (Tajik)
	"\u04b8": "CH",  # CYRILLIC CAPITAL LETTER CHE WITH VERTICAL STROKE
}

# ELOT 743 / ISO 843 Type 1 Greek travel document transliteration used with ICAO Doc 9303 MRZs.
_GREEK_SINGLE_MAP: dict[str, str] = {
	"\u0391": "A",  # GREEK CAPITAL LETTER ALPHA
	"\u0392": "V",  # GREEK CAPITAL LETTER BETA
	"\u0393": "G",  # GREEK CAPITAL LETTER GAMMA
	"\u0394": "D",  # GREEK CAPITAL LETTER DELTA
	"\u0395": "E",  # GREEK CAPITAL LETTER EPSILON
	"\u0396": "Z",  # GREEK CAPITAL LETTER ZETA
	"\u0397": "I",  # GREEK CAPITAL LETTER ETA
	"\u0398": "TH",  # GREEK CAPITAL LETTER THETA
	"\u0399": "I",  # GREEK CAPITAL LETTER IOTA
	"\u039a": "K",  # GREEK CAPITAL LETTER KAPPA
	"\u039b": "L",  # GREEK CAPITAL LETTER LAMDA
	"\u039c": "M",  # GREEK CAPITAL LETTER MU
	"\u039d": "N",  # GREEK CAPITAL LETTER NU
	"\u039e": "X",  # GREEK CAPITAL LETTER XI
	"\u039f": "O",  # GREEK CAPITAL LETTER OMICRON
	"\u03a0": "P",  # GREEK CAPITAL LETTER PI
	"\u03a1": "R",  # GREEK CAPITAL LETTER RHO
	"\u03a3": "S",  # GREEK CAPITAL LETTER SIGMA
	"\u03a4": "T",  # GREEK CAPITAL LETTER TAU
	"\u03a5": "Y",  # GREEK CAPITAL LETTER UPSILON
	"\u03a6": "F",  # GREEK CAPITAL LETTER PHI
	"\u03a7": "CH",  # GREEK CAPITAL LETTER CHI
	"\u03a8": "PS",  # GREEK CAPITAL LETTER PSI
	"\u03a9": "O",  # GREEK CAPITAL LETTER OMEGA
}

_GREEK_VOICED_FOLLOWERS = frozenset(
	{
		"\u0391",  # ALPHA
		"\u0395",  # EPSILON
		"\u0397",  # ETA
		"\u0399",  # IOTA
		"\u039f",  # OMICRON
		"\u03a5",  # UPSILON
		"\u03a9",  # OMEGA
		"\u0392",  # BETA
		"\u0393",  # GAMMA
		"\u0394",  # DELTA
		"\u0396",  # ZETA
		"\u039b",  # LAMDA
		"\u039c",  # MU
		"\u039d",  # NU
		"\u03a1",  # RHO
	}
)

_GREEK_GAMMA_DIGRAPHS: dict[str, str] = {
	"\u0393": "NG",  # GAMMA + GAMMA
	"\u039e": "NX",  # GAMMA + XI
	"\u03a7": "NCH",  # GAMMA + CHI
}

_GREEK_DIPHTHONG_PREFIXES: dict[str, str] = {
	"\u0391": "A",  # ALPHA + UPSILON
	"\u0395": "E",  # EPSILON + UPSILON
	"\u0397": "I",  # ETA + UPSILON
}

_GREEK_ACCENTS = frozenset({"\u0300", "\u0301", "\u0342"})
_COMBINING_DIAERESIS = "\u0308"
_ARABIC_TATWEEL = "\u0640"
_HEBREW_PUNCTUATION_MARKS = frozenset({"\u05f3", "\u05f4"})


class NameMatchError(ValueError):
	"""Raised when a name or variation dictionary configuration is invalid."""


class UnsupportedScriptError(NameMatchError):
	"""Raised when a name contains a script outside built-in and provider-backed scripts."""

	def __init__(self, script: str) -> None:
		super().__init__(f"Unsupported name script: {script!r}.")
		self.script = script


class MissingTransliterationProviderError(LookupError):
	"""Raised when Arabic, Hebrew or Chinese text is given without a configured provider."""

	def __init__(self, script: str) -> None:
		super().__init__(f"No transliteration provider is configured for script {script!r}.")
		self.script = script


@runtime_checkable
class NameMatchKey(Protocol):
	"""SDK contract for ICAO Doc 9303 MRZ formatting and cross-script person name search keys."""

	def mrz(self, name: str) -> str:
		"""Convert `name` to uppercase ICAO Doc 9303 MRZ format (`A-Z` and `<`)."""

	def key(self, name: str) -> str:
		"""Compute the canonical cross-script and dictionary-normalized search key of `name`."""

	def phonetic_key(self, name: str) -> str:
		"""Compute the cross-script phonetic index key of `name`."""

	def matches(self, first_name: str, second_name: str) -> bool:
		"""Return True when `first_name` and `second_name` resolve to the same non-empty key."""


@runtime_checkable
class NameVariationDictionary(Protocol):
	"""Tenant dictionary resolving equivalent name spellings to one canonical token tuple."""

	def canonicalize(self, tokens: tuple[str, ...]) -> tuple[str, ...]: ...


@runtime_checkable
class ScriptTransliterationProvider(Protocol):
	"""Pluggable provider for Arabic, Hebrew and Chinese name transliteration."""

	def transliterate(self, text: str, script: str) -> str | None: ...


def _base_locale(locale: str | None) -> str:
	if not isinstance(locale, str) or not locale.strip():
		return ""
	return locale.strip().replace("_", "-").split("-", 1)[0].lower()


def _clean_name_input(raw_name: object) -> str:
	if not isinstance(raw_name, str):
		raise TypeError("The name must be text.")
	if len(raw_name) > MAX_NAME_LENGTH:
		raise NameMatchError("The name exceeds the maximum supported length.")
	normalized = unicodedata.normalize("NFC", raw_name)
	cleaned_chars: list[str] = []
	for character in normalized:
		if character == _ARABIC_TATWEEL or ord(character) in _IGNORABLE_CODES:
			continue
		if unicodedata.category(character) == "Cc" and not character.isspace():
			raise NameMatchError("The name contains unsupported control characters.")
		cleaned_chars.append(character)
	return "".join(cleaned_chars)


def _split_raw_tokens(cleaned: str) -> list[str]:
	tokens: list[str] = []
	current: list[str] = []
	has_letter = False
	for character in cleaned:
		category = unicodedata.category(character)
		if character.isspace() or character in _SEPARATOR_CHARACTERS or category == "Pd":
			if current and has_letter:
				tokens.append("".join(current))
			current = []
			has_letter = False
			continue
		if character in _OMITTED_APOSTROPHES:
			continue
		if character in _HEBREW_PUNCTUATION_MARKS:
			if has_letter:
				current.append(character)
			continue
		if category == "Lm" and unicodedata.name(character, "").startswith("MODIFIER LETTER"):
			continue
		if category[0] == "L":
			current.append(character)
			has_letter = True
			continue
		if category[0] == "M":
			current.append(character)
			continue
		# Other punctuation, symbols or digits are omitted per ICAO Doc 9303 name field rules.
	if current and has_letter:
		tokens.append("".join(current))
	return tokens


def _classify_letter_script(character: str) -> str:
	if character in _HEBREW_PUNCTUATION_MARKS:
		return SCRIPT_HEBREW
	unicode_name = unicodedata.name(character, "")
	if unicode_name.startswith("LATIN"):
		return SCRIPT_LATIN
	if unicode_name.startswith("CYRILLIC"):
		return SCRIPT_CYRILLIC
	if unicode_name.startswith("GREEK"):
		return SCRIPT_GREEK
	if unicode_name.startswith("ARABIC"):
		return SCRIPT_ARABIC
	if unicode_name.startswith("HEBREW"):
		return SCRIPT_HEBREW
	if unicode_name.startswith(
		(
			"CJK UNIFIED IDEOGRAPH",
			"CJK COMPATIBILITY IDEOGRAPH",
			"IDEOGRAPHIC ITERATION MARK",
			"IDEOGRAPHIC NUMBER ZERO",
		)
	):
		return SCRIPT_CHINESE
	script_prefix = unicode_name.split(" ", 1)[0].lower() if unicode_name else "unknown"
	raise UnsupportedScriptError(script_prefix)


def _script_runs(token: str) -> list[tuple[str, str]]:
	runs: list[tuple[str, list[str]]] = []
	pending_marks: list[str] = []
	for character in token:
		category = unicodedata.category(character)
		if category.startswith("M"):
			if runs:
				runs[-1][1].append(character)
			else:
				pending_marks.append(character)
			continue
		script = _classify_letter_script(character)
		if runs and runs[-1][0] == script:
			runs[-1][1].append(character)
		else:
			initial = [*pending_marks, character] if pending_marks else [character]
			pending_marks = []
			runs.append((script, initial))
	return [(script, "".join(chars)) for script, chars in runs]


def _transliterate_latin_run(text: str, base_lang: str) -> str:
	pieces: list[str] = []
	for character in text:
		if base_lang == "de" and character in _GERMAN_UMLAUT_MAP:
			pieces.append(_GERMAN_UMLAUT_MAP[character])
			continue
		if base_lang in {"da", "nb", "nn", "no"} and character in _NORDIC_RING_MAP:
			pieces.append(_NORDIC_RING_MAP[character])
			continue
		if character in _LATIN_FIXED_MAP:
			pieces.append(_LATIN_FIXED_MAP[character])
			continue
		decomposed = unicodedata.normalize("NFKD", character)
		for subchar in decomposed:
			if unicodedata.combining(subchar):
				continue
			if subchar in _LATIN_FIXED_MAP:
				pieces.append(_LATIN_FIXED_MAP[subchar])
			else:
				upper_char = subchar.upper()
				if "A" <= upper_char <= "Z":
					pieces.append(upper_char)
	return "".join(pieces)


def _transliterate_cyrillic_run(text: str, base_lang: str) -> str:
	composed = unicodedata.normalize("NFC", text)
	letters = [ch for ch in composed if not unicodedata.combining(ch)]
	pieces: list[str] = []
	for index, character in enumerate(letters):
		upper_char = character.upper()
		at_word_start = index == 0
		if upper_char == "\u0404":  # UKRAINIAN IE
			pieces.append("YE" if at_word_start else "IE")
			continue
		if upper_char == "\u0407":  # UKRAINIAN YI
			pieces.append("YI" if at_word_start else "I")
			continue
		if base_lang == "uk":
			if upper_char == "\u0418":
				pieces.append("Y")
				continue
			if upper_char == "\u0413":
				pieces.append("GH" if index > 0 and letters[index - 1].upper() == "\u0417" else "H")
				continue
			if upper_char == "\u0419" and at_word_start:
				pieces.append("Y")
				continue
			if upper_char == "\u042e" and at_word_start:
				pieces.append("YU")
				continue
			if upper_char == "\u042f" and at_word_start:
				pieces.append("YA")
				continue
		mapped = _CYRILLIC_MAP.get(upper_char)
		if mapped is not None:
			pieces.append(mapped)
			continue
		# Strip any residual Cyrillic diacritic and retry the base letter.
		base_char = unicodedata.normalize("NFD", upper_char)[0]
		mapped_base = _CYRILLIC_MAP.get(base_char)
		if mapped_base is not None:
			pieces.append(mapped_base)
			continue
		raise UnsupportedScriptError(SCRIPT_CYRILLIC)
	return "".join(pieces)


def _transliterate_greek_run(text: str) -> str:
	# Group each Greek base letter with its combining marks so accents and diaereses stay visible.
	clusters: list[tuple[str, bool, bool]] = []
	for character in unicodedata.normalize("NFD", text):
		if unicodedata.combining(character):
			if clusters:
				base_char, has_accent, has_diaeresis = clusters[-1]
				clusters[-1] = (
					base_char,
					has_accent or (character in _GREEK_ACCENTS),
					has_diaeresis or (character == _COMBINING_DIAERESIS),
				)
			continue
		upper_base = "\u03a3" if character in ("\u03c2", "\u03c3") else character.upper()
		clusters.append((upper_base, False, False))

	pieces: list[str] = []
	count = len(clusters)
	index = 0
	while index < count:
		base_char, has_accent, _has_diaeresis = clusters[index]
		if index + 1 < count:
			next_base, _next_accent, next_diaeresis = clusters[index + 1]
			if base_char == "\u039f" and not has_accent and next_base == "\u03a5" and not next_diaeresis:
				pieces.append("OU")
				index += 2
				continue
			if (
				base_char in _GREEK_DIPHTHONG_PREFIXES
				and not has_accent
				and next_base == "\u03a5"
				and not next_diaeresis
			):
				prefix = _GREEK_DIPHTHONG_PREFIXES[base_char]
				follower = clusters[index + 2][0] if index + 2 < count else ""
				pieces.append(prefix + ("V" if follower in _GREEK_VOICED_FOLLOWERS else "F"))
				index += 2
				continue
			if base_char == "\u0393" and next_base in _GREEK_GAMMA_DIGRAPHS:
				pieces.append(_GREEK_GAMMA_DIGRAPHS[next_base])
				index += 2
				continue
			if base_char == "\u039c" and next_base == "\u03a0" and (index == 0 or index + 2 == count):
				pieces.append("B")
				index += 2
				continue

		mapped = _GREEK_SINGLE_MAP.get(base_char)
		if mapped is None:
			raise UnsupportedScriptError(SCRIPT_GREEK)
		pieces.append(mapped)
		index += 1
	return "".join(pieces)


def _transliterate_builtin_only(raw_name: str, *, locale: str | None = None) -> tuple[str, ...]:
	base_lang = _base_locale(locale)
	cleaned = _clean_name_input(raw_name)
	output_tokens: list[str] = []
	for raw_token in _split_raw_tokens(cleaned):
		token_parts: list[str] = []
		for script, span_text in _script_runs(raw_token):
			if script == SCRIPT_LATIN:
				token_parts.append(_transliterate_latin_run(span_text, base_lang))
			elif script == SCRIPT_CYRILLIC:
				token_parts.append(_transliterate_cyrillic_run(span_text, base_lang))
			elif script == SCRIPT_GREEK:
				token_parts.append(_transliterate_greek_run(span_text))
			else:
				raise MissingTransliterationProviderError(script)
		joined = "".join(token_parts)
		if joined:
			output_tokens.append(joined)
	return tuple(output_tokens)


def _transliterate_tokens(
	raw_name: str,
	*,
	provider: ScriptTransliterationProvider | None,
	locale: str | None = None,
) -> tuple[str, ...]:
	base_lang = _base_locale(locale)
	cleaned = _clean_name_input(raw_name)
	output_tokens: list[str] = []
	for raw_token in _split_raw_tokens(cleaned):
		runs = _script_runs(raw_token)
		if not runs:
			continue
		# A token may expand into multiple tokens when a provider transliterates Chinese ideographs.
		expanded_parts: list[list[str]] = [[]]
		for script, span_text in runs:
			if script == SCRIPT_LATIN:
				expanded_parts[-1].append(_transliterate_latin_run(span_text, base_lang))
			elif script == SCRIPT_CYRILLIC:
				expanded_parts[-1].append(_transliterate_cyrillic_run(span_text, base_lang))
			elif script == SCRIPT_GREEK:
				expanded_parts[-1].append(_transliterate_greek_run(span_text))
			elif script in PROVIDER_SCRIPTS:
				if provider is None:
					raise MissingTransliterationProviderError(script)
				provider_reply = provider.transliterate(span_text, script)
				if not isinstance(provider_reply, str) or not provider_reply.strip():
					raise MissingTransliterationProviderError(script)
				try:
					subtokens = _transliterate_builtin_only(provider_reply, locale=locale)
				except MissingTransliterationProviderError as exc:
					raise NameMatchError(
						f"Transliteration provider for {script!r} must return Latin, Cyrillic or Greek text."
					) from exc
				if not subtokens:
					raise MissingTransliterationProviderError(script)
				expanded_parts[-1].append(subtokens[0])
				for extra_subtoken in subtokens[1:]:
					expanded_parts.append([extra_subtoken])
			else:
				raise UnsupportedScriptError(script)
		for segment in expanded_parts:
			built = "".join(segment)
			if built:
				output_tokens.append(built)
	return tuple(output_tokens)


class _EquivalenceDisjointSet:
	"""Disjoint-set table keeping a stable canonical token tuple per equivalence class."""

	def __init__(self) -> None:
		self._parent: dict[tuple[str, ...], tuple[str, ...]] = {}
		self._preferred: set[tuple[str, ...]] = set()
		self.max_phrase_length: int = 1

	def has_phrase(self, phrase: tuple[str, ...]) -> bool:
		return phrase in self._parent

	def ensure(self, phrase: tuple[str, ...], *, preferred: bool = False) -> None:
		if len(phrase) > self.max_phrase_length:
			self.max_phrase_length = len(phrase)
		if phrase not in self._parent:
			self._parent[phrase] = phrase
		if preferred:
			root = self.find(phrase)
			if root != phrase and root not in self._preferred:
				self._parent[root] = phrase
				self._parent[phrase] = phrase
			self._preferred.add(phrase)

	def find(self, phrase: tuple[str, ...]) -> tuple[str, ...]:
		parent = self._parent.get(phrase)
		if parent is None:
			return phrase
		if parent != phrase:
			self._parent[phrase] = self.find(parent)
		return self._parent[phrase]

	def union(self, canonical_phrase: tuple[str, ...], variant_phrase: tuple[str, ...]) -> None:
		self.ensure(canonical_phrase)
		self.ensure(variant_phrase)
		first_root = self.find(canonical_phrase)
		second_root = self.find(variant_phrase)
		if first_root == second_root:
			return
		if second_root in self._preferred and first_root not in self._preferred:
			self._parent[first_root] = second_root
		else:
			self._parent[second_root] = first_root


def _build_equivalence_set(
	raw_variations: Any,
	normalizer: Callable[[str], tuple[str, ...]],
) -> _EquivalenceDisjointSet:
	disjoint = _EquivalenceDisjointSet()
	if raw_variations is None:
		return disjoint

	entry_count = 0

	def _norm_entry(raw_entry: Any) -> tuple[str, ...]:
		nonlocal entry_count
		if not isinstance(raw_entry, str) or not raw_entry.strip():
			raise NameMatchError("Name variation dictionary entries must be non-empty strings.")
		entry_count += 1
		if entry_count > MAX_VARIATION_ENTRIES:
			raise NameMatchError("Name variation dictionary exceeds the maximum allowed entries.")
		normalized = normalizer(raw_entry)
		if not normalized:
			raise NameMatchError("Name variation dictionary entry contains no letters.")
		return normalized

	if isinstance(raw_variations, Mapping):
		for canonical_raw, variants_raw in raw_variations.items():
			left_tokens = _norm_entry(canonical_raw)
			if isinstance(variants_raw, str):
				# Pairwise {"Mohammed": "Muhammad"} treats the target spelling as canonical.
				target_tokens = _norm_entry(variants_raw)
				disjoint.ensure(target_tokens, preferred=True)
				disjoint.union(target_tokens, left_tokens)
			elif isinstance(variants_raw, Sequence):
				disjoint.ensure(left_tokens, preferred=True)
				for variant_entry in variants_raw:
					variant_tokens = _norm_entry(variant_entry)
					disjoint.union(left_tokens, variant_tokens)
			else:
				raise NameMatchError(
					"Name variation dictionary mapping targets must be a string or sequence of strings."
				)
		return disjoint

	if isinstance(raw_variations, Sequence) and not isinstance(raw_variations, (str, bytes, bytearray)):
		for group in raw_variations:
			if not isinstance(group, Sequence) or isinstance(group, (str, bytes, bytearray)):
				raise NameMatchError("Name variation dictionary groups must be sequences of strings.")
			normalized_group = [_norm_entry(member) for member in group]
			if not normalized_group:
				raise NameMatchError("Name variation dictionary groups must not be empty.")
			anchor = normalized_group[0]
			disjoint.ensure(anchor)
			for member_tokens in normalized_group[1:]:
				disjoint.union(anchor, member_tokens)
		return disjoint

	raise NameMatchError("Name variation dictionary must be a mapping or a sequence of groups.")


class StaticNameVariationDictionary:
	"""In-memory name variation dictionary built from an explicit mapping or group list."""

	def __init__(
		self,
		variations: Mapping[str, str | Sequence[str]] | Sequence[Sequence[str]] | None = None,
		*,
		token_normalizer: Callable[[str], tuple[str, ...]] | None = None,
	) -> None:
		if token_normalizer is not None and not callable(token_normalizer):
			raise TypeError("StaticNameVariationDictionary token_normalizer must be callable.")
		normalizer = _transliterate_builtin_only if token_normalizer is None else token_normalizer
		self._disjoint = _build_equivalence_set(variations, normalizer)

	def canonicalize(self, tokens: tuple[str, ...]) -> tuple[str, ...]:
		if not tokens:
			return ()
		whole_phrase = self._disjoint.find(tokens)
		if whole_phrase != tokens:
			return whole_phrase
		expanded: list[str] = []
		total_tokens = len(tokens)
		max_span = self._disjoint.max_phrase_length
		cursor = 0
		while cursor < total_tokens:
			matched_span = 0
			upper_span = min(max_span, total_tokens - cursor)
			for span_length in range(upper_span, 0, -1):
				candidate = tokens[cursor : cursor + span_length]
				if self._disjoint.has_phrase(candidate):
					expanded.extend(self._disjoint.find(candidate))
					matched_span = span_length
					break
			if matched_span:
				cursor += matched_span
			else:
				expanded.append(tokens[cursor])
				cursor += 1
		rebuilt = tuple(expanded)
		return self._disjoint.find(rebuilt)


def _active_site_conf() -> Any:
	import frappe

	site_conf = getattr(frappe, "conf", None)
	if hasattr(site_conf, "get"):
		return site_conf
	local_ctx = getattr(frappe, "local", None)
	local_conf = getattr(local_ctx, "conf", None)
	return local_conf if hasattr(local_conf, "get") else None


class SiteNameVariationDictionary:
	"""Read the tenant's name variation dictionary from the active site's `name_variation_dictionary`."""

	def __init__(
		self,
		config_reader: Callable[[], Any] | None = None,
		*,
		token_normalizer: Callable[[str], tuple[str, ...]] | None = None,
	) -> None:
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteNameVariationDictionary config_reader must be callable.")
		if token_normalizer is not None and not callable(token_normalizer):
			raise TypeError("SiteNameVariationDictionary token_normalizer must be callable.")
		self._config_reader = config_reader
		self._normalizer = _transliterate_builtin_only if token_normalizer is None else token_normalizer

	def _read_raw_variations(self) -> Any:
		if self._config_reader is not None:
			raw_setting = self._config_reader()
		else:
			site_conf = _active_site_conf()
			raw_setting = (
				site_conf.get(VARIATION_DICTIONARY_SETTING) if site_conf is not None else None
			)
			if raw_setting is None:
				import frappe

				database = getattr(frappe, "db", None)
				if database is not None and callable(getattr(database, "get_default", None)):
					raw_setting = database.get_default(VARIATION_DICTIONARY_SETTING)
		if isinstance(raw_setting, str):
			stripped = raw_setting.strip()
			if not stripped:
				return None
			try:
				return json.loads(stripped)
			except json.JSONDecodeError as exc:
				raise NameMatchError(
					"Name variation dictionary JSON setting could not be parsed."
				) from exc
		return raw_setting

	def canonicalize(self, tokens: tuple[str, ...]) -> tuple[str, ...]:
		if not tokens:
			return ()
		raw_variations = self._read_raw_variations()
		if raw_variations is None:
			return tokens
		return StaticNameVariationDictionary(
			raw_variations,
			token_normalizer=self._normalizer,
		).canonicalize(tokens)


class SiteScriptTransliterationProvider:
	"""Resolve the active site's allow-listed provider for Arabic, Hebrew and Chinese scripts."""

	def __init__(
		self,
		config_reader: Callable[[], Any] | None = None,
		hooks_reader: Callable[[str], Sequence[str]] | None = None,
		attr_loader: Callable[[str], Any] | None = None,
	) -> None:
		if config_reader is not None and not callable(config_reader):
			raise TypeError("SiteScriptTransliterationProvider config_reader must be callable.")
		if hooks_reader is not None and not callable(hooks_reader):
			raise TypeError("SiteScriptTransliterationProvider hooks_reader must be callable.")
		if attr_loader is not None and not callable(attr_loader):
			raise TypeError("SiteScriptTransliterationProvider attr_loader must be callable.")
		self._config_reader = config_reader
		self._hooks_reader = hooks_reader
		self._attr_loader = attr_loader

	def _configured_setting(self) -> Any:
		if self._config_reader is not None:
			return self._config_reader()
		site_conf = _active_site_conf()
		return site_conf.get(TRANSLITERATION_PROVIDER_SETTING) if site_conf is not None else None

	def _allowed_paths(self) -> frozenset[str]:
		if self._hooks_reader is not None:
			declared = self._hooks_reader(TRANSLITERATION_PROVIDER_HOOK) or ()
		else:
			import frappe

			get_hooks = getattr(frappe, "get_hooks", None)
			declared = (get_hooks(TRANSLITERATION_PROVIDER_HOOK) or ()) if callable(get_hooks) else ()
		return frozenset(path for path in declared if isinstance(path, str) and path.strip())

	def _load_provider(self, dotted_path: str, script: str) -> ScriptTransliterationProvider:
		if not isinstance(dotted_path, str) or not dotted_path.strip():
			raise MissingTransliterationProviderError(script)
		cleaned_path = dotted_path.strip()
		if cleaned_path not in self._allowed_paths():
			raise MissingTransliterationProviderError(script)
		if self._attr_loader is not None:
			loaded = self._attr_loader(cleaned_path)
		else:
			import frappe

			loaded = frappe.get_attr(cleaned_path)
		candidate = loaded() if isinstance(loaded, type) else loaded
		if not callable(getattr(candidate, "transliterate", None)):
			raise MissingTransliterationProviderError(script)
		return candidate

	def transliterate(self, text: str, script: str) -> str | None:
		if script not in PROVIDER_SCRIPTS:
			raise UnsupportedScriptError(script)
		setting = self._configured_setting()
		if isinstance(setting, str):
			dotted_path = setting
		elif isinstance(setting, Mapping):
			dotted_path = setting.get(script)
		else:
			raise MissingTransliterationProviderError(script)
		provider = self._load_provider(dotted_path, script)
		return provider.transliterate(text, script)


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
