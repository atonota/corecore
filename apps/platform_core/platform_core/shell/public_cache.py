# SPDX-License-Identifier: MIT
"""CC-P628 (PUBLIC-11): a publication change clears the cached detail and listing addresses of a page.

Frappe 16 `WebsiteGenerator.clear_cache` (`frappe/website/website_generator.py`) clears only the current
route of a saved `Web Page`. A moved page kept its old address and the parent listing pages kept the old
summary in `website_page::<path>` for up to 30 minutes. This `on_update` and `on_trash` hook of `Web Page`
and `Builder Page` clears those paths with Frappe's `frappe.website.utils.clear_cache(path)`. That call
touches only the current site's cache, so other company sites keep theirs. It never clears the whole
website cache, and a draft edit that was never published clears nothing.
"""

from __future__ import annotations

import frappe

from platform_core.shell.public_page import normalize_public_route

ROOT_LISTING_PATH = "index"


def _is_published(document: object) -> bool:
	return document is not None and str(document.get("published") or 0).strip() not in {"", "0", "false"}


def publication_cache_paths(routes: object) -> list[str]:
	"""Return each page route and its listing paths, from the page up to the site root listing."""
	paths: list[str] = []
	for raw_route in routes:
		route = normalize_public_route(raw_route)
		if route is None:
			continue
		segments = route.split("/")
		for depth in range(len(segments), 0, -1):
			paths.append("/".join(segments[:depth]))
		paths.append(ROOT_LISTING_PATH)
	return list(dict.fromkeys(paths))


def clear_publication_cache(doc, method: str | None = None) -> None:
	"""Clear the website cache of a page whose published state, address or live content changed."""
	before = doc.get_doc_before_save() if method == "on_update" else None
	if not (_is_published(doc) or _is_published(before)):
		return
	paths = publication_cache_paths([doc.get("route"), before.get("route") if before is not None else None])
	from frappe.website.utils import clear_cache

	def clear() -> None:
		"""Clear every affected path of the current site."""
		for path in paths:
			clear_cache(path)

	clear()
	# A request served before the commit may cache the old page again, as Frappe's own clear expects.
	frappe.db.after_commit.add(clear)
