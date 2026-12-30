# SPDX-License-Identifier: MIT
"""CC-P445: guest search of the public help articles in the reader's language.

Contract: `contracts/platform_core-articles.openapi.yaml`. The rules are in
`platform_core.shell.public_articles`.

Only published Frappe Wiki pages open to guests are searched, so the answer never tells that a
team page exists. Each visitor address has its own Frappe limit. The whole site also has a company
limit, so many addresses together cannot flood the search. The search text is not stored.
"""

import frappe
from frappe.rate_limiter import rate_limit

from platform_core.company_rate_limit import company_rate_limit
from platform_core.locale_chain import fallback_chain, is_open_language, resolve_locale_chain
from platform_core.shell.public_articles import (
	DEFAULT_RESULT_COUNT,
	MAX_QUERY_LENGTH,
	MAX_RESULT_COUNT,
	FrappeWikiArticleSource,
	PublicArticleSearch,
)

TRANSLATION_CONTEXT = "platform_core.api.articles"
VISITOR_LIMIT = 30
SITE_LIMIT = 600
WINDOW_SECONDS = 60


def _result_count(limit) -> int:
	if limit in (None, ""):
		return DEFAULT_RESULT_COUNT
	try:
		count = int(limit)
	except (TypeError, ValueError):
		count = 0
	if isinstance(limit, bool) or not 1 <= count <= MAX_RESULT_COUNT:
		frappe.throw(
			frappe._("The result count must be between 1 and {0}.", context=TRANSLATION_CONTEXT).format(
				MAX_RESULT_COUNT
			),
			frappe.ValidationError,
		)
	return count


def _search_text(query) -> str:
	if not isinstance(query, str) or len(query) > MAX_QUERY_LENGTH:
		frappe.throw(
			frappe._("The search text must be at most {0} characters.", context=TRANSLATION_CONTEXT).format(
				MAX_QUERY_LENGTH
			),
			frappe.ValidationError,
		)
	return query


# Public data only: published guest pages. The answer names no person and nothing is written.
@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: frappe-missing-permission
@rate_limit(limit=VISITOR_LIMIT, seconds=WINDOW_SECONDS, ip_based=True, user_based=False, methods=["GET"])
@company_rate_limit(limit=SITE_LIMIT, seconds=WINDOW_SECONDS)
def search_public_articles(query: str = "", language: str | None = None, limit: int | str | None = None) -> dict:
	"""Search the public articles. The reader's language comes first, then the fallback languages."""
	text = _search_text(query)
	count = _result_count(limit)
	# The search text is in the address, so no shared cache may keep the answer.
	frappe.local.response_headers["Cache-Control"] = "no-store"
	if is_open_language(language):
		chain = fallback_chain(language)
	else:
		chain = list(resolve_locale_chain(frappe.session.user).fallback_chain)
	results = PublicArticleSearch(FrappeWikiArticleSource()).search(text, chain, count)
	return {"language": chain[0], "fallback_chain": chain, "results": results}
