# SPDX-License-Identifier: MIT
"""CC-P622 (PUBLIC-05): explicit field allowlist of the public page projection.

A record field reaches the publication only when it is listed here, carries no secret and has no
Frappe field permission (`permlevel > 0`). The same rule applies to the rows of a listed child table,
so a field added to the page model or to its `Web Page Block` rows stays out until it is listed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

# Only these record fields may reach the projection. New and custom fields stay out until they are listed.
PROJECTED_RECORD_FIELDS = frozenset({
	"name", "route", "language", "locale", "title", "page_title", "content_type", "dynamic_template", "page_blocks",
	"main_section", "main_section_html", "main_section_md", "blocks", "meta_title", "meta_description", "meta_image",
})
# Only these child table row fields may reach the projection (`Web Page` -> `page_blocks`).
PROJECTED_CHILD_FIELDS = frozenset({"name", "web_template", "web_template_values", "hide_block"})
# Visibility flags are never projected. They stay to keep a hidden row hidden.
CHILD_VISIBILITY_FIELDS = frozenset({"hide_block"})
TABLE_FIELDTYPES = frozenset({"Table", "Table MultiSelect"})

SECRET_FIELD_PATTERN = re.compile(
	r"(^|_|-)(password|passwd|pwd|passphrase|secret|secrets|secretkey|clientsecret|token|accesstoken"
	r"|key|keys|apikey|credential|credentials|authorization|otp|signature|salt|cookie|sid|pem)($|_|-)"
)


def is_secret_public_field(fieldname: str, fieldtype: str | None = None) -> bool:
	"""Return True when a field name or Frappe fieldtype carries credentials or internal secrets."""
	if fieldtype == "Password":
		return True
	lowered = (fieldname or "").strip().lower()
	return not lowered or lowered.startswith("_") or bool(SECRET_FIELD_PATTERN.search(lowered))


def _field_rules(meta: object) -> tuple[dict[str, object], set[str]]:
	"""Return field metas by name and the names closed by Frappe field permission."""
	by_name: dict[str, object] = {}
	closed: set[str] = set()
	for field_meta in getattr(meta, "fields", None) or ():
		fname = getattr(field_meta, "fieldname", None)
		if isinstance(fname, str):
			by_name[fname] = field_meta
			permlevel = getattr(field_meta, "permlevel", 0) or 0
			if not isinstance(permlevel, int) or permlevel > 0:
				closed.add(fname)
	return by_name, closed


def _allowed(raw_fields: Mapping[str, object], allowed: frozenset[str], meta: object, keep: frozenset[str] = frozenset()) -> dict[str, object]:
	by_name, closed = _field_rules(meta)
	return {
		field_key: field_entry
		for field_key, field_entry in raw_fields.items()
		if field_key in allowed
		and (field_key in keep or field_key not in closed)
		and not is_secret_public_field(field_key, str(getattr(by_name.get(field_key), "fieldtype", "") or ""))
	}


def public_source_fields(fields: frozenset[str], meta: object) -> frozenset[str]:
	"""Check source names, types and permission levels before mapping them to public names."""
	masked = {field.fieldname for field in getattr(meta, "fields", ()) if getattr(field, "mask", None)}
	return frozenset(_allowed(dict.fromkeys(fields), fields, meta)).difference(masked)


def _strip_child_rows(raw_rows: object, child_meta: object) -> object:
	if not isinstance(raw_rows, list | tuple):
		return raw_rows
	stripped: list[dict[str, object]] = []
	for row in raw_rows:
		row_dict = row.as_dict() if callable(getattr(row, "as_dict", None)) else row
		if isinstance(row_dict, Mapping):
			stripped.append(_allowed(row_dict, PROJECTED_CHILD_FIELDS, child_meta, CHILD_VISIBILITY_FIELDS))
	return stripped


def strip_secret_document_fields(
	raw_fields: Mapping[str, object], meta: object = None, child_meta: Callable[[str], object] | None = None
) -> dict[str, object]:
	"""Return the listed fields of `raw_fields` without `Password`, permission-level and secret keys.

	`child_meta` returns the meta of a child DocType, or None when it is not installed.
	"""
	projected = _allowed(raw_fields, PROJECTED_RECORD_FIELDS, meta)
	by_name, _closed = _field_rules(meta)
	for field_key in list(projected):
		field_meta = by_name.get(field_key)
		if getattr(field_meta, "fieldtype", None) in TABLE_FIELDTYPES or isinstance(projected[field_key], list | tuple):
			child_doctype = getattr(field_meta, "options", None)
			found_meta = child_meta(child_doctype) if callable(child_meta) and isinstance(child_doctype, str) and child_doctype else None
			projected[field_key] = _strip_child_rows(projected[field_key], found_meta)
	return projected
