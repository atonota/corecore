# SPDX-License-Identifier: MIT
"""CC-P714: permitted Corecore data for Frappe Builder components.

Frappe Builder (MIT, checked at commit f691d236, `frappe >=15.121.3,<18`) calls every function listed in
the open `builder_page_data` hook with the `Builder Page` and stores the result under the App name. A
Builder Component then binds `platform_core.<source_key>.items` in a list repeater and
`platform_core.<source_key>.item` on a detail page.

The source App owns its data and its field mapping. A source registered in `public_page_providers`
(CC-P631) opts in with `builder_fields` (`{"public_key": "source_field"}`), optional `builder_key`
(the public key matched against the route variable of the same name) and `builder_records()`. The
mapping lives in the source, so a design update of the component keeps the same keys and values.

Sources of a closed App are missing from the registry. Records that are not published or are private
never leave the adapter. A page that is not published gets data only for a user who may edit it.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe

from platform_core.shell.public_page import PRIVATE_RECORD_FLAGS, _truthy_flag, sanitize_block_properties
from platform_core.shell.public_sources import registered_public_sources

BUILDER_PAGE_DOCTYPE = "Builder Page"
MAX_BUILDER_RECORDS = 200


def _is_exportable(record: object) -> bool:
	"""Only a published, non-private record may reach a public page."""
	if not isinstance(record, Mapping) or not _truthy_flag(record.get("published")):
		return False
	return not any(_truthy_flag(record.get(flag)) for flag in PRIVATE_RECORD_FLAGS)


def _project(record: Mapping[str, object], field_map: Mapping[str, str]) -> dict[str, object]:
	"""Rename source fields to their public keys and keep only safe public scalars."""
	renamed = {public_key: record.get(source_field) for public_key, source_field in field_map.items()}
	return sanitize_block_properties(renamed)


def _source_data(provider: object) -> dict[str, object] | None:
	field_map = getattr(provider, "builder_fields", None)
	read_records = getattr(provider, "builder_records", None)
	if not isinstance(field_map, Mapping) or not field_map or not callable(read_records):
		return None
	field_map = {key: field for key, field in field_map.items() if isinstance(key, str) and isinstance(field, str)}
	items = [
		_project(record, field_map)
		for record in (read_records() or ())[:MAX_BUILDER_RECORDS]
		if _is_exportable(record)
	]
	key = getattr(provider, "builder_key", None)
	wanted = frappe.form_dict.get(key) if isinstance(key, str) and key in field_map else None
	match = next((entry for entry in items if wanted not in (None, "") and entry.get(key) == wanted), None)
	return {"items": items, "item": match}


def _may_see(page: object) -> bool:
	if _truthy_flag(getattr(page, "published", None)):
		return True
	return bool(frappe.has_permission(BUILDER_PAGE_DOCTYPE, "write", user=frappe.session.user))


def builder_page_data(page: object) -> dict[str, object]:
	"""`builder_page_data` hook: mapped published records of each open source that opts in."""
	if not _may_see(page):
		return {}
	page_data: dict[str, object] = {}
	for source_key, provider in registered_public_sources().items():
		source_data = _source_data(provider)
		if source_data is not None:
			page_data[source_key] = source_data
	return page_data
