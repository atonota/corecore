# SPDX-License-Identifier: MIT
"""Language providers for search. Each position holds equivalent search keys."""

from typing import Protocol


class SearchAnalyzer(Protocol):
	def analyze(self, text: str, language_tag: str) -> tuple[frozenset[str], ...]: ...


class TurkishStemmer(Protocol):
	def stem(self, word: str) -> str: ...


class WordSegmenter(Protocol):
	def segment(self, text: str, language: str) -> tuple[str, ...]: ...
