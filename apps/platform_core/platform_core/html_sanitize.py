"""G-145: clean user HTML in rich text fields before it is saved (AJA-2282).

Frappe cleans field values in `Document._sanitize_content`. Its `sanitize_html` skips a value
that parses as JSON, so `["<img src=x onerror=alert(1)>"]` was saved as written. A rich text
field renders that value as HTML in the browser.

This hook cleans every rich text field with `always_sanitize=True`, the same call that
`Comment.validate` and `Note.validate` already make. Email bodies are such a field: the
Communication content is a Text Editor field.

The hook keeps Frappe's own exceptions. A field marked "Ignore XSS Filter" stays as written,
for example the Web Page HTML that an administrator writes. Plain text fields are not touched:
they may hold JSON on purpose, and cleaning would change characters such as "<" in it.

Frappe skips the fields of a submitted document that cannot change after submit. This hook
does not copy that rule. The `validate` hook also runs while a document is being submitted, and
docstatus is already 1 at that moment. A client can send a new field value with
`frappe.client.submit`, so every rich text field is cleaned on save and on submit.
`validate` does not run when a submitted document is edited. `sanitize_rich_text_after_submit`
covers that path. On an existing row it cleans only "Allow on Submit" fields, the only ones that
may change there. A table marked "Allow on Submit" may get a new row. Frappe does not clean
that row, so every rich text field of a new row is cleaned.

A value without a tag start is skipped. The cleaner would otherwise turn "a > b" into
"a &gt; b" and break a Markdown quote line. A tag start is "<" followed by a letter or "/".
A comment such as Frappe's "<!-- markdown -->" marker runs no script, so it is not a tag start.
In "<!--><img ...>" the "<i" is still found. Frappe's `has_html_tags` also wants the closing ">". This hook does not: the page
around an unclosed `<img src=x onerror=alert(1) ` would close it with its next ">".
A JSON value with a tag start in it is cleaned.

Markdown Editor fields are covered too. Frappe cleans them like rich text and skips JSON there.
Server code that sets `flags.ignore_validate` or writes with `db_set` skips these hooks, like
every other validate hook.
"""

import re

import frappe
from frappe.utils.html_utils import sanitize_html

RICH_TEXT_FIELDTYPES = ("Text Editor", "HTML Editor", "Markdown Editor")
TAG_START_PATTERN = re.compile(r"<[a-zA-Z/]")


def sanitize_rich_text(doc, method=None):
	"""doc_events["*"]["validate"]: clean rich text fields of the document and its rows."""
	_sanitize_with_rows(doc, only_allow_on_submit=False)


def sanitize_rich_text_after_submit(doc, method=None):
	"""doc_events["*"]["before_update_after_submit"]: clean the fields that may still change."""
	_sanitize_with_rows(doc, only_allow_on_submit=True)


def _sanitize_with_rows(doc, only_allow_on_submit):
	# Like Frappe's own cleaning: app install writes trusted fixture data.
	if frappe.flags.in_install:
		return
	_sanitize_document(doc, only_allow_on_submit)
	saved_row_names = _saved_row_names(doc) if only_allow_on_submit else set()
	for row in doc.get_all_children():
		is_saved_row = (row.doctype, row.name) in saved_row_names
		_sanitize_document(row, only_allow_on_submit and is_saved_row)


def _saved_row_names(doc):
	"""Rows that the document had before this save. Any other row is new."""
	doc_before_save = doc.get_doc_before_save()
	if not doc_before_save:
		return set()
	return {(row.doctype, row.name) for row in doc_before_save.get_all_children()}


def _sanitize_document(doc, only_allow_on_submit):
	for df in doc.meta.get("fields", {"fieldtype": ("in", RICH_TEXT_FIELDTYPES)}):
		if df.get("ignore_xss_filter"):
			continue
		if only_allow_on_submit and not df.get("allow_on_submit"):
			continue
		field_html = doc.get(df.fieldname)
		if not isinstance(field_html, str) or not TAG_START_PATTERN.search(field_html):
			continue
		doc.set(df.fieldname, sanitize_html(field_html, always_sanitize=True))
