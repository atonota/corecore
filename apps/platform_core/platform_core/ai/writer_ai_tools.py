# SPDX-License-Identifier: MIT
"""AI tool of the Suite Writer link (CC-P399), declared through the `ai_tools` hook.

The conductor and other AI callers may only draft. The tool keeps the draft for the signed-in user
and never changes the document. A human applies it with `writer_assistant_api.apply_draft`, which
refuses a call made while an agent runs (`access.require_human`).
"""

import frappe
from pydantic import BaseModel, ConfigDict, Field

from platform_core.ai import writer_assistant_api

PATH = "platform_core.ai.writer_ai_tools."


class DraftDocumentArguments(BaseModel):
	"""Arguments of the `writer_draft_document` AI tool."""

	model_config = ConfigDict(strict=True, extra="forbid")

	document: str = Field(min_length=1, max_length=140, description="Name of the Writer document.")
	instruction: str = Field(
		min_length=1, max_length=2000, description="What the draft should say. The document is not changed."
	)


def draft_tool(document, instruction):
	"""AI tool handler. The conductor only drafts; a human applies the draft with `apply_draft`."""
	return writer_assistant_api.draft(document, instruction)


def declare():
	"""The single Writer AI tool, declared only on a site where Suite is installed."""
	declarations = [
		{
			"name": "writer_draft_document",
			"description": (
				"Draft new text for a Writer document linked to a record the user may read and edit. "
				"The draft waits for the user's approval. The document is not changed."
			),
			"arguments": PATH + "DraftDocumentArguments",
			"kind": "read",
			"billable": True,
			"handler": PATH + "draft_tool",
		}
	]
	if "suite" not in (frappe.get_installed_apps() or ()):
		declarations.clear()
	return declarations
