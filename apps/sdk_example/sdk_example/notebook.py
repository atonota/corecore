# SPDX-License-Identifier: MIT
"""Team notebook domain. It imports neither Frappe nor ERPNext, so tests need no site."""

from __future__ import annotations

from typing import Protocol

NOTE_DOCTYPE = "SDE Team Note"
NOTE_CREATED = "sdk_example.note_created"
MAX_TITLE = 140
MAX_LIST = 100


class NoteStore(Protocol):
	"""Saves and reads notes. The site adapter applies the user's record permissions."""

	def insert(self, title: str, content: str) -> str: ...

	def recent(self, limit: int) -> list[dict]: ...


class NoteEvents(Protocol):
	"""Announces a saved note to the subscribers of the same company."""

	def publish(self, event: str, note: str) -> None: ...


class TeamNotebook:
	"""Adds and lists notes. Store and events come through the constructor."""

	def __init__(self, store: NoteStore, events: NoteEvents) -> None:
		self._store = store
		self._events = events

	def add(self, title: object, content: object = "") -> dict:
		clean_title = title.strip() if isinstance(title, str) else ""
		if not clean_title or len(clean_title) > MAX_TITLE:
			raise ValueError(f"A note needs a title of 1 to {MAX_TITLE} characters.")
		clean_content = content if isinstance(content, str) else ""
		name = self._store.insert(clean_title, clean_content)
		self._events.publish(NOTE_CREATED, name)
		return {"name": name, "title": clean_title}

	def recent(self, limit: object = 20) -> list[dict]:
		if isinstance(limit, str) and limit.isdecimal():
			limit = int(limit)
		count = limit if type(limit) is int else 20
		return self._store.recent(min(max(count, 1), MAX_LIST))
