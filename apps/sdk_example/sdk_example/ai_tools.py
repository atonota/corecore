# SPDX-License-Identifier: MIT
"""AI tool of the team notebook. The model only proposes a note; a signed-in human approves it.

Without a model the screen and the `add_note` action keep working, because they never call a model.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from sdk_example.module import TeamNotes
from sdk_example.notebook import MAX_TITLE, NOTE_DOCTYPE

TOOL_PATH = "sdk_example.ai_tools"


class ProposeNoteArguments(BaseModel):
	"""Title and text of the note the model proposes."""

	model_config = ConfigDict(strict=True, extra="forbid")
	title: str = Field(min_length=1, max_length=MAX_TITLE)
	content: str = Field(default="", max_length=5000)


class _Values:
	def __init__(self, values: dict) -> None:
		self._values = values

	def get(self, key: str) -> object:
		return self._values.get(key)


def preview_note(title: str, content: str = "") -> dict:
	"""Show the note before approval. Nothing is written."""
	return {"doctype": NOTE_DOCTYPE, "title": title.strip(), "content": content}


def add_note(title: str, content: str = "", module: TeamNotes | None = None) -> dict:
	"""Run after approval through the same permission check as the panel action."""
	notes = module or TeamNotes(request=_Values({"title": title, "content": content}))
	return notes.call("add_note")


def declarations() -> list[dict]:
	"""Return the AI tool declarations of the team notebook."""
	return [
		{
			"name": "propose_team_note",
			"description": "Propose one team note. A signed-in human approves it before it is saved.",
			"kind": "write",
			"arguments": f"{TOOL_PATH}.ProposeNoteArguments",
			"preview": f"{TOOL_PATH}.preview_note",
			"handler": f"{TOOL_PATH}.add_note",
		}
	]
