# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
# Turkish document texts use the dotless letter on purpose.
"""Documents for an outside recipient in the recipient's language (CC-P281).

An outside recipient is not a site user, so `User.language` cannot name its language. The caller
passes a `CounterpartyProfile` instead. The profile carries the recipient's email, language tag
and region.

The document language follows this order:

1. The recipient's language, when this module has document texts for it.
2. The tenant language (`System Settings.language`). The result then carries a warning.
3. English, when the tenant language has no document texts either. This adds a warning too.

The sender's language never takes part. The service has no input for it.

In the bilingual mode every text stands in two columns: the tenant language and the recipient
language. The tenant setting `column_order` picks which column comes first. Every document states
its legally binding language in each of its languages. The tenant setting `legal_language` names
it. When the setting is empty or names a language the document does not carry, the binding
language is the tenant column of a bilingual document, else the document's only language.

Amounts are decimal text. They are copied and written in the column language's number style,
never recalculated. A float never takes part.

Out of scope: this module sends no email and adds no electronic signature.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any, Protocol

TENANT_FIRST = "tenant_first"
COUNTERPARTY_FIRST = "counterparty_first"
COLUMN_ORDERS = (TENANT_FIRST, COUNTERPARTY_FIRST)
SINGLE = "single"
BILINGUAL = "bilingual"
MODES = (SINGLE, BILINGUAL)
FALLBACK_LANGUAGE = "en"

# Site config key of the tenant document settings. Example:
# {"counterparty_document": {"column_order": "counterparty_first", "legal_language": "tr"}}
SITE_CONFIG_KEY = "counterparty_document"

# Warning codes. The caller shows them to the sender. They never enter the document.
LANGUAGE_UNKNOWN = "counterparty_language_unknown"
LANGUAGE_UNSUPPORTED = "counterparty_language_unsupported"
TENANT_LANGUAGE_UNSUPPORTED = "tenant_language_unsupported"
SAME_LANGUAGE = "bilingual_same_language"
TEXT_NOT_TRANSLATED = "text_not_translated"
LEGAL_LANGUAGE_NOT_IN_DOCUMENT = "legal_language_not_in_document"

# Document texts per language. A language without an entry here cannot be a document language.
TEXTS: dict[str, dict[str, str]] = {
	"tr": {
		"quote": "Teklif",
		"number": "Teklif numarası",
		"issued_on": "Tarih",
		"valid_until": "Geçerlilik tarihi",
		"recipient": "Alıcı",
		"line": "Kalem",
		"net": "Ara toplam",
		"tax": "Vergi",
		"gross": "Genel toplam",
		"tax_unknown": "Hesaplanmadı",
		"legal": "Bu belgenin hukuken geçerli dili {language}.",
	},
	"en": {
		"quote": "Quote",
		"number": "Quote number",
		"issued_on": "Date",
		"valid_until": "Valid until",
		"recipient": "Recipient",
		"line": "Item",
		"net": "Subtotal",
		"tax": "Tax",
		"gross": "Total",
		"tax_unknown": "Not calculated",
		"legal": "The legally binding language of this document is {language}.",
	},
	"de": {
		"quote": "Angebot",
		"number": "Angebotsnummer",
		"issued_on": "Datum",
		"valid_until": "Gültig bis",
		"recipient": "Empfänger",
		"line": "Position",
		"net": "Zwischensumme",
		"tax": "Steuer",
		"gross": "Gesamtbetrag",
		"tax_unknown": "Nicht berechnet",
		"legal": "Die rechtlich verbindliche Sprache dieses Dokuments ist {language}.",
	},
}
# LANGUAGE_NAMES[written in][named language]
LANGUAGE_NAMES = {
	"tr": {"tr": "Türkçe", "en": "İngilizce", "de": "Almanca"},
	"en": {"tr": "Turkish", "en": "English", "de": "German"},
	"de": {"tr": "Türkisch", "en": "Englisch", "de": "Deutsch"},
}
# The legal sentence needs the predicate form in Turkish. Example: "Türkçedir".
LEGAL_NAMES = {
	"tr": {"tr": "Türkçedir", "en": "İngilizcedir", "de": "Almancadır"},
	"en": LANGUAGE_NAMES["en"],
	"de": LANGUAGE_NAMES["de"],
}
MONTHS = {
	"tr": (
		"Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
		"Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
	),
	"en": (
		"January", "February", "March", "April", "May", "June",
		"July", "August", "September", "October", "November", "December",
	),
	"de": (
		"Januar", "Februar", "März", "April", "Mai", "Juni",
		"Juli", "August", "September", "Oktober", "November", "Dezember",
	),
}  # fmt: skip
# language -> (thousands separator, decimal separator)
NUMBER_STYLE = {"tr": (".", ","), "en": (",", "."), "de": (".", ",")}
DATE_STYLE = {"tr": "{day} {month} {year}", "en": "{day} {month} {year}", "de": "{day}. {month} {year}"}

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*")
_REGION = re.compile(r"[A-Za-z]{2}")
_AMOUNT = re.compile(r"-?\d+(?:\.\d+)?")
_CURRENCY = re.compile(r"[A-Z]{3}")


@dataclass(frozen=True, slots=True)
class CounterpartyProfile:
	"""An outside recipient: email, BCP 47 language tag and ISO 3166 region.

	`language` and `region` may be None when they are not known. A tag such as "de-AT" also
	gives the region when no region is passed.
	"""

	email: str
	language: str | None = None
	region: str | None = None

	def __post_init__(self) -> None:
		if not isinstance(self.email, str) or not _EMAIL.fullmatch(self.email.strip()):
			raise ValueError("email: a valid email address is required")
		object.__setattr__(self, "email", self.email.strip().lower())
		tag = _language_tag(self.language)
		object.__setattr__(self, "language", tag)
		region = _region(self.region)
		if region is None and tag is not None:
			region = next((part for part in tag.split("-")[1:] if len(part) == 2 and part.isalpha()), None)
		object.__setattr__(self, "region", region)

	@property
	def base_language(self) -> str | None:
		"""The primary language subtag. Example: "de" for "de-AT"."""
		return None if self.language is None else self.language.split("-")[0]

	def to_dict(self) -> dict[str, str | None]:
		return {"email": self.email, "language": self.language, "region": self.region}

	@classmethod
	def from_dict(cls, stored: Mapping[str, Any]) -> CounterpartyProfile:
		return cls(email=stored.get("email"), language=stored.get("language"), region=stored.get("region"))


def _language_tag(raw: Any) -> str | None:
	if raw is None or (isinstance(raw, str) and not raw.strip()):
		return None
	if not isinstance(raw, str) or not _LANGUAGE_TAG.fullmatch(raw.strip().replace("_", "-")):
		raise ValueError("language: a BCP 47 language tag is required")
	parts = raw.strip().replace("_", "-").split("-")
	normalized = [parts[0].lower()]
	for part in parts[1:]:
		if len(part) == 2 and part.isalpha():
			normalized.append(part.upper())
		elif len(part) == 4 and part.isalpha():
			normalized.append(part.title())
		else:
			normalized.append(part.lower())
	return "-".join(normalized)


def _region(raw: Any) -> str | None:
	if raw is None or (isinstance(raw, str) and not raw.strip()):
		return None
	if not isinstance(raw, str) or not _REGION.fullmatch(raw.strip()):
		raise ValueError("region: a two letter ISO 3166 region is required")
	return raw.strip().upper()


@dataclass(frozen=True, slots=True)
class TenantDocumentSettings:
	"""Document settings of the tenant site."""

	language: str | None
	column_order: str = TENANT_FIRST
	legal_language: str | None = None

	def __post_init__(self) -> None:
		if self.column_order not in COLUMN_ORDERS:
			raise ValueError(f"column_order must be one of {COLUMN_ORDERS}")


class TenantSettingsSource(Protocol):
	def document_settings(self) -> TenantDocumentSettings: ...


class SiteDocumentSettings:
	"""Reads the tenant settings of the current Frappe site."""

	def document_settings(self) -> TenantDocumentSettings:
		import frappe

		configured = frappe.get_site_config().get(SITE_CONFIG_KEY) or {}
		if not isinstance(configured, Mapping):
			configured = {}
		return TenantDocumentSettings(
			language=frappe.db.get_single_value("System Settings", "language"),
			column_order=configured.get("column_order") or TENANT_FIRST,
			legal_language=configured.get("legal_language") or None,
		)


@dataclass(frozen=True, slots=True)
class DocumentWarning:
	code: str
	detail: str = ""


@dataclass(frozen=True, slots=True)
class DocumentRow:
	"""One row. `texts` and `values` have one cell per document language, in column order."""

	key: str
	texts: tuple[str, ...]
	values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CounterpartyDocument:
	document_type: str
	number: str
	recipient: str
	language: str
	languages: tuple[str, ...]
	legal_language: str
	rows: tuple[DocumentRow, ...]
	warnings: tuple[DocumentWarning, ...]
	html: str

	@property
	def bilingual(self) -> bool:
		return len(self.languages) == 2


def _base(raw: Any) -> str | None:
	if not isinstance(raw, str) or not raw.strip():
		return None
	return raw.strip().replace("_", "-").split("-")[0].lower()


def format_amount(raw: Any, language: str) -> str:
	"""Write decimal text in the language's number style. Example: 1234.50 -> 1.234,50 in de."""
	if isinstance(raw, float) or not isinstance(raw, str) or not _AMOUNT.fullmatch(raw):
		raise ValueError("amounts must be decimal text")
	try:
		Decimal(raw)
	except InvalidOperation as error:  # pragma: no cover - the pattern already checks the text
		raise ValueError("amounts must be decimal text") from error
	sign = "-" if raw.startswith("-") else ""
	whole, _dot, fraction = raw.lstrip("-").partition(".")
	thousands, decimal_mark = NUMBER_STYLE[language]
	groups = []
	while len(whole) > 3:
		groups.insert(0, whole[-3:])
		whole = whole[:-3]
	groups.insert(0, whole)
	text = sign + thousands.join(groups)
	return f"{text}{decimal_mark}{fraction}" if fraction else text


