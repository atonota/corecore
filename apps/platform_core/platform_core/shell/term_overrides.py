# SPDX-License-Identifier: MIT
"""CC-P304: the shell bootstrap carries the tenant's own terms and their version.

A tenant writes its terms as Frappe `Translation` records of its own site
(`platform_core.api.customization.set_term_override`). Frappe merges the records of the parent
language first and the records of the language itself after them (`frappe/translate.py`,
`get_all_translations`). This module reads the records in the same order.

The version is the digest of every record read: its name, language and last change. A new, a
changed and a deleted record each give a new version. The panel replaces its terms when the
version changes. No build and no deployment runs.

A record change raises the cache version of the site (`hooks.py`, `Translation`). The next
bootstrap of the site then reads the records again. Another site keeps its own records.
"""

import frappe
from frappe.translate import get_parent_language

from platform_core.shell.cache import site_cache
from platform_core.shell.serialization import digest

DOCTYPE = "Translation"
# Terms of one language. The customization endpoint refuses more (`access/term_overrides.py`).
TERM_LIMIT = 200
_FIELDS = ("name", "source_text", "translated_text", "context", "modified")


def read_terms(language: str) -> dict:
	"""The terms of one language on the site that serves this request."""
	parent = get_parent_language(language) if language else None
	codes = [code for code in (parent, language) if code]
	merged: dict[tuple[str, str], str] = {}
	stamps = []
	for code in codes:
		rows = frappe.get_all(
			DOCTYPE,
			filters={"language": code},
			fields=list(_FIELDS),
			order_by="source_text asc, name asc",
			limit=TERM_LIMIT,
		)
		for row in rows:
			# The language itself replaces its parent, as in Frappe.
			merged[(row.source_text, row.context or "")] = row.translated_text
			stamps.append([code, row.name, str(row.modified)])
	overrides = [
		{"source_text": source, "context": context or None, "translated_text": text}
		for (source, context), text in sorted(merged.items())
	]
	return {"language": language, "version": digest([language, stamps]), "overrides": overrides}


def site_terms(language: str) -> dict:
	"""The terms of one language through the site cache. The caller gets its own copy."""
	terms = site_cache.get((DOCTYPE, language), lambda: read_terms(language))
	return {**terms, "overrides": [dict(row) for row in terms["overrides"]]}
