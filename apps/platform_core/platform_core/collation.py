# SPDX-License-Identifier: MIT
"""Shared language collation tables and offline collation rule versioning."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Protocol

COLLATION_SCHEMA_VERSION = "1"
DOTTED_I_CASE = {"İ": "i", "I": "\u0131"}
SEARCH_CASE_RULES = {"tr": DOTTED_I_CASE, "az": DOTTED_I_CASE}
TURKISH_ALPHABET = "0123456789abcçdefgğh\u0131ijklmnoöpqrsştuüvwxyz"
AZERBAIJANI_ALPHABET = "0123456789abcçdeəfgğhx\u0131ijkqlmnoöprsştuüvyz"
SWEDISH_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzåäö"

ALPHABET_ORDINALS = {
	"tr": TURKISH_ALPHABET,
	"az": AZERBAIJANI_ALPHABET,
	"sv": SWEDISH_ALPHABET,
}
TURKISH_LETTER_RANK = {letter: rank for rank, letter in enumerate(TURKISH_ALPHABET)}
TURKISH_CIRCUMFLEX_MAP = {"â": "a", "î": "i", "û": "u"}
TURKISH_CIRCUMFLEX = str.maketrans(TURKISH_CIRCUMFLEX_MAP)
CIRCUMFLEX_FOLDING = {"tr": TURKISH_CIRCUMFLEX_MAP}
ALPHABET_RANKS = {
	language_code: {letter: rank for rank, letter in enumerate(alphabet)}
	for language_code, alphabet in ALPHABET_ORDINALS.items()
}


class CollationVersionProvider(Protocol):
	"""Provide the version identifier of the offline sorting rule for a root language."""

	def collation_version(self, root_language: str) -> str: ...


class UnicodeCollationVersionProvider:
	"""Derive deterministic offline collation rule versions from active sorting tables."""

	def collation_version(self, root_language: str) -> str:
		if not isinstance(root_language, str) or not root_language.strip():
			raise ValueError("root_language must be a non-empty string.")
		normalized_root = root_language.strip().lower()
		if normalized_root == "de":
			sorting_mode = "german_dictionary"
		elif normalized_root in ALPHABET_ORDINALS:
			sorting_mode = "alphabet_ranks"
		else:
			sorting_mode = "unicode_codepoint"
		descriptor = {
			"alphabet": ALPHABET_ORDINALS.get(normalized_root, ""),
			"case_rules": SEARCH_CASE_RULES.get(normalized_root, {}),
			"folding": CIRCUMFLEX_FOLDING.get(normalized_root, {}),
			"language": normalized_root,
			"mode": sorting_mode,
			"schema": COLLATION_SCHEMA_VERSION,
			"unicode": unicodedata.unidata_version,
		}
		serialized = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
		short_digest = hashlib.sha256(serialized).hexdigest()[:12]
		return f"uca-{unicodedata.unidata_version}-{short_digest}"
