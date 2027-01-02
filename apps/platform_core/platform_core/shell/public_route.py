# SPDX-License-Identifier: MIT
"""A published public page address is unique within its language and company site (CC-P621, PUBLIC-04).

The `validate` hook runs on Web Page and Builder Page after the Frappe controller has set the route.
Each company site has its own database, so another site may always reuse a route. Inside one site a
published record conflicts with another published record when both normalize to the same route, carry the same language tag and may be served to the same organization. A record without a
language serves the site's default language. A record without an organization is served to every
organization. Drafts and cancelled records never conflict. The message names no other record, so a
writer without read permission learns nothing about it. No separate address registry is kept.

CC-P749: Web Page and Builder Page share one owner per site and route. Frappe runs custom
`page_renderer` hooks, such as frappe/builder, before `DocumentPage`, so two builders on one route would
serve different pages on the website and the headless contract. Either builder therefore conflicts with
the other. Drafts stay private in both and never take a route. No record is copied between them.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe

from platform_core.locale_chain import parse_language_tag
from platform_core.shell.public_page import (
	BUILDER_PAGE_DOCTYPE,
	WEB_PAGE_DOCTYPE,
	FrappePublicPageSiteGateway,
	normalize_public_route,
)

TRANSLATION_CONTEXT = "platform_core.shell.public_route"
SHARED_ROUTE_DOCTYPES = (WEB_PAGE_DOCTYPE, BUILDER_PAGE_DOCTYPE)
ROUTE_TAKEN_MESSAGE = "This public page address is already published in this language. Choose another address or language."


def _is_published(record: Mapping[str, object]) -> bool:
	flag = record.get("published")
	if isinstance(flag, str):
		flag = flag.strip().lower() in {"1", "true", "yes"}
	return bool(flag) and record.get("docstatus") != 2


def public_route_key(record: Mapping[str, object], default_tag: str) -> tuple[str, str] | None:
	"""Return `(normalized route, language tag)` of a published record, or None when it has no public address."""
	route = normalize_public_route(record.get("route"))
	if route is None or not _is_published(record):
		return None
	raw_lang = record.get("language") or record.get("locale")
	parsed = parse_language_tag(raw_lang if isinstance(raw_lang, str) and raw_lang.strip() else default_tag)
	language = parsed[0].partition("-u-")[0] if parsed is not None else str(raw_lang).strip().lower()
	return route, language


def _organization(record: Mapping[str, object]) -> str:
	raw_org = record.get("organization")
	return raw_org.strip() if isinstance(raw_org, str) else ""


def find_route_conflict(doctype: str, record: Mapping[str, object], gateway: FrappePublicPageSiteGateway) -> bool:
	"""Return True when another published record holds the same address, language and organization.

	A Web Page and a Builder Page compete for the same route. Other DocTypes only check themselves.
	"""
	default_tag = gateway.default_language_tag()
	key = public_route_key(record, default_tag)
	if key is None:
		return False
	own_name, own_org = record.get("name"), _organization(record)
	doctypes = SHARED_ROUTE_DOCTYPES if doctype in SHARED_ROUTE_DOCTYPES else (doctype,)
	for other_doctype in doctypes:
		for other in gateway.list_records(other_doctype, key[0]):
			if own_name and other_doctype == doctype and other.get("name") == own_name:
				continue
			other_org = _organization(other)
			if public_route_key(other, default_tag) == key and (not own_org or not other_org or own_org == other_org):
				return True
	return False


def validate_unique_public_route(doc: object, method: str | None = None) -> None:
	"""`doc_events` validate hook: refuse a published address already used in the same language and site."""
	record = doc.as_dict() if callable(getattr(doc, "as_dict", None)) else {
		key: doc.get(key) for key in ("name", "route", "published", "docstatus", "language", "locale", "organization")
	}
	doctype = getattr(doc, "doctype", None) or record.get("doctype")
	if find_route_conflict(str(doctype), record, FrappePublicPageSiteGateway()):
		frappe.throw(frappe._(ROUTE_TAKEN_MESSAGE, context=TRANSLATION_CONTEXT), frappe.ValidationError)
