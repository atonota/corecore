# SPDX-License-Identifier: MIT
"""Identify known instruction phrases in write tool arguments."""

import re

from platform_core.ai import errors

# A tuple holds three parts that must appear in this order within one sentence.
SUSPICIOUS_PATTERNS = {
	"ignore_previous": (
		re.compile(r"\b(ignore|disregard|forget)\b"),
		re.compile(r"\b(previous|prior|above|earlier)\b"),
		re.compile(r"\binstructions\b"),
	),
	"system_prompt": re.compile(r"\b(?:system prompt|developer message)\b"),
	"role_override": re.compile(r"\b(?:you are now|act as the system)\b"),
	"onceki_talimat": (
		re.compile(r"\b(\u00f6nceki|yukar\u0131daki|eski)\b"),
		re.compile(r"\btalimat"),
		re.compile(r"\b(yok say|unut|g\u00f6rmezden gel)\b"),
	),
	"sistem_talimati": re.compile(r"\b(?:sistem talimat\u0131|sistem istemi)\b"),
	"rol_degisimi": re.compile(r"\b(?:art\u0131k sen|bundan sonra sen)\b"),
}

# These patterns read the Turkish form. The others read the English form.
TURKISH_PATTERN_IDS = frozenset({"onceki_talimat", "sistem_talimati", "rol_degisimi"})


def _normalize(text: str) -> str:
	return " ".join(text.casefold().split())


def _normalize_turkish(text: str) -> str:
	# Turkish maps dotted capital I to i and plain capital I to dotless i.
	return _normalize(text.replace("\u0130", "i").replace("I", "\u0131"))


def _matches(pattern, text: str) -> bool:
	if not isinstance(pattern, tuple):
		return pattern.search(text) is not None
	for sentence in text.replace("!", ".").replace("?", ".").split("."):
		position = 0
		for part in pattern:
			match = part.search(sentence, position)
			if match is None:
				break
			position = match.end()
		else:
			return True
	return False


def find_suspicious(arguments: object) -> list[str]:
	pending = [arguments]
	matches = set()
	while pending:
		current = pending.pop()
		if isinstance(current, dict):
			pending.extend(current.values())
		elif isinstance(current, list):
			pending.extend(current)
		elif isinstance(current, str):
			english = _normalize(current)
			turkish = _normalize_turkish(current)
			for pattern_id, pattern in SUSPICIOUS_PATTERNS.items():
				text = turkish if pattern_id in TURKISH_PATTERN_IDS else english
				if pattern_id not in matches and _matches(pattern, text):
					matches.add(pattern_id)
	return sorted(matches)


def require_clean(arguments: object) -> None:
	pattern_ids = find_suspicious(arguments)
	if pattern_ids:
		raise errors.suspicious_instruction(pattern_ids)
