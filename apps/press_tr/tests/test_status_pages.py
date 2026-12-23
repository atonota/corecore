# SPDX-License-Identifier: AGPL-3.0
"""White label: the 403 and 404 pages of the account deletion host show the product page (AJA-5457).

The tenant app is not installed on the Press host. Without these files the host answers with the
stock pages of the framework: they carry a generator meta tag, load the framework scripts from
/assets/ and name the framework.

The framework looks up the "404", "message" and "error" pages in the newest installed app first.
press_tr is installed after the Press app (required_apps), so the files below replace the stock ones:
  1. "404": a missing page,
  2. "message": a permission error inside a page, such as a guest on /account-deletion,
  3. "error": a 403, 404 or other error that a request hook raised.

The repository is public. So the banned words are stored only as SHA-256 hashes of their lowercase
form. A failure prints the word masked as "***".
"""

import hashlib
import importlib.util
import re
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "press_tr"
LAYOUT = APP / "templates" / "status_page.html"
PAGES = ("404", "message", "error")


def sha256(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Hashes of banned words: the framework, its business app, its hosting app, the identity server,
# the web toolkit and the application server.
BANNED = frozenset(
	{
		"88ccab686a7b6a5c5615cf91f96036853635b6a7c3bc29521dd1622f882af9e0",
		"9ad0884adda0b06bda82ab0f9519489d989ea43c02ae442f955fe0df8ff1924e",
		"842fcb5e60989a03d08ee07f9bea0a0a4a824d991fe8cc055f3a89e05c5c392e",
		"d63f4a0cdaab52726d1ce895e4ac8c3507049e617b0a97d0a0af508bdad34a8d",
		"dcbb4c34bbc7c46f93dc877e4a15143523daba0a5194fc182d2d1204d8cf8d6d",
		"18f5d48482daa90e044bcb33fcb39ce85c57b81f40d79edd78fdd72f6d287f31",
	}
)

JINJA_TAG = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.S)
TRANSLATED_TEXT = re.compile(r"""_\(\s*(["'])(.*?)\1""", re.S)


def banned_words(text: str, banned=BANNED) -> list[str]:
	"""Return the banned words in the text, masked. An empty list means the text is clean."""
	found = set()
	for word in re.findall(r"[a-z0-9]+(?:[_-]+[a-z0-9]+)*", text.lower()):
		parts = re.split(r"[_-]+", word)
		if any(sha256(part) in banned for part in parts):
			found.add("-".join("***" if sha256(part) in banned else part for part in parts))
	return sorted(found)


def visible_source(template: str) -> str:
	"""Markup that reaches the browser: the HTML outside Jinja tags and the translated texts."""
	texts = [match.group(2) for match in TRANSLATED_TEXT.finditer(template)]
	return JINJA_TAG.sub(" ", template) + "\n" + "\n".join(texts)


class StatusPageScanTest(unittest.TestCase):
	def sources(self):
		yield "layout", LAYOUT.read_text(encoding="utf-8")
		for page in PAGES:
			yield page, (APP / "www" / f"{page}.html").read_text(encoding="utf-8")

	def test_the_scan_finds_banned_words_by_hash_only(self):
		# Made-up words stand in for the real ones, so this test names nothing.
		banned = frozenset({sha256("zq")})
		self.assertEqual(banned_words('<a class="ZQ-card" href="/zq/x">', banned), ["***", "***-card"])
		self.assertEqual(banned_words("<p>zqx and xzq</p>", banned), [])
		self.assertEqual(visible_source('{{ _("Hello zq") }}{% if zq %}x{% endif %}').count("zq"), 1)

	def test_every_page_replaces_the_stock_page_with_the_product_layout(self):
		for page in PAGES:
			with self.subTest(page=page):
				source = (APP / "www" / f"{page}.html").read_text(encoding="utf-8")
				self.assertIn('{% extends "press_tr/templates/status_page.html" %}', source)
				self.assertTrue((APP / "www" / f"{page}.py").is_file())
		self.assertIn('required_apps = ["press"]', (APP / "hooks.py").read_text(encoding="utf-8"))

	def test_pages_carry_no_stock_markers(self):
		for name, source in self.sources():
			with self.subTest(page=name):
				lowered = source.lower()
				self.assertNotIn("templates/web.html", lowered)
				self.assertNotIn("templates/base.html", lowered)
				self.assertNotRegex(lowered, r"<meta[^>]+name=[\"']?generator")
				self.assertNotIn("<script", lowered)
				self.assertNotIn("/assets/", lowered)
				self.assertNotIn("built on", lowered)
				self.assertNotIn("powered by", lowered)
				self.assertEqual(banned_words(visible_source(source)), [])

	def test_layout_is_a_whole_page(self):
		source = LAYOUT.read_text(encoding="utf-8")
		self.assertTrue(source.lstrip().lower().startswith("<!doctype html>"))
		self.assertIn('<meta name="robots" content="noindex">', source)
		self.assertIn("{{ status_title | e }}", source)
		self.assertIn("{{ status_text | e }}", source)


