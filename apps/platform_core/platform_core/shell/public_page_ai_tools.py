# SPDX-License-Identifier: MIT
"""AI read tools for the public page publication contract (CC-P618 / PUBLIC-01 / D-9).

Declared through the `ai_tools` hook (`contracts/platform_core-ai.openapi.yaml`, `x-ai-tools-hook`).
Both tools perform deterministic, model-free read operations (`kind: "read"`):

- `read_public_page` returns only the sanitized, published, guest-public page projection from the
  active company site's single selected source and open language, omitting drafts, private records
  and secret fields.
- `get_public_page_source` returns the active company site's selected public page source summary
  for an authorized company member.

Neither tool writes any record, rewrites publish approvals or invokes the model gateway, so both
continue operating normally when the model gateway is disconnected.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from platform_core.shell.public_listing import DEFAULT_PAGE_LENGTH, MAX_LISTING_CANDIDATES, MAX_PAGE_LENGTH
from platform_core.shell.public_listing import list_public_pages as list_published_public_pages
from platform_core.shell.public_page import MAX_ROUTE_LENGTH
from platform_core.shell.public_page import get_public_page as read_published_public_page
from platform_core.shell.public_page import get_public_page_source as read_site_public_page_source

PATH = "platform_core.shell.public_page_ai_tools."


class ReadPublicPageArguments(BaseModel):
	"""Structured arguments for the `read_public_page` AI read tool."""

	model_config = ConfigDict(strict=True, extra="forbid")

	route: str = Field(
		min_length=1,
		max_length=MAX_ROUTE_LENGTH,
		description="Public route slug of the published page on the active company site, such as about or solutions/cloud.",
	)
	language: str | None = Field(
		default=None,
		min_length=2,
		max_length=35,
		description="Optional open BCP 47 language tag such as tr or en. Defaults to the company site's default open language.",
	)


class GetPublicPageSourceArguments(BaseModel):
	"""Structured arguments for the `get_public_page_source` AI read tool."""

	model_config = ConfigDict(strict=True, extra="forbid")


class ListPublicPagesArguments(BaseModel):
	"""Structured arguments for the `list_public_pages` AI read tool (CC-P619)."""

	model_config = ConfigDict(strict=True, extra="forbid")

	prefix: str = Field(
		default="",
		max_length=MAX_ROUTE_LENGTH,
		description="Optional parent route whose child pages are listed.",
	)
	language: str | None = Field(
		default=None, min_length=2, max_length=35, description="Optional open BCP 47 language tag."
	)
	start: int = Field(
		default=0, ge=0, le=MAX_LISTING_CANDIDATES, description="Zero-based index of the first summary."
	)
	page_length: int = Field(
		default=DEFAULT_PAGE_LENGTH, ge=1, le=MAX_PAGE_LENGTH, description="Number of summaries."
	)


def list_public_pages(
	prefix: str = "", language: str | None = None, start: int = 0, page_length: int = DEFAULT_PAGE_LENGTH
) -> dict[str, object]:
	"""List permitted published page summaries of the active company site and their total."""
	return list_published_public_pages(prefix=prefix, language=language, start=start, page_length=page_length)


def read_public_page(route: str, language: str | None = None) -> dict[str, object]:
	"""Read one published, sanitized public page projection for the active company site."""
	return read_published_public_page(route=route, language=language)


def get_public_page_source() -> dict[str, object]:
	"""Read the active company site's single selected public page source configuration."""
	return read_site_public_page_source()


def declare() -> list[dict[str, object]]:
	"""Return AI read tool declarations for the shell public page publication contract."""
	return [
		{
			"name": "read_public_page",
			"description": (
				"Read the published, guest-public page projection for a route and open language on the "
				"active company site from its single selected source, excluding drafts, private pages "
				"and secret fields."
			),
			"arguments": PATH + "ReadPublicPageArguments",
			"kind": "read",
			"handler": PATH + "read_public_page",
		},
		{
			"name": "list_public_pages",
			"description": (
				"List summaries of published, guest-public pages on the active company site and their "
				"total. Drafts, private pages and internal fields never enter the list or the total."
			),
			"arguments": PATH + "ListPublicPagesArguments",
			"kind": "read",
			"handler": PATH + "list_public_pages",
		},
		{
			"name": "get_public_page_source",
			"description": (
				"Read the active company site's single selected public page publication source, "
				"installed page sources and open languages as an authorized company member."
			),
			"arguments": PATH + "GetPublicPageSourceArguments",
			"kind": "read",
			"handler": PATH + "get_public_page_source",
		},
	]