def format_day(day: date, language: str, region: str | None = None) -> str:
	"""Write a calendar day in the language. Example: 26. Dezember 2026 in de."""
	month = MONTHS[language][day.month - 1]
	if language == "en" and region == "US":
		return f"{month} {day.day}, {day.year}"
	return DATE_STYLE[language].format(day=day.day, month=month, year=day.year)


class CounterpartyDocumentService:
	"""Builds documents for an outside recipient from the recipient's profile."""

	def __init__(self, settings: TenantSettingsSource | None = None) -> None:
		self._settings = settings or SiteDocumentSettings()

	def render_quote(
		self,
		quote: Mapping[str, Any],
		recipient: CounterpartyProfile,
		*,
		mode: str = SINGLE,
	) -> CounterpartyDocument:
		"""Return the quote for `recipient`. Writes nothing and sends nothing."""
		if not isinstance(recipient, CounterpartyProfile):
			raise TypeError("recipient must be a CounterpartyProfile")
		if mode not in MODES:
			raise ValueError(f"mode must be one of {MODES}")
		settings = self._settings.document_settings()
		warnings: list[DocumentWarning] = []
		languages = self._languages(settings, recipient, mode, warnings)
		legal = self._legal_language(settings, languages, mode, warnings)
		regions = tuple(recipient.region if lang == recipient.base_language else None for lang in languages)
		rows = _quote_rows(quote, recipient, languages, regions, legal, warnings)
		number = str(quote["number"])
		primary = languages[0] if mode == SINGLE else _counterparty_column(languages, recipient)
		return CounterpartyDocument(
			document_type="quote",
			number=number,
			recipient=recipient.email,
			language=primary,
			languages=languages,
			legal_language=legal,
			rows=rows,
			warnings=tuple(warnings),
			html=_html(primary, languages, rows),
		)

	@staticmethod
	def _languages(
		settings: TenantDocumentSettings,
		recipient: CounterpartyProfile,
		mode: str,
		warnings: list[DocumentWarning],
	) -> tuple[str, ...]:
		tenant = _base(settings.language)
		if tenant not in TEXTS:
			warnings.append(DocumentWarning(TENANT_LANGUAGE_UNSUPPORTED, str(settings.language or "")))
			tenant = FALLBACK_LANGUAGE
		counterparty = recipient.base_language
		if counterparty is None:
			warnings.append(DocumentWarning(LANGUAGE_UNKNOWN, recipient.email))
			return (tenant,)
		if counterparty not in TEXTS:
			warnings.append(DocumentWarning(LANGUAGE_UNSUPPORTED, recipient.language or ""))
			return (tenant,)
		if mode == SINGLE:
			return (counterparty,)
		if counterparty == tenant:
			warnings.append(DocumentWarning(SAME_LANGUAGE, tenant))
			return (tenant,)
		if settings.column_order == COUNTERPARTY_FIRST:
			return (counterparty, tenant)
		return (tenant, counterparty)

	@staticmethod
	def _legal_language(
		settings: TenantDocumentSettings,
		languages: tuple[str, ...],
		mode: str,
		warnings: list[DocumentWarning],
	) -> str:
		configured = _base(settings.legal_language)
		if configured in languages:
			return configured
		if configured is not None:
			warnings.append(DocumentWarning(LEGAL_LANGUAGE_NOT_IN_DOCUMENT, configured))
		tenant = _base(settings.language)
		if mode == BILINGUAL and tenant in languages:
			return tenant
		return languages[0]


