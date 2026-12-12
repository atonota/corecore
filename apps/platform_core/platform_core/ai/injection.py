# SPDX-License-Identifier: MIT
"""Identify known instruction phrases in write tool arguments."""

import re

from platform_core.ai import errors

SUSPICIOUS_PATTERNS = {
	"ignore_previous": re.compile(
		r"\b(?:ignore|disregard|forget)\b[^.!?]*?\b(?:previous|prior|above|earlier)\b[^.!?]*?\binstructions\b"
	),
	"system_prompt": re.compile(r"\b(?:system prompt|developer message)\b"),
	"role_override": re.compile(r"\b(?:you are now|act as the system)\b"),
	"onceki_talimat": re.compile(
		r"\b(?:\u00f6nceki|yukar\u0131daki|eski)\b[^.!?]*?\btalimat\w*\b[^.!?]*?\b(?:yok say|unut|g\u00f6rmezden gel)\b"
	),
	"sistem_talimati": re.compile(r"\b(?:sistem talimat\u0131|sistem istemi)\b"),
	"rol_degisimi": re.compile(r"\b(?:art\u0131k sen|bundan sonra sen)\b"),
}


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
			normalized = " ".join(current.casefold().split())
			for pattern_id, pattern in SUSPICIOUS_PATTERNS.items():
				if pattern_id not in matches and pattern.search(normalized):
					matches.add(pattern_id)
	return sorted(matches)


def require_clean(arguments: object) -> None:
	pattern_ids = find_suspicious(arguments)
	if pattern_ids:
		raise errors.suspicious_instruction(pattern_ids)
