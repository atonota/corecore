# SPDX-License-Identifier: MIT
"""CC-P445: a visitor searches the public help articles in the own language without signing in.

The articles are Frappe Wiki pages. Only a page that is published and open to guests is read, so
a team page never reaches the search and its existence is never told. Matching uses the existing
search rule of the shell (`search_text_matches`): Turkish suffixes and accents are recognized.

Results in the reader's language come first, then the fallback languages of the locale chain
(for tr-TR: tr-TR, tr, en-GB), then pages without a language. A page in another language is left
out. The search text is never stored, neither alone nor with the person.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from platform_core.locale_chain import parse_language_tag

WIKI_PAGE = "Wiki Page"
# Frappe Wiki has no language field. A site may add a `language` custom field to Wiki Page.
LANGUAGE_FIELD = "language"
MAX_QUERY_LENGTH = 200
DEFAULT_RESULT_COUNT = 10
MAX_RESULT_COUNT = 20
# The search reads at most this many public pages, newest first, so one request stays small.
MAX_SCANNED_PAGES = 500
HTML_TAG = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class PublicArticle:
	name: str
	title: str
	route: str
	content: str
	language: str | None = None


class PublicArticleSource(Protocol):
	"""Gives only the articles that a guest may read."""

	def public_articles(self) -> Iterable[PublicArticle]: ...


class FrappeWikiArticleSource:
	"""Reads the published guest pages of Frappe Wiki. Without the Wiki app it gives nothing."""

	def __init__(self, site=None) -> None:
		if site is None:
			import frappe

			site = frappe
		self._site = site

	def public_articles(self) -> Iterable[PublicArticle]:
		site = self._site
		if not site.db.exists("DocType", WIKI_PAGE):
			return ()
		fields = ["name", "title", "route", "content"]
		with_language = bool(site.get_meta(WIKI_PAGE).has_field(LANGUAGE_FIELD))
		if with_language:
			fields.append(LANGUAGE_FIELD)
		# The filter runs in the database, so a team page is never loaded.
		rows = site.get_all(
			WIKI_PAGE,
			filters={"published": 1, "allow_guest": 1},
			fields=fields,
			order_by="modified desc",
			limit_page_length=MAX_SCANNED_PAGES,
		)
		return tuple(
			PublicArticle(
				name=str(row.get("name") or ""),
				title=str(row.get("title") or ""),
				route=str(row.get("route") or ""),
				content=str(row.get("content") or ""),
				language=row.get(LANGUAGE_FIELD) if with_language else None,
			)
			for row in rows
		)


def plain_text(content: str) -> str:
	"""Article body without HTML tags. Markdown marks are not words, so the search skips them."""
	return HTML_TAG.sub(" ", content or "")


def language_rank(article_language: str | None, chain: Sequence[str]) -> int | None:
	"""Order of an article language in the locale chain. Lower comes first.

	An exact tag comes before its base language at the same step. A page without a language comes
	after every chain step. A language outside the chain gives None, so the page is left out.
	"""
	if not article_language:
		return 2 * len(chain)
	parsed = parse_language_tag(article_language)
	if parsed is None:
		return None
	tag, base = parsed[0], parsed[1]
	for step, chain_tag in enumerate(chain):
		if tag == chain_tag:
			return 2 * step
		if tag == base and base == chain_tag.split("-", 1)[0]:
			return 2 * step + 1
	return None


class PublicArticleSearch:
	"""Searches the public articles in the reader's language, then in the fallback languages."""

	def __init__(self, source: PublicArticleSource, matcher: Callable[..., bool] | None = None) -> None:
		if matcher is None:
			from platform_core.shell.session_locale import search_text_matches

			matcher = search_text_matches
		self._source = source
		self._matches = matcher

	def search(self, query: str, chain: Sequence[str], limit: int = DEFAULT_RESULT_COUNT) -> list[dict]:
		text = query.strip()
		if not text or not chain:
			return []
		reader_language = chain[0].split("-", 1)[0]
		hits = []
		for order, article in enumerate(self._source.public_articles()):
			rank = language_rank(article.language, chain)
			if rank is None:
				continue
			parsed = parse_language_tag(article.language) if article.language else None
			language_tag = parsed[0] if parsed else chain[0]
			body = f"{article.title}\n{plain_text(article.content)}"
			if self._matches(text, body, language_tag, ignore_accents=True):
				hits.append((rank, order, article, parsed))
		hits.sort(key=lambda hit: (hit[0], hit[1]))
		return [
			{
				"name": article.name,
				"title": article.title,
				"route": article.route,
				"language": parsed[0] if parsed else None,
				"fallback": bool(parsed) and parsed[1] != reader_language,
			}
			for _rank, _order, article, parsed in hits[: max(limit, 0)]
		]