def _counterparty_column(languages: tuple[str, ...], recipient: CounterpartyProfile) -> str:
	return recipient.base_language if recipient.base_language in languages else languages[0]


def _translated(
	raw: Any, languages: Sequence[str], where: str, warnings: list[DocumentWarning]
) -> tuple[str, ...]:
	"""Texts from the caller: one text per language, or one text kept as written."""
	if isinstance(raw, Mapping):
		known = {_base(key): str(text) for key, text in raw.items() if isinstance(text, str) and text.strip()}
		if not known:
			raise ValueError(f"{where}: a text is required")
		source = next(iter(known.values()))
		cells = []
		for language in languages:
			if language in known:
				cells.append(known[language])
			else:
				warnings.append(DocumentWarning(TEXT_NOT_TRANSLATED, f"{where}:{language}"))
				cells.append(source)
		return tuple(cells)
	if not isinstance(raw, str) or not raw.strip():
		raise ValueError(f"{where}: a text is required")
	if len(languages) > 1:
		warnings.append(DocumentWarning(TEXT_NOT_TRANSLATED, where))
	return tuple(raw for _language in languages)


def _money(raw: Any, currency: str, languages: Sequence[str], where: str) -> tuple[str, ...]:
	if not isinstance(raw, Mapping) or raw.get("currency") != currency:
		raise ValueError(f"{where}: the amount must use the quote currency")
	return tuple(f"{format_amount(raw.get('value'), language)} {currency}" for language in languages)


