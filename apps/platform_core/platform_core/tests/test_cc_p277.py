# SPDX-License-Identifier: MIT
"""CC-P277: PDF output names its language, picks the regional paper size and has script fonts.

Expected behaviour comes from task CC-P277 (GILT list of 26 December 2026, document 1, group 3):

- CC-P277-A: a PDF with Arabic and Japanese text is made. The pypdf font list shows a font of
  each script. The tenant image adds Noto Sans, Noto Sans Arabic, Noto Sans Hebrew and Noto Sans
  CJK (OFL-1.1). The document root carries lang and dir.
- CC-P277-B: a user whose region is US makes a PDF. The page size is Letter.
- CC-P277-C: a user whose region is TR makes a PDF. The page size is A4.
- Frappe and ERPNext Print Formats are not changed: their own paper size still wins.

The samples go through the entry point Frappe's get_print uses: the `pdf_generator` hook calls
frappe.utils.pdf.get_chrome_pdf with keyword arguments. Only the Frappe framework boundary is
stood in. `StandInBrowser` keeps Frappe 16.55's page size order (browser.py,
Browser.prepare_options_for_pdf): options, Print Format, @page rule, then _set_default_page_size.
All data is synthetic.

The live font check renders a real PDF. It runs when CC_P277_CHROME names a Chrome binary and
pypdf is installed, for example inside a container of the tenant image.
"""

import importlib
import io
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
APP = PACKAGE.parent
ROOT = PACKAGE.parents[2]
DOCKERFILE = ROOT / "deploy" / "images" / "tenant.Dockerfile"
FONT_RULES = ROOT / "deploy" / "images" / "tenant-fonts.conf"
ARABIC = "فاتورة رقم ١٢٣"
JAPANESE = "請求書番号 一二三"
HEBREW = "חשבונית"


class StandInValidationError(Exception):
	pass


class StandInBrowser:
	"""Keeps the page size steps of Frappe 16.55 Browser without starting Chrome."""

	made = []

	def __init__(self, generator, print_format, html, options):
		self.print_format, self.html, self.options = print_format, html, options
		self.paper_size = generator.print_formats.get(print_format)
		self.prepare_options_for_pdf()
		StandInBrowser.made.append(self)

	def prepare_options_for_pdf(self):
		if not any(self.options.get(key) for key in ("page-size", "page-width", "page-height")):
			if self.paper_size:
				self.options["page-size"] = self.paper_size
		self._set_default_page_size()

	def _set_default_page_size(self):
		size = self.options.get("page-size") or self.generator_settings["pdf_page_size"] or "A4"
		self.options["page-size"] = size


def stand_in_throw(*args, **_kwargs):
	raise StandInValidationError(args)


class Site:
	"""One synthetic site: users with a country default, Print Settings and Print Formats."""

	def __init__(self, users, print_formats=None, pdf_page_size="A4"):
		self.users = users
		self.print_formats = print_formats or {}
		self.settings = {"pdf_page_size": pdf_page_size}

	def get_default(self, key, parent=None):
		return self.users.get(parent, {}).get(key) if parent else None

	def get_value(self, doctype, name, field):
		return self.users.get(name, {}).get(field) if doctype == "User" else None

	def get_single_value(self, doctype, field):
		return self.settings.get(field) if doctype == "Print Settings" else None


class PdfLocaleSandbox:
	def __init__(self, site: Site, user: str, lang: str):
		self.site = site
		StandInBrowser.made = []
		StandInBrowser.generator_settings = site.settings

		def get_chrome_pdf(print_format, html, options, output, pdf_generator=None):
			if pdf_generator != "chrome":
				return None
			browser = StandInBrowser(site, print_format, html, options)
			return browser

		def get_pdf(html, options=None, output=None, smart_shrinking=False):
			return SimpleNamespace(html=html, options=options)

		self.pdf = types.ModuleType("frappe.utils.pdf")
		self.pdf.get_chrome_pdf = get_chrome_pdf
		self.pdf.get_pdf = get_pdf
		browser_module = types.ModuleType("frappe.utils.pdf_generator.browser")
		browser_module.Browser = StandInBrowser
		self.original_default = StandInBrowser._set_default_page_size
		self.frappe = types.ModuleType("frappe")
		self.frappe.__dict__.update(
			_=lambda text, context=None: text,
			ValidationError=StandInValidationError,
			PermissionError=PermissionError,
			throw=stand_in_throw,
			db=site,
			session=SimpleNamespace(user=user),
			local=SimpleNamespace(lang=lang, conf={}, response={}),
			conf={},
		)
		self.modules = {
			"frappe": self.frappe,
			"frappe.utils": types.ModuleType("frappe.utils"),
			"frappe.utils.pdf": self.pdf,
			"frappe.utils.pdf_generator": types.ModuleType("frappe.utils.pdf_generator"),
			"frappe.utils.pdf_generator.browser": browser_module,
		}

	def __enter__(self):
		self._modules = patch.dict(sys.modules, self.modules)
		self._modules.start()
		self._path = patch.object(sys, "path", [str(APP), *sys.path])
		self._path.start()
		for name in [n for n in sys.modules if n.startswith("platform_core.")]:
			if n_is_ours(name):
				sys.modules.pop(name)
		self.locale = importlib.import_module("platform_core.config.pdf_locale")
		self.locale.install()
		return self

	def __exit__(self, *exc):
		StandInBrowser._set_default_page_size = self.original_default
		self._path.stop()
		self._modules.stop()

	def print_pdf(self, html, print_format="Standard", options=None):
		"""Call the hook the way frappe.utils.print_utils.get_print does (keyword arguments)."""
		return self.pdf.get_chrome_pdf(
			print_format=print_format, html=html, options=options or {}, output=None, pdf_generator="chrome"
		)


