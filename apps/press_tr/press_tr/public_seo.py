# SPDX-License-Identifier: AGPL-3.0
"""Language links of the public Press pages (CC-P313).

Every public page is open in each open language. The language is the ``_lang`` query value, which
the framework reads first. Each page carries:

- a ``canonical`` link to its own language address,
- one ``hreflang`` link for each open language, and ``x-default`` for the default locale page,
- structured data with ``inLanguage``.

The sitemap lists each language address with the same links. The status pages ("404", "error"
and "message") carry ``noindex`` and never reach the sitemap.

The open languages come from ``config/public_locales.json``, a copy of ``contracts/locales.json``.
"""

import json
from functools import cache
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

import frappe
from frappe.utils import get_url

LOCALES_FILE = Path(__file__).resolve().parent / "config" / "public_locales.json"
# Public pages a guest can open. Pages that need a session stay out.
PUBLIC_PAGES = ("/trial", "/trial/devam")
# Status pages of press_tr/status_pages.py. They carry noindex.
STATUS_ROUTES = frozenset({"404", "error", "message"})
LANGUAGE_QUERY = "_lang"


@cache
def _locales() -> tuple[tuple[str, ...], str]:
	contract = json.loads(LOCALES_FILE.read_text(encoding="utf-8"))
	return tuple(contract["open_languages"]), contract["default_locale"]


def open_languages() -> tuple[str, ...]:
	return _locales()[0]


def default_locale() -> str:
	return _locales()[1]


def default_language() -> str:
	return default_locale().split("-")[0]


def language_tag(language: str) -> str:
	"""The ``hreflang`` value: the default language names its locale, such as ``en-GB``."""
	return default_locale() if language == default_language() else language


def page_language(lang: str | None) -> str:
	"""The open language of a framework language code. ``en-US`` gives ``en``, unknown gives the default."""
	primary = (lang or "").replace("_", "-").split("-")[0].lower()
	return primary if primary in open_languages() else default_language()


def page_url(path: str, language: str, base: str | None = None) -> str:
	return f"{(base if base is not None else get_url()).rstrip('/')}{path}?{LANGUAGE_QUERY}={language}"


def alternates(path: str, base: str | None = None) -> list[dict]:
	"""One link for each open language, then ``x-default`` to the default locale page."""
	base = base if base is not None else get_url()
	links = [
		{"hreflang": language_tag(code), "href": page_url(path, code, base)} for code in open_languages()
	]
	links.append({"hreflang": "x-default", "href": page_url(path, default_language(), base)})
	return links


def structured_data(path: str, title: str, language: str, base: str | None = None) -> str:
	page = {
		"@context": "https://schema.org",
		"@type": "WebPage",
		"name": title,
		"url": page_url(path, language, base),
		"inLanguage": language_tag(language),
	}
	# A title with "</script>" must not close the script element.
	return json.dumps(page, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def head_html(path: str, title: str, language: str, base: str | None = None) -> str:
	base = base if base is not None else get_url()
	lines = [f'<link rel="canonical" href="{escape(page_url(path, language, base))}">']
	lines.extend(
		f'<link rel="alternate" hreflang="{escape(link["hreflang"])}" href="{escape(link["href"])}">'
		for link in alternates(path, base)
	)
	lines.append(
		f'<script type="application/ld+json">{structured_data(path, title, language, base)}</script>'
	)
	return "\n".join(lines)


def fill(context, path: str) -> None:
	"""Set the values the public page templates read. The page language is the rendered language."""
	language = page_language(getattr(frappe.local, "lang", None))
	base = get_url()
	context.page_language = language_tag(language)
	context.canonical_url = page_url(path, language, base)
	context.hreflang_links = alternates(path, base)
	context.public_seo_head = head_html(path, context.title or "", language, base)


def sitemap_links(base: str | None = None) -> list[dict]:
	"""One entry for each public page and open language. Each entry lists all language links."""
	base = base if base is not None else get_url()
	return [
		{"loc": page_url(path, code, base), "alternates": alternates(path, base)}
		for path in PUBLIC_PAGES
		for code in open_languages()
	]


def _route(loc: str) -> str:
	return urlsplit(loc).path.strip("/")


def merge_sitemap(stock_links: list[dict], base: str | None = None) -> list[dict]:
	"""Stock entries without the status pages and the public pages, then the language entries."""
	localized = {path.strip("/") for path in PUBLIC_PAGES}
	kept = [link for link in stock_links if _route(link["loc"]) not in STATUS_ROUTES | localized]
	return kept + sitemap_links(base)


def sitemap_xml(links: list[dict]) -> str:
	"""The sitemap document. ``escape`` quotes ``&``, ``<``, ``>`` and both quote marks, so text and
	attribute values stay valid XML."""
	lines = [
		'<?xml version="1.0" encoding="UTF-8"?>',
		'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">',
	]
	for link in links:
		lines.append(f"\t<url>\n\t\t<loc>{escape(link['loc'])}</loc>")
		if link.get("lastmod"):
			lines.append(f"\t\t<lastmod>{escape(str(link['lastmod']))}</lastmod>")
		lines.extend(
			f'\t\t<xhtml:link rel="alternate" hreflang="{escape(alt["hreflang"])}" href="{escape(alt["href"])}"/>'
			for alt in link.get("alternates") or ()
		)
		lines.append("\t</url>")
	lines.append("</urlset>")
	return "\n".join(lines) + "\n"
