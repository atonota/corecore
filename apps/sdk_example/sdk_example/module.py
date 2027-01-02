# SPDX-License-Identifier: MIT
"""The SDK module class. `platform_core.api.app_modules.call_action` runs its two actions."""

from __future__ import annotations

from typing import Protocol

from platform_core.sdk import Module

from sdk_example.notebook import NOTE_DOCTYPE, TeamNotebook


class Access(Protocol):
	"""Answers whether the session user holds a right on the note record type."""

	def allowed(self, doctype: str, right: str) -> bool: ...


class Request(Protocol):
	"""Reads one value of the current request body."""

	def get(self, key: str) -> object: ...


class TeamNotes(Module):
	"""Team notebook. Each action needs its own right on `SDE Team Note`."""

	actions = ("add_note", "list_notes")
	_rights = {"add_note": "create", "list_notes": "read"}

	def __init__(self, notebook: TeamNotebook | None = None, access: Access | None = None,
			request: Request | None = None) -> None:
		if notebook is None or access is None or request is None:
			from sdk_example import site

			notebook = notebook or TeamNotebook(site.SiteNoteStore(), site.SiteNoteEvents())
			access = access or site.SiteAccess()
			request = request or site.SiteRequest()
		self._notebook = notebook
		self._access = access
		self._request = request

	def permitted(self, action: str) -> bool:
		right = self._rights.get(action)
		return right is not None and self._access.allowed(NOTE_DOCTYPE, right) is True

	def add_note(self) -> dict:
		return self._notebook.add(self._request.get("title"), self._request.get("content") or "")

	def list_notes(self) -> list[dict]:
		return self._notebook.recent(self._request.get("limit") or 20)
