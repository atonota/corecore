# SPDX-License-Identifier: MIT
"""Look-alike text checks of UTS #39, Unicode Security Mechanisms (CC-P256).

`skeleton(text)` brings texts that look the same to the same key. "paypal" written with the
Cyrillic small a (U+0430) and "paypal" written with the Latin a have one skeleton. The rule is the
skeleton of UTS #39 section 4: the text is decomposed (NFD), each character is replaced by its
prototype from `confusables.txt`, and the result is decomposed again. The skeleton is a key for
comparison. It is never shown.

`mixed_script_words(text)` gives the words that mix a Latin letter with a Cyrillic or a Greek
letter. "paypal" with U+0430 is such a word. A Cyrillic-only name is not. A Turkish name is not:
the Turkish letters (U+015F s with cedilla, U+0131 dotless i, U+0130 capital I with dot) are Latin.

The data file `data/confusables.txt` is the Unicode 16.0.0 file, the Unicode version of Python
3.14. Its license is Unicode-3.0 (docs/decisions/0033-uts39-confusables.md).
"""

import functools
import re
import unicodedata
from pathlib import Path

CONFUSABLES = Path(__file__).resolve().parent / "data" / "confusables.txt"
UNICODE_VERSION = "16.0.0"
LATIN, CYRILLIC, GREEK = "LATIN", "CYRILLIC", "GREEK"
# A word is a run of letters and combining marks. Digits, spaces and signs separate words.
_WORD = re.compile(r"(?:[^\W\d_]|[\u0300-\u036f])+")


@functools.cache
def _prototypes() -> dict[int, str]:
	"""Each confusable character and its prototype, read once from the Unicode data file."""
	prototypes: dict[int, str] = {}
	with CONFUSABLES.open(encoding="utf-8-sig") as source:
		for line in source:
			fields = line.split("#", 1)[0].split(";")
			if len(fields) < 3:
				continue
			prototype = "".join(chr(int(code, 16)) for code in fields[1].split())
			prototypes[int(fields[0].strip(), 16)] = prototype
	return prototypes


def skeleton(text: str) -> str:
	"""The UTS #39 skeleton: NFD, then every character to its prototype, then NFD again."""
	if not isinstance(text, str):
		raise TypeError("skeleton() needs a text")
	return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).translate(_prototypes()))


def _script(letter: str) -> str:
	return unicodedata.name(letter, "").split(" ", 1)[0]


def mixed_script_words(text: str) -> list[str]:
	"""The words of the text that hold a Latin letter and a Cyrillic or Greek letter.

	The text is first brought to NFKC, so a full-width a (U+FF41) counts as the Latin a.
	"""
	if not isinstance(text, str):
		raise TypeError("mixed_script_words() needs a text")
	words = []
	for match in _WORD.finditer(unicodedata.normalize("NFKC", text)):
		scripts = {_script(letter) for letter in match.group() if letter.isalpha()}
		if LATIN in scripts and scripts & {CYRILLIC, GREEK}:
			words.append(match.group())
	return words
