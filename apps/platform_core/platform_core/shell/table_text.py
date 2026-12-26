# SPDX-License-Identifier: MIT
"""Read the bytes of an old table file and suggest repairs before a preview (CC-P331).

Old systems saved tables in many text encodings. This module does three things with the
Python standard library only:

1. `TextEncodingDetector` picks the encoding of the bytes from a fixed list of candidates.
   When two candidates fit almost equally well, the answer is not certain. The preview then
   shows the candidates so the user can pick one.
2. `MojibakeRepair` finds text that was encoded as UTF-8 twice. For example `Ä°stanbul`
   becomes `İstanbul`.
3. `LanguageTagRepair` turns an old language code into its BCP 47 form. For example `iw`
   becomes `he` and `in` becomes `id`.

Nothing here writes a record. The table preview lists every repair as a suggestion.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from dataclasses import dataclass

# Candidates in the order of preference when two of them give the same text.
ENCODING_CANDIDATES: tuple[str, ...] = (
	"utf-8",
	"windows-1254",
	"iso-8859-9",
	"shift_jis",
	"gb18030",
	"cp1026",
)
ENCODING_LABELS = {
	"utf-8": "UTF-8",
	"windows-1254": "Windows-1254",
	"iso-8859-9": "ISO-8859-9",
	"shift_jis": "Shift-JIS",
	"gb18030": "GB18030",
	"cp1026": "EBCDIC cp1026",
}
# The best candidate must beat the next one by this share of its characters to be certain.
CERTAIN_MARGIN = 0.02
SAMPLE_CHARS = 80
DELIMITERS = ",;\t"
# IBM mainframes end a line with NEL (0x15). Python's cp1026 decodes it as U+0085.
NEXT_LINE = "\x85"
CJK_START = 0x2E80
NO_BREAK_SPACE = "\u00a0"


@dataclass(frozen=True)
class EncodingCandidate:
	"""One encoding that decodes the bytes, with the text it gives."""

	encoding: str
	text: str
	score: float

	def as_dict(self) -> dict:
		sample = self.text.lstrip("﻿")[:SAMPLE_CHARS]
		return {"encoding": self.encoding, "label": ENCODING_LABELS[self.encoding], "sample": sample}


@dataclass(frozen=True)
class DetectedText:
	"""The decoded text and how sure the detector is."""

	text: str
	encoding: str
	certain: bool
	candidates: tuple[EncodingCandidate, ...]

	def as_dict(self) -> dict:
		return {
			"name": self.encoding,
			"label": ENCODING_LABELS[self.encoding],
			"certain": self.certain,
			"candidates": [candidate.as_dict() for candidate in self.candidates],
		}


class UnknownEncodingError(ValueError):
	"""The bytes fit none of the candidates, or the chosen encoding does not fit them."""


class TextEncodingDetector:
	"""Picks the encoding of a table file from `ENCODING_CANDIDATES`."""

	def __init__(self, candidates: tuple[str, ...] = ENCODING_CANDIDATES):
		self.candidates = tuple(candidates)

	def decode(self, content: bytes, encoding: str | None = None) -> DetectedText:
		if encoding:
			return self._decode_chosen(content, encoding)
		if content.startswith(codecs.BOM_UTF8) or not content:
			text = self._decode_or_none(content, "utf-8")
			if text is not None:
				return self._certain(text, "utf-8")
		utf8 = self._decode_or_none(content, "utf-8")
		if utf8 is not None and "utf-8" in self.candidates:
			# Text in an old 8-bit encoding is almost never valid UTF-8 by chance.
			return self._certain(utf8, "utf-8")
		ranked = self._ranked(content)
		if not ranked:
			raise UnknownEncodingError("unknown encoding")
		best = ranked[0]
		certain = len(ranked) == 1 or best.score - ranked[1].score >= CERTAIN_MARGIN
		shown = (best,) if certain else tuple(ranked)
		return DetectedText(best.text, best.encoding, certain, shown)

	def _decode_chosen(self, content: bytes, encoding: str) -> DetectedText:
		name = self.normalize(encoding)
		if name is None:
			raise UnknownEncodingError("unsupported encoding")
		text = self._decode_or_none(content, name)
		if text is None:
			raise UnknownEncodingError("encoding does not fit")
		return self._certain(text, name)

	def normalize(self, encoding: str) -> str | None:
		"""The candidate name for a user given name, for example `cp1254` gives `windows-1254`."""
		if not isinstance(encoding, str):
			return None
		try:
			wanted = codecs.lookup(encoding).name
		except LookupError:
			return None
		for candidate in self.candidates:
			if codecs.lookup(candidate).name == wanted:
				return candidate
		return None

	def _ranked(self, content: bytes) -> list[EncodingCandidate]:
		by_text: dict[str, EncodingCandidate] = {}
		for encoding in self.candidates:
			if encoding == "utf-8":
				continue
			text = self._decode_or_none(content, encoding)
			# Two encodings that give the same text are the same answer. The first one is kept.
			if text is None or text in by_text:
				continue
			by_text[text] = EncodingCandidate(encoding, text, self.score(text))
		order = {encoding: index for index, encoding in enumerate(self.candidates)}
		return sorted(by_text.values(), key=lambda candidate: (-candidate.score, order[candidate.encoding]))

	@staticmethod
	def _decode_or_none(content: bytes, encoding: str) -> str | None:
		try:
			text = content.decode(encoding)
		except UnicodeDecodeError:
			return None
		if encoding == "cp1026":
			text = text.replace("\r" + NEXT_LINE, "\n").replace(NEXT_LINE, "\n")
		return text.removeprefix("﻿")

	def _certain(self, text: str, encoding: str) -> DetectedText:
		candidate = EncodingCandidate(encoding, text, 1.0)
		return DetectedText(text, encoding, True, (candidate,))

	@staticmethod
	def score(text: str) -> float:
		"""Share of characters that look like table text. 1.0 is best, it may go below 0."""
		if not text:
			return 0.0
		points = 0.0
		previous = "\n"
		for char in text:
			points += _char_points(char, previous)
			previous = char
		lines = [line for line in text.splitlines() if line.strip()]
		if lines:
			header = lines[0]
			counts = {mark: header.count(mark) for mark in DELIMITERS}
			delimiter = max(DELIMITERS, key=lambda mark: counts[mark])
			if counts[delimiter]:
				# Rows with as many delimiters as the header show the right line ends and marks.
				same = sum(1 for line in lines if line.count(delimiter) == counts[delimiter])
				points += len(text) * 0.1 * same / len(lines)
		return points / len(text)


def _char_points(char: str, previous: str) -> float:
	if char in "\t\n\r":
		return 1.0
	if char.isascii():
		return 1.0 if char.isprintable() else -5.0
	category = unicodedata.category(char)
	if category[0] in "CZ" and char != NO_BREAK_SPACE:
		# Control, private use, unassigned or odd space characters.
		return -5.0
	if ord(char) >= CJK_START:
		# Chinese and Japanese text has letters next to letters of the same kind. A single wide
		# letter between Latin letters is a sign of the wrong encoding.
		return -2.0 if previous.isascii() and previous.isalpha() else 1.0
	if category[0] in "LM":
		return 1.0 if not (previous.isascii() and previous.isdigit()) else 0.5
	# Symbols and punctuation outside ASCII are rare in table text.
	return -1.0


# Characters that appear when UTF-8 bytes are read as Windows-1252, Windows-1254 or Latin-1.
_MOJIBAKE_MARK = re.compile(r"[\u00c2-\u00f4][\u0080-\u02ff\u2010-\u2122]")


class MojibakeRepair:
	"""Repairs text whose UTF-8 bytes were read in an 8-bit encoding, once or more."""

	MAX_ROUNDS = 3

	def __init__(self):
		self._byte_of: dict[str, int] = {}
		# Latin-1 first, then the extra letters of the Windows code pages.
		for encoding in ("latin-1", "cp1252", "cp1254"):
			for byte_value in range(256):
				try:
					char = bytes((byte_value,)).decode(encoding)
				except UnicodeDecodeError:
					continue
				self._byte_of.setdefault(char, byte_value)

	def repair(self, text: str) -> str:
		"""The repaired text, or the same text when nothing looks double encoded."""
		current = text
		for _round in range(self.MAX_ROUNDS):
			if not _MOJIBAKE_MARK.search(current):
				break
			repaired = self._once(current)
			if repaired is None or repaired == current:
				break
			current = repaired
		return current

	def _once(self, text: str) -> str | None:
		raw = bytearray()
		for char in text:
			byte_value = self._byte_of.get(char)
			if byte_value is None:
				return None
			raw.append(byte_value)
		try:
			return raw.decode("utf-8")
		except UnicodeDecodeError:
			return None


# IANA language subtag registry: deprecated codes and their preferred values.
LEGACY_LANGUAGE_TAGS = {
	"iw": "he",
	"in": "id",
	"ji": "yi",
	"jw": "jv",
	"mo": "ro",
	"i-hak": "hak",
	"i-klingon": "tlh",
	"i-lux": "lb",
	"i-navajo": "nv",
	"i-pwn": "pwn",
	"i-tao": "tao",
	"i-tay": "tay",
	"i-tsu": "tsu",
	"no-bok": "nb",
	"no-nyn": "nn",
	"art-lojban": "jbo",
	"zh-guoyu": "cmn",
	"zh-hakka": "hak",
	"zh-xiang": "hsn",
}
_TAG_SHAPE = re.compile(r"[A-Za-z]{1,8}(?:[-_][A-Za-z0-9]{1,8})*", re.ASCII)


class LanguageTagRepair:
	"""Turns a language code into its BCP 47 form, for example `iw_IL` into `he-IL`."""

	def repair(self, code: str) -> str:
		if not _TAG_SHAPE.fullmatch(code):
			return code
		tag = code.replace("_", "-").lower()
		if tag in LEGACY_LANGUAGE_TAGS:
			return LEGACY_LANGUAGE_TAGS[tag]
		language, *rest = tag.split("-")
		subtags = [LEGACY_LANGUAGE_TAGS.get(language, language)]
		for subtag in rest:
			if len(subtag) == 4 and subtag.isalpha():
				subtags.append(subtag.title())
			elif len(subtag) == 2 and subtag.isalpha():
				subtags.append(subtag.upper())
			else:
				subtags.append(subtag)
		return "-".join(subtags)
