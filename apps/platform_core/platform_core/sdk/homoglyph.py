# SPDX-License-Identifier: MIT
"""Look-alike text checks of UTS #39, Unicode Security Mechanisms (CC-P256).

`skeleton(text)` brings texts that look the same to the same key. "paypal" written with the
Cyrillic small a (U+0430) and "paypal" written with the Latin a have one skeleton. The rule is the
skeleton of UTS #39 section 4: the text is decomposed (NFD), the Default_Ignorable_Code_Point
characters are removed, each character is replaced by its prototype from `confusables.txt`, and
the result is decomposed again. The skeleton is a key for
comparison. It is never shown.

`mixed_script_words(text)` gives the words that mix a Latin letter with a Cyrillic or a Greek
letter. "paypal" with U+0430 is such a word. A Cyrillic-only name is not. A Turkish name is not:
the Turkish letters (U+015F s with cedilla, U+0131 dotless i, U+0130 capital I with dot) are Latin.
A word is a run of letters and combining marks, so an accent does not split a word. The script of a
letter is the first word of its Unicode name. This is a heuristic for the Latin, Cyrillic and Greek
letters that names use.

`invisible_characters(text)` gives the Default_Ignorable_Code_Point characters of the text, such as
the zero-width joiner U+200D. They show nothing, so a name must not carry them: an invisible
character would split "Ali" written with a Cyrillic capital A into two clean words.

The data file `data/confusables.txt` is the Unicode 16.0.0 file, the Unicode version of Python
3.14. Its license is Unicode-3.0 (docs/decisions/0033-uts39-confusables.md).
"""

import functools
import unicodedata
from pathlib import Path

CONFUSABLES = Path(__file__).resolve().parent / "data" / "confusables.txt"
UNICODE_VERSION = "16.0.0"
LATIN, CYRILLIC, GREEK = "LATIN", "CYRILLIC", "GREEK"
# Default_Ignorable_Code_Point of DerivedCoreProperties.txt 16.0.0. Python does not expose it.
DEFAULT_IGNORABLE = (
	(0x00AD, 0x00AD),
	(0x034F, 0x034F),
	(0x061C, 0x061C),
	(0x115F, 0x1160),
	(0x17B4, 0x17B5),
	(0x180B, 0x180F),
	(0x200B, 0x200F),
	(0x202A, 0x202E),
	(0x2060, 0x206F),
	(0x3164, 0x3164),
	(0xFE00, 0xFE0F),
	(0xFEFF, 0xFEFF),
	(0xFFA0, 0xFFA0),
	(0xFFF0, 0xFFF8),
	(0x1BCA0, 0x1BCA3),
	(0x1D173, 0x1D17A),
	(0xE0000, 0xE0FFF),
)


_IGNORABLE_CODES = frozenset(code for first, last in DEFAULT_IGNORABLE for code in range(first, last + 1))


def _ignorable(character: str) -> bool:
	return ord(character) in _IGNORABLE_CODES


@functools.cache
def _prototypes() -> dict[int, str | None]:
	"""Each confusable character and its prototype, read once from the Unicode data file.

	A Default_Ignorable_Code_Point character maps to None, so `str.translate` removes it.
	"""
	prototypes: dict[int, str | None] = {}
	with CONFUSABLES.open(encoding="utf-8-sig") as source:
		for line in source:
			fields = line.split("#", 1)[0].split(";")
			if len(fields) < 3:
				continue
			prototype = "".join(chr(int(code, 16)) for code in fields[1].split())
			prototypes[int(fields[0].strip(), 16)] = prototype
	prototypes.update(dict.fromkeys(_IGNORABLE_CODES))
	return prototypes


def skeleton(text: str) -> str:
	"""The UTS #39 skeleton: NFD, then every character to its prototype, then NFD again."""
	if not isinstance(text, str):
		raise TypeError("skeleton() needs a text")
	# One pass removes the ignorable characters (step 2) and maps the rest to prototypes (step 3).
	return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).translate(_prototypes()))


def invisible_characters(text: str) -> list[str]:
	"""The Default_Ignorable_Code_Point characters of the text, in their order."""
	if not isinstance(text, str):
		raise TypeError("invisible_characters() needs a text")
	return [character for character in text if _ignorable(character)]


def _script(letter: str) -> str:
	return unicodedata.name(letter, "").split(" ", 1)[0]


def mixed_script_words(text: str) -> list[str]:
	"""The words of the text that hold a Latin letter and a Cyrillic or Greek letter.

	The text is first brought to NFKC, so a full-width a (U+FF41) counts as the Latin a.
	An invisible character inside a word does not split it.
	"""
	if not isinstance(text, str):
		raise TypeError("mixed_script_words() needs a text")
	words = []
	for word in _words(unicodedata.normalize("NFKC", text)):
		scripts = {_script(letter) for letter in word if letter.isalpha()}
		if LATIN in scripts and scripts & {CYRILLIC, GREEK}:
			words.append(word)
	return words


def _words(text: str) -> list[str]:
	"""Runs of letters and combining marks. Invisible characters are dropped and do not split a word."""
	words, current = [], []
	for character in text:
		if _ignorable(character):
			continue
		if unicodedata.category(character)[0] in "LM":
			current.append(character)
		elif current:
			words.append("".join(current))
			current = []
	if current:
		words.append("".join(current))
	return words
