# SPDX-License-Identifier: MIT
"""Name variation equivalence dictionaries and active Frappe site adapters (CC-P283, CC-P501).

This module holds the tenant equivalence dictionary (`StaticNameVariationDictionary`) and the active
Frappe site adapters (`SiteNameVariationDictionary`, `SiteScriptTransliterationProvider`) for
`platform_core.sdk.name_match`.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from platform_core.sdk.name_match_transliteration import (
	MAX_VARIATION_ENTRIES,
	PROVIDER_SCRIPTS,
	TRANSLITERATION_PROVIDER_HOOK,
	TRANSLITERATION_PROVIDER_SETTING,
	VARIATION_DICTIONARY_SETTING,
	MissingTransliterationProviderError,
	NameMatchError,
	ScriptTransliterationProvider,
	UnsupportedScriptError,
	_transliterate_builtin_only,
)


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
