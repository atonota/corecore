# SPDX-License-Identifier: MIT
"""CC-P619 (PUBLIC-02): permitted record set of a headless Listing Page.

The listing reuses the PUBLIC-01 (CC-P618) gateway, source selection, language choice and record checks,
so it is no second list engine. It reads the single selected source with `frappe.get_all` and returns only
sanitized summaries of published, guest-public pages of the active company site. Drafts, private,
scheduled, template and other-company records enter neither the items nor the total.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import frappe

from platform_core.locale_chain import parse_language_tag
from platform_core.shell.public_html import plain_public_text, sanitize_public_url
from platform_core.shell.public_page import (
	BUILDER_PAGE_SOURCE,
	INVALID_ROUTE_MESSAGE,
	WEB_PAGE_SOURCE,
	FrappePublicPageProvider,
	FrappePublicPageSiteGateway,
	PublicPageService,
	_is_builder_template_page,
	_is_public_published_record,
	_is_template_page,
	normalize_public_route,
	strip_secret_document_fields,
)

MAX_LISTING_CANDIDATES = 1000
MAX_PAGE_LENGTH = 50
DEFAULT_PAGE_LENGTH = 20
INVALID_WINDOW_MESSAGE = "Enter a valid listing window."


@dataclass(frozen=True, slots=True)
class PublicPageSummary:
	"""Sanitized summary of one published page shown on a Listing Page."""

	route: str
	title: str
	summary: str | None
	image: str | None

	def to_dict(self) -> dict[str, object]:
		"""Serialize the summary matching `PublicPageSummary` in the shell OpenAPI contract."""
		canonical_path = "/" if self.route == "index" else f"/{self.route}"
		return {
			"route": self.route,
			"title": self.title,
			"summary": self.summary,
			"image": self.image,
			"canonical_path": canonical_path,
		}


@dataclass(frozen=True, slots=True)
class PublicPageListing:
	"""One window of permitted page summaries and the total of the whole permitted set."""

	source: str
	language: str | None
	items: tuple[PublicPageSummary, ...]
	total: int

	def to_dict(self) -> dict[str, object]:
		"""Serialize the listing matching `PublicPageListing` in the shell OpenAPI contract."""
		return {
			"source": self.source,
			"language": self.language,
			"items": [summary.to_dict() for summary in self.items],
			"total": self.total,
		}


def _window_number(raw_number: object, default: int, lowest: int, highest: int, site_gateway) -> int:
	if raw_number is None or raw_number == "":
		return default
	text = str(raw_number).strip()
	if isinstance(raw_number, bool) or not text.isdigit() or not lowest <= int(text) <= highest:
		site_gateway.reject_input(INVALID_WINDOW_MESSAGE)
	return int(text)


class PublicPageListingService(PublicPageService):
	"""List published page summaries of the company site's single selected source."""

	def list_published_pages(
		self,
		*,
		prefix: object = "",
		language: object = None,
		start: object = 0,
		page_length: object = DEFAULT_PAGE_LENGTH,
	) -> PublicPageListing:
		"""Return the requested window of permitted summaries and the total of the permitted set."""
		gateway, provider = self._site_gateway, self._provider
		gateway.verify_site_request()
		first = _window_number(start, 0, 0, MAX_LISTING_CANDIDATES, gateway)
		length = _window_number(page_length, DEFAULT_PAGE_LENGTH, 1, MAX_PAGE_LENGTH, gateway)
		parent = normalize_public_route(prefix) if prefix not in (None, "") else ""
		if parent is None:
			gateway.reject_input(INVALID_ROUTE_MESSAGE)
		source_key = gateway.configured_source()
		resolved_lang = self._resolve_requested_language(language)
		empty = PublicPageListing(
			source=source_key, language=resolved_lang and resolved_lang[1], items=(), total=0
		)
		if resolved_lang is None or source_key not in {WEB_PAGE_SOURCE, BUILDER_PAGE_SOURCE}:
			return empty
		doctype = provider.doctype_for_source(source_key)
		if not gateway.doctype_exists(doctype) or gateway.has_restrictive_access_rule(doctype):
			return empty

		now_utc, active_org = gateway.now_utc(), gateway.active_organization()
		meta = gateway.doctype_meta(doctype)
		default_parsed = parse_language_tag(gateway.default_language_tag())
		site_default = default_parsed[1] if default_parsed is not None else "en"
		rows = (
			frappe.get_all(doctype, filters={"published": 1}, fields=["*"], limit=MAX_LISTING_CANDIDATES)
			or ()
		)
		groups: dict[str, list[dict[str, object]]] = {}
		for row in rows:
			route = normalize_public_route(row.get("route")) if isinstance(row, Mapping) else None
			if route is None or (parent and not route.startswith(f"{parent}/")):
				continue
			if _is_public_published_record(
				row, normalized_route=route, now_utc=now_utc, active_org=active_org
			):
				groups.setdefault(route, []).append(strip_secret_document_fields(row, meta))

		summaries: list[PublicPageSummary] = []
		for route in sorted(groups):
			summary = self._summarize(groups[route], doctype, source_key, route, resolved_lang, site_default)
			if summary is not None:
				summaries.append(summary)
		window = tuple(summaries[first : first + length])
		return PublicPageListing(
			source=source_key, language=resolved_lang[1], items=window, total=len(summaries)
		)

	def _summarize(
		self, candidates, doctype, source_key, route, resolved_lang, site_default
	) -> PublicPageSummary | None:
		"""Pick the language record as `get_public_page` does and project only its summary fields."""
		gateway, provider = self._site_gateway, self._provider
		requested_tag, requested_base = resolved_lang
		record, translate = provider._select_language_record(
			candidates,
			doctype=doctype,
			requested_tag=requested_tag,
			requested_language=requested_base,
			site_default_language=site_default,
			site_gateway=gateway,
		)
		if record is None:
			return None
		if translate:
			record = provider._overlay_translations(
				record, doctype=doctype, language_candidates=resolved_lang, site_gateway=gateway
			)
		is_template = _is_builder_template_page if source_key == BUILDER_PAGE_SOURCE else _is_template_page
		if is_template(record):
			return None
		title = plain_public_text(record.get("page_title") or record.get("title")) or route
		return PublicPageSummary(
			route=route,
			title=title,
			summary=plain_public_text(record.get("meta_description")) or None,
			image=sanitize_public_url(record.get("meta_image")),
		)


def default_public_listing_service() -> PublicPageListingService:
	"""Construct `PublicPageListingService` wired to Frappe 16's site gateway and page adapters."""
	return PublicPageListingService(
		site_gateway=FrappePublicPageSiteGateway(), provider=FrappePublicPageProvider()
	)


def list_public_pages(
	*, prefix: str = "", language: str | None = None, start: int = 0, page_length: int = DEFAULT_PAGE_LENGTH
) -> dict[str, object]:
	"""Public module contract function listing permitted published page summaries and their total."""
	listing = default_public_listing_service().list_published_pages(
		prefix=prefix, language=language, start=start, page_length=page_length
	)
	return listing.to_dict()