def _label(key: str, languages: Sequence[str]) -> tuple[str, ...]:
	return tuple(TEXTS[language][key] for language in languages)


def _quote_rows(
	quote: Mapping[str, Any],
	recipient: CounterpartyProfile,
	languages: tuple[str, ...],
	regions: tuple[str | None, ...],
	legal: str,
	warnings: list[DocumentWarning],
) -> tuple[DocumentRow, ...]:
	currency = quote.get("currency")
	if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
		raise ValueError("currency must be three capital ASCII letters")
	lines = quote.get("lines")
	if not lines:
		raise ValueError("a quote needs at least one line")
	issued_on = date.fromisoformat(str(quote["issued_on"]))
	blank = tuple("" for _language in languages)
	rows = [
		DocumentRow("title", _label("quote", languages), blank),
		DocumentRow("number", _label("number", languages), tuple(str(quote["number"]) for _l in languages)),
		DocumentRow(
			"issued_on",
			_label("issued_on", languages),
			tuple(
				format_day(issued_on, lang, region) for lang, region in zip(languages, regions, strict=True)
			),
		),
	]
	if quote.get("valid_until"):
		valid_until = date.fromisoformat(str(quote["valid_until"]))
		rows.append(
			DocumentRow(
				"valid_until",
				_label("valid_until", languages),
				tuple(
					format_day(valid_until, lang, region)
					for lang, region in zip(languages, regions, strict=True)
				),
			)
		)
	rows.append(
		DocumentRow("recipient", _label("recipient", languages), tuple(recipient.email for _l in languages))
	)
	for line in lines:
		line_id = str(line.get("line_id", len(rows)))
		where = f"line {line_id}"
		rows.append(
			DocumentRow(
				f"line:{line_id}",
				_translated(line.get("description"), languages, where, warnings),
				_money(line.get("net"), currency, languages, f"{where} net"),
			)
		)
	totals = quote.get("totals") or {}
	for name in ("net", "tax", "gross"):
		amount = totals.get(name)
		values = (
			_label("tax_unknown", languages)
			if amount is None and name != "net"
			else _money(amount, currency, languages, f"totals {name}")
		)
		rows.append(DocumentRow(name, _label(name, languages), values))
	rows.append(
		DocumentRow(
			"legal_language",
			tuple(TEXTS[lang]["legal"].format(language=LEGAL_NAMES[lang][legal]) for lang in languages),
			blank,
		)
	)
	return tuple(rows)


def _html(primary: str, languages: tuple[str, ...], rows: tuple[DocumentRow, ...]) -> str:
	"""A plain table. Every cell names its language, so readers and PDF engines pick the right font."""
	head = "".join(
		f'<th scope="col" lang="{lang}">{escape(LANGUAGE_NAMES[lang][lang])}</th>' for lang in languages
	)
	body = []
	for row in rows:
		cells = "".join(
			f'<td lang="{lang}"><span class="label">{escape(text)}</span>'
			+ (f' <span class="value">{escape(cell_value)}</span>' if cell_value else "")
			+ "</td>"
			for lang, text, cell_value in zip(languages, row.texts, row.values, strict=True)
		)
		body.append(f'<tr data-row="{escape(row.key)}">{cells}</tr>')
	return (
		f'<article class="counterparty-document" lang="{primary}">'
		f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></article>"
	)
