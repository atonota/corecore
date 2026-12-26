"""Terms acceptance record: terms version, country, shown language and text digest (AJA-1781, CC-P294).

The record shape is `contracts/terms_acceptance.schema.json` (AJA-1776). The open languages come
from `contracts/locales.json`. This module keeps no language list of its own.

- A published `PLT Terms Version` is one text for one country (`jurisdiction`) and one language
  (`locale`). Its `document_type` names the kind of text. The server stores the SHA-256 digest of
  the text. A published version is never changed or deleted.
- `select_terms` picks the text by country and language. If the language has no text in the
  country, it picks the `en-GB` text of that country.
- A new acceptance writes a new `PLT Terms Acceptance` record. An old record is never changed
  or deleted, so it keeps showing the version that the user accepted.
- `shown_locale` is the language of the text on the screen. The account language of the user is a
  separate value and never fills this field.
- The client names the version, country and language it showed. A version that is not published
  for that country and language is refused with HTTP 422, and no record is written. A stored text
  whose digest no longer matches is refused too, so the record keeps only a true digest.
"""

import json
import re
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import frappe
from frappe import _

from platform_core.identity.doctype.plt_terms_version.plt_terms_version import text_digest

ACCEPTANCE_DOCTYPE = "PLT Terms Acceptance"
VERSION_DOCTYPE = "PLT Terms Version"
SCHEMA_NAME = "terms_acceptance.schema.json"
LOCALES_NAME = "locales.json"
LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
JURISDICTION = re.compile(r"^[A-Z]{2}$")
FALLBACK_LOCALE = "en-GB"
DOCUMENT_TYPES = ("terms_of_use", "data_processing_agreement", "imprint", "accessibility_statement")
FIELDS = ("terms_id", "terms_version", "jurisdiction", "shown_locale", "text_sha256", "user", "accepted_at")
VERSION_FIELDS = (
	"name",
	"terms_id",
	"terms_version",
	"jurisdiction",
	"locale",
	"document_type",
	"text",
	"text_sha256",
)


class TermsAcceptanceRefused(frappe.ValidationError):
	"""The acceptance names an unknown text, an unknown version or a closed language."""

	http_status_code = 422


def _contract_path(name: str) -> Path:
	here = Path(__file__).resolve()
	# In the image the contracts sit in the app folder. In the repository they sit at the root.
	for root in (here.parents[2], here.parents[4]):
		candidate = root / "contracts" / name
		if candidate.is_file():
			return candidate
	raise FileNotFoundError(name)


def contract_file() -> Path:
	return _contract_path(SCHEMA_NAME)


@cache
def open_languages() -> frozenset[str]:
	locales = json.loads(_contract_path(LOCALES_NAME).read_text(encoding="utf-8"))
	return frozenset(locales["open_languages"])


def _text(raw_text: Any) -> str:
	return raw_text.strip() if isinstance(raw_text, str) else ""


def _refuse(message: str) -> None:
	"""Refuse with a message that the caller already translated."""
	frappe.throw(message, TermsAcceptanceRefused)


def _is_open_locale(locale: Any) -> bool:
	return isinstance(locale, str) and bool(LOCALE.match(locale)) and locale.split("-")[0] in open_languages()


def publish_version(
	terms_id: str, terms_version: str, *, jurisdiction: str, locale: str, document_type: str, text: str
):
	"""Publish one text of a binding document for one country and one language.

	Publishing the same text again returns the old record. A different text under a published
	version is refused, so the published text and its digest never change.
	"""
	values = {
		"terms_id": _text(terms_id),
		"terms_version": _text(terms_version),
		"jurisdiction": jurisdiction,
		"locale": locale,
	}
	if not values["terms_id"] or not values["terms_version"]:
		_refuse(_("Enter the terms id and the terms version.", context="platform_core.identity"))
	if not isinstance(jurisdiction, str) or not JURISDICTION.match(jurisdiction):
		_refuse(_("The country of the terms is not valid.", context="platform_core.identity"))
	if not _is_open_locale(locale):
		_refuse(_("The terms are not offered in this language.", context="platform_core.identity"))
	if document_type not in DOCUMENT_TYPES:
		_refuse(_("The document type of the terms is not valid.", context="platform_core.identity"))
	if not isinstance(text, str) or not text.strip():
		_refuse(_("Enter the text of the terms.", context="platform_core.identity"))
	name = frappe.db.exists(VERSION_DOCTYPE, values)
	if name:
		old = frappe.get_doc(VERSION_DOCTYPE, name)
		if old.document_type != document_type or old.text_sha256 != text_digest(text):
			_refuse(
				_(
					"This terms version is already published with another text. Publish a new version.",
					context="platform_core.identity",
				)
			)
		return old
	# ignore-permissions: server-side helper with no endpoint; the DocType grants only read, so the insert skips the role check.
	return frappe.get_doc(
		{"doctype": VERSION_DOCTYPE, **values, "document_type": document_type, "text": text}
	).insert(ignore_permissions=True)


