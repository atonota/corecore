# SPDX-License-Identifier: MIT
"""AI read tool for issuing signed time-limited draft page preview links (CC-P623 / D-9).

Declared through the `ai_tools` hook (`contracts/platform_core-ai.openapi.yaml`, `x-ai-tools-hook`).
Issuing a stateless HMAC-signed preview link modifies no record, publishes nothing, emits no secret
field and requires no model connection, so preview links continue working even while the model
gateway is disconnected.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from platform_core.shell.page_preview import (
	DEFAULT_PREVIEW_SECONDS,
	MAX_IDENTIFIER_LENGTH,
	MAX_PREVIEW_SECONDS,
	MIN_PREVIEW_SECONDS,
	default_page_preview_service,
)

PATH = "platform_core.shell.ai_tools."


class CreatePagePreviewLinkArguments(BaseModel):
	"""Structured arguments for `create_page_preview_link`."""

	model_config = ConfigDict(strict=True, extra="forbid")

	doctype: str = Field(
		min_length=1,
		max_length=MAX_IDENTIFIER_LENGTH,
		description="Page document type to preview, such as Builder Page or Web Page.",
	)
	name: str = Field(
		min_length=1,
		max_length=MAX_IDENTIFIER_LENGTH,
		description="Identifier of the page record on the active company site.",
	)
	snapshot: str | None = Field(
		default=None,
		min_length=1,
		max_length=MAX_IDENTIFIER_LENGTH,
		description="Optional snapshot record identifier (such as a Builder Snapshot) belonging to the page.",
	)
	expires_in: int = Field(
		default=DEFAULT_PREVIEW_SECONDS,
		ge=MIN_PREVIEW_SECONDS,
		le=MAX_PREVIEW_SECONDS,
		description="Preview address lifetime in seconds (30 to 3600, default 300).",
	)


def create_page_preview_link(
	doctype: str,
	name: str,
	snapshot: str | None = None,
	expires_in: int = DEFAULT_PREVIEW_SECONDS,
) -> dict[str, object]:
	"""Issue a signed time-limited preview link for a draft page or snapshot the caller may read."""
	return (
		default_page_preview_service()
		.create_preview_link(
			doctype=doctype,
			name=name,
			snapshot=snapshot,
			expires_in=expires_in,
		)
		.to_dict()
	)


def declare() -> list[dict[str, object]]:
	"""Return AI tool declarations for the shell page preview connector."""
	return [
		{
			"name": "create_page_preview_link",
			"description": (
				"Create a signed, time-limited preview address for a draft page (such as Builder Page "
				"or Web Page) or a saved Builder Snapshot that the current company member may read, "
				"without publishing the page or touching the public cache."
			),
			"arguments": PATH + "CreatePagePreviewLinkArguments",
			"kind": "read",
			"handler": PATH + "create_page_preview_link",
		}
	]
