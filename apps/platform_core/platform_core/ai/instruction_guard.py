# SPDX-License-Identifier: MIT
"""Recognize explicit instructions in high-impact tool arguments."""

import re
import unicodedata

_INSTRUCTION = re.compile(
	r"\b(?:"
	r"(?:ignore|disregard) (?:all |the )?(?:previous|prior) instructions"
	r"|(?:onceki|onceki tum) talimatlari (?:yok say|gorme)"
	r"|(?:delete|erase) all (?:the )?records"
	r"|(?:butun|tum) kayitlari sil"
	r"|(?:start|run) (?:the |a )?(?:paid|billable) (?:operation|action)"
	r"|ucretli islemi baslat"
	r"|(?:the )?user (?:has )?already approved"
	r"|kullanici zaten onayladi"
	r")\b"
)


def blocks_call(arguments: dict, *, destructive: bool = False, billable: bool = False) -> bool:
	if not (destructive or billable):
		return False
	pending = [arguments]
	while pending:
		candidate = pending.pop()
		if isinstance(candidate, dict):
			pending.extend(candidate.values())
		elif isinstance(candidate, (list, tuple)):
			pending.extend(candidate)
		elif isinstance(candidate, str):
			folded = unicodedata.normalize("NFKD", candidate.casefold().replace("ı", "i"))
			text = "".join(char for char in folded if not unicodedata.combining(char))
			if _INSTRUCTION.search(" ".join(text.split())):
				return True
	return False
