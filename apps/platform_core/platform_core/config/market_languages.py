# SPDX-License-Identifier: MIT
"""Offer the open languages on the site with their regional formats (CC-P334).

Frappe lists a language for a user only when its Language record exists and is enabled. A
Language record also holds the date, time and number format and the first day of the week that
`frappe/locale.py` reads for its users. This setup opens a record for each locale of
`config/locale_formats.json` whose language is open, and for the base language that the locale
falls back to. A closed language gets no record. `locale_chain.OPEN_LANGUAGES` is the list.

A missing record is created and enabled. The first run on a site also enables the existing
records, then writes the site default `plt_market_languages_opened`. Later runs never enable a
record again, so a language an administrator turned off stays off. A format field is written
only while it is empty, so a format an administrator changed stays. A record is never deleted or
disabled, so other languages keep their current state.
"""

from collections.abc import Mapping

import frappe

from platform_core.locale_chain import is_open_language
from platform_core.shell.session_locale import locale_format_table

# Name of each locale in its own language, as a language menu shows it. The table test checks
# that every row of config/locale_formats.json has a name here.
LANGUAGE_NAMES = {
	"tr-TR": "Türkçe (Türkiye)",
	"ru-RU": "Русский (Россия)",
	"en-GB": "English (United Kingdom)",
	"en-US": "English (United States)",
	"en-CA": "English (Canada)",
	"fr-CA": "Français (Canada)",
	"de-CH": "Deutsch (Schweiz)",
	"fr-CH": "Français (Suisse)",
	"it-CH": "Italiano (Svizzera)",
	"sv-SE": "Svenska (Sverige)",
	"nb-NO": "Norsk bokmål (Norge)",
	"fi-FI": "Suomi (Suomi)",
	"fr-FR": "Français (France)",
	"de-DE": "Deutsch (Deutschland)",
	"es-ES": "Español (España)",
	"en-AU": "English (Australia)",
}
BASE_LANGUAGE_NAMES = {
	"en": "English",
	"tr": "Türkçe",
	"ru": "Русский",
	"fr": "Français",
	"de": "Deutsch",
	"it": "Italiano",
	"sv": "Svenska",
	"nb": "Norsk Bokmål",
	"fi": "Suomi",
	"es": "Español",
}
# Fields of a table row that a Frappe Language record stores.
LANGUAGE_FORMAT_FIELDS = ("date_format", "time_format", "number_format", "first_day_of_the_week")
# Site default written after the first run. It keeps an administrator's later choices.
OPENED_KEY = "plt_market_languages_opened"
# Site default written after the closed languages were disabled once (D-19).
CLOSED_KEY = "plt_closed_languages_disabled"


class MarketLanguageSetup:
	"""Create or enable the Language records of the market locales. Writes only missing values."""

	def __init__(self, site=None, locales: Mapping[str, Mapping[str, str]] | None = None) -> None:
		self._site = site or frappe
		table = locale_format_table()[1] if locales is None else locales
		self._locales = {tag: row for tag, row in table.items() if is_open_language(tag)}

	def ensure(self) -> list[str]:
		"""Return the Language records that were created or changed."""
		first_run = not self._site.db.get_default(OPENED_KEY)
		changed = []
		for base in dict.fromkeys(tag.split("-")[0] for tag in self._locales):
			if self._write(base, {"language_name": BASE_LANGUAGE_NAMES[base]}, enable=first_run):
				changed.append(base)
		for tag, row in self._locales.items():
			values = {"language_name": LANGUAGE_NAMES[tag], "based_on": tag.split("-")[0]}
			values.update({field: row[field] for field in LANGUAGE_FORMAT_FIELDS})
			if self._write(tag, values, enable=first_run):
				changed.append(tag)
		if first_run:
			self._site.db.set_default(OPENED_KEY, "1")
		return changed

	def close_once(self) -> list[str]:
		"""Disable the records of every closed language once per site (D-19). Nothing is deleted.

		An earlier release enabled them and Frappe ships some enabled, so the native language
		lists still offered them. A user's stored language stays as it is.
		"""
		if self._site.db.get_default(CLOSED_KEY):
			return []
		enabled = self._site.get_all("Language", filters={"enabled": 1}, pluck="name")
		closed = sorted(code for code in enabled if not is_open_language(code))
		for code in closed:
			record = self._site.get_doc("Language", code)
			record.enabled = 0
			# A save runs Language.on_update, which clears the language caches.
			# ignore-permissions: install and migrate step, not a request path; turns off a closed Language record.
			record.save(ignore_permissions=True)
		self._site.db.set_default(CLOSED_KEY, "1")
		return closed

	def _write(self, code: str, values: Mapping[str, str], *, enable: bool) -> bool:
		site = self._site
		if not site.db.exists("Language", code):
			# ignore-permissions: install and migrate step, not a request path; adds a missing market Language record.
			site.get_doc({"doctype": "Language", "language_code": code, "enabled": 1, **values}).insert(
				ignore_permissions=True
			)
			return True
		record = site.get_doc("Language", code)
		missing = {field: wanted for field, wanted in values.items() if not record.get(field)}
		if enable and not record.get("enabled"):
			missing["enabled"] = 1
		if not missing:
			return False
		record.update(missing)
		# A save runs Language.on_update: it clears the language caches and updates user defaults.
		# ignore-permissions: install and migrate step, not a request path; fills only empty format fields.
		record.save(ignore_permissions=True)
		return True


def ensure(*_args) -> None:
	"""Hook entry for after_install and after_migrate."""
	setup = MarketLanguageSetup()
	setup.ensure()
	setup.close_once()