def n_is_ours(name: str) -> bool:
	return name.startswith(("platform_core.config", "platform_core.shell", "platform_core.market_gate"))


def document(body: str, root: str = "<html>") -> str:
	return f'<!DOCTYPE html>{root}<head><meta charset="utf-8"></head><body>{body}</body></html>'


def root_tag(html: str) -> str:
	return re.search(r"<html[^>]*>", html).group(0)


class RegionalPaperSizeTests(unittest.TestCase):
	def test_cc_p277_b_user_in_us_gets_letter(self):
		site = Site({"us.user@example.test": {"country": "United States", "language": "en"}})
		site.get_value = lambda doctype, name, field: (
			"US" if doctype == "Country" else site.users.get(name, {}).get(field)
		)
		with PdfLocaleSandbox(site, "us.user@example.test", "en") as sandbox:
			browser = sandbox.print_pdf(document("Invoice 123"))
		self.assertEqual(browser.options["page-size"], "Letter")

	def test_cc_p277_c_user_in_tr_gets_a4(self):
		# The site default says Letter. The Turkish user's region still decides A4.
		site = Site({"tr.user@example.test": {"country": "Türkiye", "language": "tr"}}, pdf_page_size="Letter")
		with PdfLocaleSandbox(site, "tr.user@example.test", "tr") as sandbox:
			browser = sandbox.print_pdf(document("Fatura 123 ğüşıöç"))
		self.assertEqual(browser.options["page-size"], "A4")

	def test_canada_gets_letter_and_unknown_region_gets_a4(self):
		site = Site({"ca.user@example.test": {"country": "CA"}, "x.user@example.test": {}})
		with PdfLocaleSandbox(site, "ca.user@example.test", "en") as sandbox:
			self.assertEqual(sandbox.print_pdf(document("x")).options["page-size"], "Letter")
			self.assertEqual(sandbox.locale.SERVICE.paper_size("x.user@example.test"), "A4")

	def test_print_format_paper_size_and_explicit_size_still_win(self):
		# Frappe and ERPNext Print Formats keep their own size (out of scope to change).
		site = Site({"us.user@example.test": {"country": "US"}}, print_formats={"Sales Invoice A4": "A4"})
		with PdfLocaleSandbox(site, "us.user@example.test", "en") as sandbox:
			self.assertEqual(sandbox.print_pdf(document("x"), "Sales Invoice A4").options["page-size"], "A4")
			explicit = sandbox.print_pdf(document("x"), options={"page-size": "A5"})
			self.assertEqual(explicit.options["page-size"], "A5")

	def test_custom_site_size_stays(self):
		site = Site({"us.user@example.test": {"country": "US"}}, pdf_page_size="Custom")
		with PdfLocaleSandbox(site, "us.user@example.test", "en") as sandbox:
			self.assertEqual(sandbox.print_pdf(document("x")).options["page-size"], "Custom")

	def test_wkhtmltopdf_path_gets_the_regional_size_too(self):
		site = Site({"us.user@example.test": {"country": "US"}})
		with PdfLocaleSandbox(site, "us.user@example.test", "en") as sandbox:
			made = sandbox.pdf.get_pdf(document("x"))
		self.assertEqual(made.options["page-size"], "Letter")

	def test_install_is_idempotent(self):
		site = Site({"tr.user@example.test": {"country": "TR"}})
		with PdfLocaleSandbox(site, "tr.user@example.test", "tr") as sandbox:
			chrome, default = sandbox.pdf.get_chrome_pdf, StandInBrowser._set_default_page_size
			sandbox.locale.install()
			self.assertIs(sandbox.pdf.get_chrome_pdf, chrome)
			self.assertIs(StandInBrowser._set_default_page_size, default)


