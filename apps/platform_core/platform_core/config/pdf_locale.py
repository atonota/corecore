# SPDX-License-Identifier: MIT
"""CC-P277: a PDF uses the paper size of the user's region and names its language.

- Users in the United States, Canada and Mexico get Letter paper, as in CLDR. Users in every other region get A4.
  An unknown region also gets A4.
- The region only replaces the site default (Print Settings.pdf_page_size). An explicit page
  size, the paper size of a Print Format, a `.print-format` style and an @page rule still win,
  so Frappe and ERPNext Print Formats keep their own size. A "Custom" site size also stays.
- The root <html> element of the document carries `lang` and `dir`. A value the document
  already has stays. The language comes from the print language (frappe.local.lang), then from
  the user's language. Arabic, Hebrew and the other right-to-left languages get dir="rtl".

The fonts for Latin, Arabic, Hebrew and CJK text come from the tenant image
(deploy/images/tenant.Dockerfile). Chrome picks them through fontconfig.

install() runs before every request and every background job, like platform_core.net.pdf_guard.
"""

import functools
import importlib
import re
from collections.abc import Callable

import frappe

LETTER = "Letter"
A4 = "A4"
# ISO 3166-1 alpha-2 codes of the regions that use Letter paper.
LETTER_REGIONS = frozenset({"US", "CA", "MX"})
# Base languages written from right to left.
RTL_LANGUAGES = frozenset({"ar", "he", "iw", "fa", "ur", "ps", "yi", "dv", "ckb", "sd", "ug"})
DEFAULT_LANGUAGE = "en"
SIZE_KEYS = ("page-size", "page-width", "page-height")
_HTML_TAG = re.compile(r"<html(?=[\s>/])([^>]*)>", re.I)
_DOCTYPE = re.compile(r"^\s*<!doctype[^>]*>", re.I)
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*$")


def _attribute(name: str) -> re.Pattern:
	return re.compile(rf"(?:^|\s){name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I)


_LANG_ATTRIBUTE = _attribute("lang")
_DIR_ATTRIBUTE = _attribute("dir")


def _attribute_value(pattern: re.Pattern, attributes: str) -> str | None:
	found = pattern.search(attributes)
	if not found:
		return None
	return next(group for group in found.groups() if group is not None).strip() or None


def _user_region(user: str | None) -> str | None:
	from platform_core.shell.session_locale import SessionRegionReader, user_country

	return (user_country(user) if user and user != "Guest" else None) or SessionRegionReader().region_for(user)


def _user_language() -> str | None:
	user = getattr(getattr(frappe, "session", None), "user", None)
	if user and user != "Guest":
		return frappe.db.get_value("User", user, "language")
	return None


class PdfLocale:
	"""Chooses paper size, language and text direction of one PDF.

	region_reader(user) returns an ISO country code or None. language_reader() returns a
	language tag or None. Both are passed in so a test or another site can supply its own.
	"""

	def __init__(
		self,
		region_reader: Callable[[str | None], str | None] = _user_region,
		language_reader: Callable[[], str | None] = _user_language,
	):
		self._region_reader = region_reader
		self._language_reader = language_reader

	def paper_size(self, user: str | None = None) -> str:
		if user is None:
			user = getattr(getattr(frappe, "session", None), "user", None)
		region = self._region_reader(user)
		code = region.strip().upper() if isinstance(region, str) else ""
		return LETTER if code in LETTER_REGIONS else A4

	def language(self) -> str:
		for candidate in (getattr(getattr(frappe, "local", None), "lang", None), self._language_reader()):
			if isinstance(candidate, str) and _LANGUAGE.match(candidate.strip()):
				return candidate.strip().replace("_", "-")
		return DEFAULT_LANGUAGE

	@staticmethod
	def direction(language: str) -> str:
		base = language.replace("_", "-").split("-")[0].lower()
		return "rtl" if base in RTL_LANGUAGES else "ltr"

	def mark_root(self, html: str) -> str:
		"""Return html whose root element carries lang and dir. Existing values stay."""
		found = _HTML_TAG.search(html)
		if found:
			attributes = found.group(1)
			language = _attribute_value(_LANG_ATTRIBUTE, attributes)
			added = ""
			if not language:
				language = self.language()
				added += f' lang="{language}"'
			if not _attribute_value(_DIR_ATTRIBUTE, attributes):
				added += f' dir="{self.direction(language)}"'
			if not added:
				return html
			# Drop empty lang or dir values so the root holds each attribute once.
			kept = _DIR_ATTRIBUTE.sub("", attributes) if 'dir=' in added else attributes
			kept = _LANG_ATTRIBUTE.sub("", kept) if "lang=" in added else kept
			return f"{html[: found.start()]}<html{added}{kept}>{html[found.end() :]}"
		language = self.language()
		root = f'<html lang="{language}" dir="{self.direction(language)}">'
		doctype = _DOCTYPE.match(html)
		if doctype:
			return f"{html[: doctype.end()]}{root}{html[doctype.end() :]}</html>"
		return f"<!DOCTYPE html>{root}{html}</html>"

	def default_size(self, options: dict) -> None:
		"""Write the regional size into options when nothing more specific chose a size."""
		if any(options.get(key) for key in SIZE_KEYS):
			return
		if frappe.db.get_single_value("Print Settings", "pdf_page_size") == "Custom":
			return
		options["page-size"] = self.paper_size()


SERVICE = PdfLocale()


def _with_root(original):
	@functools.wraps(original)
	def get_chrome_pdf(*args, **kwargs):
		if len(args) > 1 and isinstance(args[1], str):
			args = (args[0], SERVICE.mark_root(args[1]), *args[2:])
		elif isinstance(kwargs.get("html"), str):
			kwargs["html"] = SERVICE.mark_root(kwargs["html"])
		return original(*args, **kwargs)

	get_chrome_pdf.__pdf_locale__ = True
	return get_chrome_pdf


def _with_root_and_size(original):
	@functools.wraps(original)
	def get_pdf(html, options=None, *args, **kwargs):
		options = dict(options or {})
		SERVICE.default_size(options)
		return original(SERVICE.mark_root(html) if isinstance(html, str) else html, options, *args, **kwargs)

	get_pdf.__pdf_locale__ = True
	return get_pdf


def _with_regional_default(original):
	@functools.wraps(original)
	def _set_default_page_size(self):
		# Frappe calls this last: options, Print Format and @page rule had their turn already.
		SERVICE.default_size(self.options)
		return original(self)

	_set_default_page_size.__pdf_locale__ = True
	return _set_default_page_size


def install(*_args, **_kwargs):
	"""Wrap the Frappe 16 PDF entry points. Safe to call many times (before_request, before_job)."""
	pdf = importlib.import_module("frappe.utils.pdf")
	browser = importlib.import_module("frappe.utils.pdf_generator.browser").Browser
	for owner, name in ((pdf, "get_chrome_pdf"), (pdf, "get_pdf"), (browser, "_set_default_page_size")):
		if not callable(getattr(owner, name, None)):
			raise RuntimeError(f"CC-P277 PDF locale cannot find {name} in Frappe")
	if not getattr(pdf.get_chrome_pdf, "__pdf_locale__", False):
		pdf.get_chrome_pdf = _with_root(pdf.get_chrome_pdf)
	if not getattr(pdf.get_pdf, "__pdf_locale__", False):
		pdf.get_pdf = _with_root_and_size(pdf.get_pdf)
	if not getattr(browser._set_default_page_size, "__pdf_locale__", False):
		browser._set_default_page_size = _with_regional_default(browser._set_default_page_size)