class FakePermissionError(Exception):
	pass


class StatusPageContextTest(unittest.TestCase):
	"""The page modules pick the product text. They never show the raw error text."""

	def setUp(self):
		self.framework = ModuleType("frappe")
		self.framework._ = lambda text, context=None: text
		self.framework._dict = lambda **values: SimpleNamespace(**values)
		self.framework.PermissionError = FakePermissionError
		self.framework.local = SimpleNamespace(
			lang="tr",
			response={},
			message_title="Not Permitted",
			message="A raw error that names the identity server.",
		)
		framework_utils = ModuleType("frappe.utils")
		framework_utils.strip_html_tags = lambda text: re.sub(r"<[^>]+>", "", text or "")
		modules = patch.dict(sys.modules, {"frappe": self.framework, "frappe.utils": framework_utils})
		modules.start()
		self.addCleanup(modules.stop)
		status_module = self.load("press_tr.status_pages", APP / "status_pages.py")
		package = ModuleType("press_tr")
		package.status_pages = status_module
		modules_with_app = patch.dict(
			sys.modules, {"press_tr": package, "press_tr.status_pages": status_module}
		)
		modules_with_app.start()
		self.addCleanup(modules_with_app.stop)

	@staticmethod
	def load(name, path):
		spec = importlib.util.spec_from_file_location(name, path)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
		return module

	def context(self, page, **values):
		module = self.load(f"isolated_{page}", APP / "www" / f"{page}.py")
		self.assertEqual(module.no_cache, 1)
		context = SimpleNamespace(**{"http_status_code": None, "title": None, "message": None, **values})
		module.get_context(context)
		return context

	def test_missing_page_shows_the_not_found_text(self):
		context = self.context("404")
		self.assertEqual(context.http_status_code, 404)
		self.assertEqual(context.status_title, "Page not found")
		self.assertEqual(context.lang, "tr")

	def test_permission_error_in_a_page_shows_the_product_text(self):
		try:
			raise FakePermissionError("A raw error that names the identity server.")
		except FakePermissionError:
			context = self.context("message")
		self.assertEqual(context.http_status_code, 403)
		self.assertEqual(context.status_title, "You cannot open this page")
		self.assertNotIn("raw error", context.status_text)

	def test_message_with_an_error_status_hides_the_raw_text(self):
		self.framework.local.response["http_status_code"] = 404
		context = self.context("message")
		self.assertEqual(context.status_title, "Page not found")
		self.assertNotIn("raw error", context.status_text)

	def test_plain_message_keeps_its_text_without_markup(self):
		self.framework.local.message_title = "<b>Done</b>"
		self.framework.local.message = "<p>Your request was saved.</p>"
		context = self.context("message")
		self.assertEqual(context.http_status_code, 200)
		self.assertEqual((context.status_title, context.status_text), ("Done", "Your request was saved."))

	def test_request_hook_errors_show_the_product_text(self):
		cases = ((403, "You cannot open this page"), (404, "Page not found"), (500, "Something went wrong"))
		for status, title in cases:
			with self.subTest(status=status):
				context = self.context("error", http_status_code=status, message="Uncaught Exception")
				self.assertEqual(context.http_status_code, status)
				self.assertEqual(context.status_title, title)
				self.assertNotIn("Uncaught", context.status_text)
		self.assertEqual(self.context("error").http_status_code, 500)


if __name__ == "__main__":
	unittest.main()