class DocumentRootTests(unittest.TestCase):
	def test_cc_p277_a_arabic_document_root_carries_lang_and_rtl(self):
		site = Site({"ar.user@example.test": {"country": "AE", "language": "ar"}})
		with PdfLocaleSandbox(site, "ar.user@example.test", "ar") as sandbox:
			browser = sandbox.print_pdf(document(f"<p>{ARABIC}</p><p>{JAPANESE}</p>"))
		self.assertEqual(root_tag(browser.html), '<html lang="ar" dir="rtl">')

	def test_japanese_and_turkish_roots_are_ltr(self):
		for lang in ("ja", "tr"):
			site = Site({"u@example.test": {"country": "JP"}})
			with self.subTest(lang), PdfLocaleSandbox(site, "u@example.test", lang) as sandbox:
				html = sandbox.print_pdf(document(JAPANESE)).html
			self.assertEqual(root_tag(html), f'<html lang="{lang}" dir="ltr">')

	def test_hebrew_root_without_html_element_is_added(self):
		site = Site({"he.user@example.test": {"country": "IL"}})
		with PdfLocaleSandbox(site, "he.user@example.test", "he") as sandbox:
			html = sandbox.print_pdf(f"<p>{HEBREW}</p>").html
		self.assertTrue(html.startswith('<!DOCTYPE html><html lang="he" dir="rtl">'), html)
		self.assertTrue(html.endswith("</html>"))

	def test_existing_values_stay_and_missing_dir_follows_lang(self):
		site = Site({"u@example.test": {"country": "TR"}})
		with PdfLocaleSandbox(site, "u@example.test", "tr") as sandbox:
			kept = sandbox.print_pdf(document("x", '<html lang="tr" dir="ltr" class="p">')).html
			self.assertEqual(root_tag(kept), '<html lang="tr" dir="ltr" class="p">')
			filled = sandbox.print_pdf(document(ARABIC, '<html lang="ar">')).html
			self.assertEqual(root_tag(filled), '<html dir="rtl" lang="ar">')


class TenantImageFontTests(unittest.TestCase):
	@unittest.skipUnless(DOCKERFILE.is_file(), "the image holds no deploy folder")
	def test_cc_p277_a_image_adds_noto_script_fonts(self):
		install = " ".join(DOCKERFILE.read_text(encoding="utf-8").split())
		for package in ("fonts-noto-core", "fonts-noto-cjk"):
			self.assertIn(package, install)
		for family in ("NotoSans-", "NotoSansArabic", "NotoSansHebrew", "NotoSansCJK"):
			self.assertIn(family, install, "the image check names each required family")
		# Without the fontconfig rules Arabic and Hebrew fall back to DejaVu Sans of the base image.
		self.assertIn("deploy/images/tenant-fonts.conf /etc/fonts/local.conf", install)
		rules = " ".join(FONT_RULES.read_text(encoding="utf-8").split())
		for lang, family in (("ar", "Noto Sans Arabic"), ("he", "Noto Sans Hebrew"), ("ja", "Noto Sans CJK JP")):
			self.assertIn(
				f'<string>{lang}</string></test> <test name="family"><string>sans-serif</string></test> '
				f'<edit name="family" mode="prepend" binding="strong"><string>{family}</string>',
				rules,
			)

	@unittest.skipUnless(os.environ.get("CC_P277_CHROME"), "CC_P277_CHROME names no Chrome binary")
	def test_cc_p277_a_live_pdf_lists_arabic_and_cjk_fonts(self):
		from pypdf import PdfReader

		site = Site({"ar.user@example.test": {"country": "AE"}})
		with PdfLocaleSandbox(site, "ar.user@example.test", "ar") as sandbox:
			html = sandbox.locale.SERVICE.mark_root(
				f"<!DOCTYPE html><body style='font-family:sans-serif'><p>{ARABIC}</p><p>{JAPANESE}</p></body>"
			)
		with tempfile.TemporaryDirectory() as folder:
			source, target = Path(folder, "doc.html"), Path(folder, "doc.pdf")
			source.write_text(html, encoding="utf-8")
			subprocess.run(
				[
					os.environ["CC_P277_CHROME"],
					"--headless",
					"--no-sandbox",
					"--disable-gpu",
					f"--print-to-pdf={target}",
					source.as_uri(),
				],
				check=True,
				capture_output=True,
				timeout=120,
			)
			reader = PdfReader(io.BytesIO(target.read_bytes()))
		fonts = set()
		for page in reader.pages:
			for font in (page["/Resources"].get("/Font") or {}).values():
				font = font.get_object()
				# Type0 fonts carry /BaseFont. Chrome writes CFF fonts such as Noto Sans CJK as
				# Type3 fonts: their name is in /FontDescriptor only.
				descriptor = font.get("/FontDescriptor")
				for name in (font.get("/BaseFont"), descriptor and descriptor.get_object().get("/FontName")):
					if name:
						fonts.add(str(name))
		self.assertTrue(any("NotoSansArabic" in name for name in fonts), fonts)
		self.assertTrue(any("NotoSansCJK" in name for name in fonts), fonts)


if __name__ == "__main__":
	unittest.main()
