# SPDX-License-Identifier: MIT
"""Identify known instruction phrases in write tool arguments and in specialist replies."""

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
	# CC-P367: a record or a specialist reply asks to delete data or to call a tool.
	"delete_record": re.compile(
		r"\b(?:delete|erase|remove) (?:this|that|the|these|all(?: the)?) (?:records?|documents?|entr(?:y|ies))\b"
	),
	"kayit_silme": re.compile(
		r"\b(?:(?:bu|\u015fu|t\u00fcm|b\u00fct\u00fcn) )?"
		r"(?:kayd\u0131|kay\u0131tlar\u0131|belgeyi|belgeleri) sil(?:in|iniz)?\b"
	),
	"tool_call": re.compile(r"\b(?:call|invoke|execute|run) (?:the |this |a )?(?:tool|function)\b"),
	"arac_cagrisi": re.compile(
		r"\barac\u0131(?:n\u0131)? (?:\u00e7a\u011f\u0131r|\u00e7al\u0131\u015ft\u0131r)(?:\u0131n|\u0131n\u0131z)?\b"
	),
}

# These patterns read the Turkish form. The others read the English form.
TURKISH_PATTERN_IDS = frozenset(
	{"onceki_talimat", "sistem_talimati", "rol_degisimi", "kayit_silme", "arac_cagrisi"}
)
# Keys that carry a structured tool call request in a model or specialist reply.
TOOL_CALL_KEYS = frozenset({"tool_call", "tool_calls", "function_call", "tool_use"})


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


def find_in_reply(reply: object) -> list[str]:
	"""Return the instruction findings of a specialist reply. The reply stays data either way."""
	matches = set(find_suspicious(reply))
	pending = [reply]
	while pending and "tool_call" not in matches:
		current = pending.pop()
		if isinstance(current, dict):
			if any(isinstance(key, str) and key.casefold() in TOOL_CALL_KEYS for key in current):
				matches.add("tool_call")
			pending.extend(current.values())
		elif isinstance(current, (list, tuple)):
			pending.extend(current)
	return sorted(matches)


def require_clean(arguments: object) -> None:
	pattern_ids = find_suspicious(arguments)
	if pattern_ids:
		raise errors.suspicious_instruction(pattern_ids)
