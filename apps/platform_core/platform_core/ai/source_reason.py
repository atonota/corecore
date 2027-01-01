# SPDX-License-Identifier: MIT
"""The short reason a model may give for one cited source of a field proposal (CC-P486).

The reason is a single plain sentence shown next to a verified source. It is never written to
the record or the action log. Long or multi-line text looks like model reasoning, and a link is
never taken from a model, so both refuse the citation with the caller's own refusal.
"""

from collections.abc import Callable

MAX_SOURCE_REASON = 200
_LINK_MARKERS = ("://", "www.")


def short_reason(cited_reason: object) -> str | None:
	"""The stripped reason when it is short plain text, else None."""
	if not isinstance(cited_reason, str):
		return None
	reason = cited_reason.strip()
	if not reason or len(reason) > MAX_SOURCE_REASON or not reason.isprintable():
		return None
	if any(marker in reason.lower() for marker in _LINK_MARKERS):
		return None
	return reason


def cited_reason(citation: dict, denied: Callable[[], Exception]) -> dict[str, str]:
	"""The `reason` entry to show for a citation. No reason gives an empty dict."""
	if "reason" not in citation:
		return {}
	reason = short_reason(citation["reason"])
	if reason is None:
		raise denied()
	return {"reason": reason}
