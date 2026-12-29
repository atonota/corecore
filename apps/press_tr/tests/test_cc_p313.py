# SPDX-License-Identifier: AGPL-3.0
"""CC-P313: the public Press pages carry hreflang, canonical and structured data.

The tests call the page modules ``www/trial/index.py`` and ``www/sitemap.py`` the way the framework
calls them. ``frappe`` is a stub: ``frappe.local.lang`` is the rendered language, ``get_url`` gives a
made-up host and the stock sitemap returns fixed entries. The open languages come from the product
copy of ``contracts/locales.json``.

The expected values come from the task:

- A: the trial page opens in two open languages. The two pages link to each other with hreflang.
- B: an address without a language opens. ``x-default`` points to the ``en-GB`` page.
- C: a status page opens. It carries ``noindex`` and is not in the sitemap.

Run: python3.14 -B -m unittest discover -s apps/press_tr/tests -p 'test_cc_p313.py' -v
"""

import importlib.util
import json
import re
import sys
import unittest
from html import unescape
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "press_tr"
REPO = ROOT.parents[1]
HOST = "https://panel.example.test"
STOCK_LINKS = [
	{"loc": f"{HOST}/pricing", "lastmod": "2026-12-20"},
	{"loc": f"{HOST}/404", "lastmod": "2026-12-20"},
	{"loc": f"{HOST}/message", "lastmod": "2026-12-20"},
	{"loc": f"{HOST}/error", "lastmod": "2026-12-20"},
	{"loc": f"{HOST}/trial", "lastmod": "2026-12-20"},
]


def load(name, path):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	return module


