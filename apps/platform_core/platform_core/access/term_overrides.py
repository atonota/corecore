# SPDX-License-Identifier: MIT
"""CC-P304: a tenant writes its own words for the product's terms.

A tenant is its own Frappe site. Frappe's `Translation` record of a site replaces the text of one
source text in one language on that site only (`frappe/translate.py`, `get_user_translations`).
These endpoints write that record. No new table holds the terms.

Only a "Tenant Admin" or a "System Manager" writes and deletes a term (`require_manager`). Every
other caller gets 403. A "Tenant Admin" has no general permission on the `Translation` type, so
the endpoints write the record past the permission check after their own checks.

A critical message never changes (`contracts/critical_messages.json`). The guard below refuses a
critical source text on every path: the endpoint, the REST API, the Desk and data import. The
caller gets 422 and no record is written.

A saved term changes the cache version of the site (`hooks.py`, `Translation`). The next shell
bootstrap of the site then carries the term and a new version. No build runs.
"""

import json
import re
from functools import cache
from pathlib import Path

import frappe
from frappe import _

from platform_core.access import tenant_admin
from platform_core.locale_chain import is_open_language

DOCTYPE = "Translation"
CRITICAL_NAME = "critical_messages.json"
# A term is a short label. The bootstrap carries every term, so its size stays bounded.
TEXT_LENGTH = 140
# Terms of one language. The shell bootstrap reads the same number (`shell/term_overrides.py`).
TERM_LIMIT = 200
TRANSLATION_CONTEXT = "platform_core.terms"
# Characters that start HTML markup or an HTML entity.
_MARKUP = re.compile(r"[<>&]")


class TermOverrideRefused(frappe.ValidationError):
	"""The term names a critical message, an unknown language, or a text out of bounds."""

	http_status_code = 422


def _contract_path(name: str) -> Path:
	here = Path(__file__).resolve()
	# In the image the contracts sit in the app folder. In the repository they sit at the root.
	for root in (here.parents[2], here.parents[4]):
		candidate = root / "contracts" / name
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(name)


@cache
def critical_sources() -> frozenset[str]:
	"""The Frappe source texts of the critical messages. Frappe uses the source text as the key."""
	contract = json.loads(_contract_path(CRITICAL_NAME).read_text(encoding="utf-8"))
	return frozenset(
		place["source"].strip()
		for message in contract["messages"]
		for place in message.get("used_in", [])
		if place.get("surface") == "backend" and isinstance(place.get("source"), str)
	)


def is_critical(source_text) -> bool:
	return isinstance(source_text, str) and source_text.strip() in critical_sources()


def _refuse(message: str) -> None:
	frappe.throw(message, TermOverrideRefused, title=_("Not saved", context=TRANSLATION_CONTEXT))


def guard_translation(doc, method=None, *args, **kwargs) -> None:
	"""A critical message keeps its text on every path, for every caller."""
	if is_critical(doc.source_text):
		_refuse(_("A critical message cannot get another text.", context=TRANSLATION_CONTEXT))


# The message for an empty required text. Each message is a whole sentence for the translators.
_EMPTY = {
	"source_text": lambda: _("Enter the source text.", context=TRANSLATION_CONTEXT),
	"translated_text": lambda: _("Enter the translated text.", context=TRANSLATION_CONTEXT),
}


def _text(raw, field: str, required: bool = True) -> str | None:
	if raw is None or (isinstance(raw, str) and not raw.strip()):
		if required:
			_refuse(_EMPTY[field]())
		return None
	if not isinstance(raw, str):
		_refuse(_("Send every text of the term as plain text.", context=TRANSLATION_CONTEXT))
	text = raw.strip()
	# Frappe puts a translated text into HTML in many places. A term is plain text only.
	if _MARKUP.search(text):
		_refuse(_("A text of the term cannot contain the characters < > or &.", context=TRANSLATION_CONTEXT))
	if len(text) > TEXT_LENGTH:
		_refuse(
			_("A text of the term can have at most {0} characters.", context=TRANSLATION_CONTEXT).format(
				TEXT_LENGTH
			)
		)
	return text


def _language(raw) -> str:
	# Empty means the language of this request, the same language the shell bootstrap uses.
	language = _text(raw, "language", required=False) or frappe.local.lang
	if not is_open_language(language) or not frappe.db.exists("Language", {"name": language, "enabled": 1}):
		_refuse(_("The language {0} is not open on this site.", context=TRANSLATION_CONTEXT).format(language))
	return language


def _filters(language: str, source_text: str, context: str | None) -> dict:
	# Frappe reads an empty context and a missing context the same way.
	return {
		"language": language,
		"source_text": source_text,
		"context": context if context else ["is", "not set"],
	}


def _names(language: str, source_text: str, context: str | None) -> list[str]:
	# list-limit: one source text of one language. Only the Desk can add more than one record.
	rows = frappe.get_all(
		DOCTYPE,
		filters=_filters(language, source_text, context),
		fields=["name", "source_text", "context"],
		order_by="name asc",
	)
	# The database compares text without case. Frappe's key is the exact text.
	return [row.name for row in rows if row.source_text == source_text and (row.context or None) == context]


def _project(doc) -> dict:
	return {
		"language": doc.language,
		"source_text": doc.source_text,
		"translated_text": doc.translated_text,
		"context": doc.context or None,
	}


def list_term_overrides(language: str | None = None) -> dict:
	"""The terms of one language on this site."""
	tenant_admin.require_manager()
	language = _language(language)
	rows = frappe.get_all(
		DOCTYPE,
		filters={"language": language},
		fields=["language", "source_text", "translated_text", "context"],
		order_by="source_text asc, name asc",
		limit=TERM_LIMIT,
	)
	return {"language": language, "limit": TERM_LIMIT, "terms": [_project(row) for row in rows]}


def set_term_override(source_text, translated_text, language=None, context=None) -> dict:
	"""Adds or changes the text of one source text in one language."""
	tenant_admin.require_manager()
	source = _text(source_text, "source_text")
	if is_critical(source):
		_refuse(_("A critical message cannot get another text.", context=TRANSLATION_CONTEXT))
	target = _text(translated_text, "translated_text")
	language = _language(language)
	context = _text(context, "context", required=False)
	names = _names(language, source, context)
	if names:
		doc = frappe.get_doc(DOCTYPE, names[0])
	else:
		if frappe.db.count(DOCTYPE, {"language": language}) >= TERM_LIMIT:
			_refuse(
				_("A language can have at most {0} terms.", context=TRANSLATION_CONTEXT).format(TERM_LIMIT)
			)
		doc = frappe.new_doc(DOCTYPE)
		doc.update({"language": language, "source_text": source, "context": context})
	doc.translated_text = target
	doc.contributed = 0
	# ignore-permissions: require_manager, the critical message check and the text checks above decide the right.
	doc.save(ignore_permissions=True)
	# Two records of one key leave the result to chance. The saved record stays alone.
	for name in names[1:]:
		# ignore-permissions: the duplicate has the same key as the record require_manager allowed above.
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
	return _project(doc)


def remove_term_override(source_text, language=None, context=None) -> dict:
	"""Deletes the text of one source text. The product text shows again."""
	tenant_admin.require_manager()
	source = _text(source_text, "source_text")
	language = _language(language)
	context = _text(context, "context", required=False)
	names = _names(language, source, context)
	if not names:
		frappe.throw(
			_("The term has no text of its own.", context=TRANSLATION_CONTEXT), frappe.DoesNotExistError
		)
	for name in names:
		# ignore-permissions: require_manager and the text checks above decide the right.
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
	return {"language": language, "source_text": source, "context": context}
