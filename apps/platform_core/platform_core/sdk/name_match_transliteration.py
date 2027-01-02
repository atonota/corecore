# SPDX-License-Identifier: MIT
"""Name matching contracts, errors and ICAO Doc 9303 script transliteration (CC-P283, CC-P501).

This module holds the pure parts of `platform_core.sdk.name_match`: script constants, domain errors,
SDK protocols, input sanitization, script run segmentation, and in-process Latin, Cyrillic and Greek
transliteration tables and rules. It does not touch Frappe.
"""

import unicodedata
from typing import Protocol, runtime_checkable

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