def head_links(html: str) -> dict:
	canonical = re.findall(r'<link rel="canonical" href="([^"]+)">', html)
	alternates = dict(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', html))
	script = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
	return {"canonical": canonical, "alternates": alternates, "data": json.loads(script.group(1))}


def sitemap_urls(document: str) -> dict:
	"""Each ``<loc>`` of the sitemap with its language links. The test reads the text without an XML parser."""
	urls = {}
	for entry in re.findall(r"<url>(.*?)</url>", document, re.S):
		loc = re.search(r"<loc>([^<]+)</loc>", entry).group(1)
		urls[unescape(loc)] = {
			tag: unescape(href)
			for tag, href in re.findall(
				r'<xhtml:link rel="alternate" hreflang="([^"]+)" href="([^"]+)"/>', entry
			)
		}
	return urls


class PublicPagesTest(unittest.TestCase):
	def setUp(self):
		framework = ModuleType("frappe")
		framework._ = lambda text, context=None: text
		framework.local = SimpleNamespace(lang="en", response={})
		framework.session = SimpleNamespace(user="Guest")
		framework.get_all = lambda *args, **kwargs: [SimpleNamespace(name="corecore", title="Corecore")]
		framework.PermissionError = PermissionError
		frappe_utils = ModuleType("frappe.utils")
		frappe_utils.get_url = lambda path=None: HOST + (path or "")
		frappe_utils.strip_html_tags = lambda text: re.sub(r"<[^>]+>", "", text or "")
		www = ModuleType("frappe.www")
		stock = ModuleType("frappe.www.sitemap")
		stock.get_context = lambda context: {"links": [dict(link) for link in STOCK_LINKS]}
		www.sitemap = stock
		terms = ModuleType("press_tr.terms")
		terms.PRIVACY_NOTICE, terms.MARKETING = "privacy", "marketing"
		terms.text = lambda kind: {"url": f"{HOST}/{kind}"}
		package = ModuleType("press_tr")
		package.__path__ = [str(APP)]
		package.terms = terms
		self.framework = framework
		modules = patch.dict(
			sys.modules,
			{
				"frappe": framework,
				"frappe.utils": frappe_utils,
				"frappe.www": www,
				"frappe.www.sitemap": stock,
				"press_tr": package,
				"press_tr.terms": terms,
			},
		)
		modules.start()
		self.addCleanup(modules.stop)
		package.public_seo = load("press_tr.public_seo", APP / "public_seo.py")
		package.status_pages = load("press_tr.status_pages", APP / "status_pages.py")

	def open_page(self, page: str, lang: str | None):
		"""Render the context of a page in the language the framework picked."""
		self.framework.local.lang = lang
		module = load(f"isolated_{page.replace('/', '_')}", APP / "www" / f"{page}.py")
		context = SimpleNamespace(title=None, http_status_code=None, message=None)
		values = module.get_context(context)
		return values if isinstance(values, dict) else context

	def sitemap(self) -> dict:
		return sitemap_urls(self.open_page("sitemap", "en")["sitemap_xml"])

	def test_a_trial_page_in_two_open_languages_links_both_pages(self):
		english = head_links(self.open_page("trial/index", "en").public_seo_head)
		turkish = head_links(self.open_page("trial/index", "tr").public_seo_head)
		en_url, tr_url = f"{HOST}/trial?_lang=en", f"{HOST}/trial?_lang=tr"

		self.assertEqual(english["canonical"], [en_url])
		self.assertEqual(turkish["canonical"], [tr_url])
		for page in (english, turkish):
			self.assertEqual(page["alternates"], {"en-GB": en_url, "tr": tr_url, "x-default": en_url})
		self.assertEqual(english["data"]["inLanguage"], "en-GB")
		self.assertEqual(turkish["data"]["inLanguage"], "tr")
		self.assertEqual(turkish["data"]["url"], tr_url)

		# The sitemap lists both language addresses, each with the same language links.
		urls = self.sitemap()
		self.assertEqual(urls[en_url], {"en-GB": en_url, "tr": tr_url, "x-default": en_url})
		self.assertEqual(urls[tr_url], urls[en_url])
		self.assertNotIn(f"{HOST}/trial", urls)
		self.assertIn(f"{HOST}/pricing", urls)

	def test_b_address_without_a_language_points_x_default_to_en_gb(self):
		# Without _lang the framework uses the browser language, or nothing.
		for lang in (None, "en-US", "de", "tr"):
			with self.subTest(lang=lang):
				page = head_links(self.open_page("trial/index", lang).public_seo_head)
				self.assertEqual(page["alternates"]["x-default"], page["alternates"]["en-GB"])
				self.assertEqual(page["alternates"]["x-default"], f"{HOST}/trial?_lang=en")
		self.assertEqual(
			head_links(self.open_page("trial/index", None).public_seo_head)["canonical"],
			[f"{HOST}/trial?_lang=en"],
		)
		devam = head_links(self.open_page("trial/devam", "de").public_seo_head)
		self.assertEqual(devam["alternates"]["x-default"], f"{HOST}/trial/devam?_lang=en")

	def test_c_status_pages_carry_noindex_and_stay_out_of_the_sitemap(self):
		layout = (APP / "templates" / "status_page.html").read_text(encoding="utf-8")
		self.assertIn('<meta name="robots" content="noindex">', layout)
		for page in ("404", "error", "message"):
			with self.subTest(page=page):
				self.assertIn(
					'{% extends "press_tr/templates/status_page.html" %}',
					(APP / "www" / f"{page}.html").read_text(encoding="utf-8"),
				)
				self.assertIsNotNone(self.open_page(page, "tr").status_title)
		routes = {loc.removeprefix(HOST).split("?")[0] for loc in self.sitemap()}
		self.assertTrue(routes.isdisjoint({"/404", "/error", "/message"}))

	def test_trial_templates_print_the_language_links_in_the_head(self):
		block = '{% block head_include %}{{ super() }}{{ public_seo_head | default("") }}{% endblock %}'
		for page in ("index", "devam"):
			with self.subTest(page=page):
				self.assertIn(block, (APP / "www" / "trial" / f"{page}.html").read_text(encoding="utf-8"))
		self.assertEqual((APP / "www" / "sitemap.xml").read_text(encoding="utf-8"), "{{ sitemap_xml }}")

	def test_a_title_cannot_close_the_structured_data_script(self):
		seo = sys.modules["press_tr.public_seo"]
		html = seo.head_html("/trial", "</script><script>alert(1)</script>", "tr", HOST)
		self.assertEqual(html.count("</script>"), 1)
		self.assertEqual(head_links(html)["data"]["name"], "</script><script>alert(1)</script>")

	def test_sitemap_escapes_addresses_and_attributes(self):
		seo = sys.modules["press_tr.public_seo"]
		document = seo.sitemap_xml(
			[{"loc": f"{HOST}/a?x=1&y=<2>", "alternates": [{"hreflang": 'tr"', "href": "b&c"}]}]
		)
		self.assertIn(f"<loc>{HOST}/a?x=1&amp;y=&lt;2&gt;</loc>", document)
		self.assertIn('hreflang="tr&quot;" href="b&amp;c"/>', document)

	def test_product_copy_matches_the_locale_contract(self):
		contract = json.loads((REPO / "contracts" / "locales.json").read_text(encoding="utf-8"))
		copy = json.loads((APP / "config" / "public_locales.json").read_text(encoding="utf-8"))
		# A public page links only the languages that have a full translation (CC-P334).
		self.assertEqual(copy["open_languages"], contract["translated_languages"])
		self.assertEqual(copy["default_locale"], contract["default_locale"])


if __name__ == "__main__":
	unittest.main()
