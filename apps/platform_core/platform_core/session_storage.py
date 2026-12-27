# SPDX-License-Identifier: MIT
"""Bridge Frappe 16's client and stored session IDs during a rolling upgrade."""


def stored_sid(sid: str) -> str:
	from frappe import sessions

	return sessions.hash_sid(sid) if hasattr(sessions, "hash_sid") else sid


def stored_sid_argument(sid: str) -> dict[str, str]:
	from frappe import sessions

	return {"sid_hash": sid} if hasattr(sessions, "hash_sid") else {"sid": sid}