def _newest(filters: dict[str, str]) -> dict[str, Any] | None:
	"""The newest published version that matches the filters, or None."""
	rows = frappe.get_all(
		VERSION_DOCTYPE, filters=filters, fields=list(VERSION_FIELDS), order_by="creation desc", limit=1
	)
	return rows[0] if rows else None


def select_terms(terms_id: Any, jurisdiction: Any, locale: Any) -> dict[str, str]:
	"""The newest published text for the country, in the language of the user or else in en-GB.

	The language is tried as given, then by its base language (for example `tr` for `tr-TR`).
	If neither has a text in the country, the `en-GB` text of the country is returned. The returned
	`locale` is the language of the returned text, so the caller shows and records that language.
	"""
	terms_id = _text(terms_id)
	if not terms_id or not isinstance(jurisdiction, str) or not JURISDICTION.match(jurisdiction):
		_refuse(_("The country of the terms is not valid.", context="platform_core.identity"))
	wanted = [locale, locale.split("-")[0]] if _is_open_locale(locale) else []
	for candidate in dict.fromkeys([*wanted, FALLBACK_LOCALE]):
		row = _newest({"terms_id": terms_id, "jurisdiction": jurisdiction, "locale": candidate})
		if row:
			return {field: row[field] for field in VERSION_FIELDS if field != "name"}
	_refuse(_("No terms are published for this country.", context="platform_core.identity"))


def accept(terms_id: Any, terms_version: Any, shown_locale: Any, subject: Any, *, jurisdiction: Any):
	"""Write a new acceptance record with the digest of the shown text.

	Raise TermsAcceptanceRefused for an unknown version, country or language, and for a stored text
	whose digest no longer matches the published digest.
	"""
	terms_id, terms_version, subject = _text(terms_id), _text(terms_version), _text(subject)
	if not subject:
		_refuse(_("The user who accepted the terms is missing.", context="platform_core.identity"))
	if not isinstance(shown_locale, str) or not LOCALE.match(shown_locale):
		_refuse(_("The language of the shown terms is not valid.", context="platform_core.identity"))
	if shown_locale.split("-")[0] not in open_languages():
		_refuse(_("The terms are not offered in this language.", context="platform_core.identity"))
	if not isinstance(jurisdiction, str) or not JURISDICTION.match(jurisdiction):
		_refuse(_("The country of the terms is not valid.", context="platform_core.identity"))
	version = None
	if terms_id and terms_version:
		version = _newest(
			{
				"terms_id": terms_id,
				"terms_version": terms_version,
				"jurisdiction": jurisdiction,
				"locale": shown_locale,
			}
		)
	if not version:
		_refuse(_("This terms version is not published.", context="platform_core.identity"))
	if not version.text_sha256 or text_digest(version.text or "") != version.text_sha256:
		_refuse(
			_("The stored terms text does not match its published digest.", context="platform_core.identity")
		)
	accepted_at = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
	# ignore-permissions: server-side helper with no endpoint; subject, language, country, published version and text digest are checked above.
	return frappe.get_doc(
		{
			"doctype": ACCEPTANCE_DOCTYPE,
			"terms_id": terms_id,
			"terms_version": terms_version,
			"jurisdiction": jurisdiction,
			"shown_locale": shown_locale,
			"text_sha256": version.text_sha256,
			"user": subject,
			"accepted_at": accepted_at,
		}
	).insert(ignore_permissions=True)


def record(name: str) -> dict[str, str]:
	"""An acceptance in the shape of `contracts/terms_acceptance.schema.json`."""
	row = frappe.db.get_value(ACCEPTANCE_DOCTYPE, name, FIELDS, as_dict=True)
	if not row:
		raise frappe.DoesNotExistError(name)
	return {"acceptance_id": name, **{field: row[field] for field in FIELDS}}
