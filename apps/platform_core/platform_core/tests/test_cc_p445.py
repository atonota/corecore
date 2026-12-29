# SPDX-License-Identifier: MIT
"""CC-P445: a visitor searches the public articles in the own language without signing in.

Expected behaviour from task CC-P445:

- CC-P445-A: the visitor searches an inflected word. The right article is found.
- CC-P445-B: the word is only in a team article. No result returns and the answer does not tell
  that the article exists.
- CC-P445-C: requests come too often. The server limits them for a while.

The tests call the guest HTTP entry point `platform_core.api.articles.search_public_articles`
on an isolated `cc-p445` trial site. The trial site holds one public and one team Frappe Wiki
page. Frappe and the Wiki app are represented in memory. No live service is called.
"""

from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[2]
if str(APP_ROOT) not in sys.path:
	sys.path.insert(0, str(APP_ROOT))

TRIAL_SITE = "cc-p445.example.test"
ENDPOINT = "platform_core.api.articles.search_public_articles"
VISITOR_ADDRESS = "203.0.113.45"


class AttributeDict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as missing:
			raise AttributeError(key) from missing

	def __setattr__(self, key, assigned):
		self[key] = assigned


class PermissionDeniedError(PermissionError):
	http_status_code = 403


class ValidationFailedError(ValueError):
	http_status_code = 417


class TooManyRequestsFailure(Exception):
	http_status_code = 429


def wiki_page(name, title, content, *, allow_guest, language=None, published=1):
	return {
		"name": name,
		"title": title,
		"route": f"help/{name}",
		"content": content,
		"published": published,
		"allow_guest": allow_guest,
		"language": language,
	}


class TrialSite:
	"""In-memory `cc-p445` site with the Frappe calls the endpoint uses."""

	def __init__(self):
		self.pages = [
			# Public article: the visitor may read it.
			wiki_page(
				"invoice-guide",
				"Fatura kesme rehberi",
				"<p>Ödeme ve <b>fatura</b> adımları bu sayfadadır.</p>",
				allow_guest=1,
				language="tr",
			),
			# English fallback article.
			wiki_page(
				"invoice-guide-en",
				"Invoice guide",
				"Steps for invoices, also called fatura.",
				allow_guest=1,
				language="en-GB",
			),
			# Team article: only signed-in members may read it.
			wiki_page(
				"payroll-secret",
				"Bordro kapanışı",
				"Maaşlardan kesinti yapılır.",
				allow_guest=0,
				language="tr",
			),
			# A page in a language outside the reader's chain.
			wiki_page("invoice-guide-de", "Rechnung", "Fatura", allow_guest=1, language="de"),
		]
		self.counters: dict[str, int] = {}
		self.get_all_calls: list[dict] = []
		self.logged: list[tuple] = []

	def get_all(self, doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		if doctype != "Wiki Page":
			raise LookupError(doctype)
		self.get_all_calls.append(dict(filters or {}))
		rows = [
			page
			for page in self.pages
			if all(page.get(key) == wanted for key, wanted in (filters or {}).items())
		]
		return [AttributeDict({field: page.get(field) for field in fields}) for page in rows][
			:limit_page_length
		]

	def increment(self, key):
		self.counters[key] = self.counters.get(key, 0) + 1
		return self.counters[key]


class CachePipeline:
	def __init__(self, site):
		self.site = site
		self.calls = []

	def __enter__(self):
		return self

	def __exit__(self, *_exc):
		return False

	def incr(self, key):
		self.calls.append(("incr", key))

	def expire(self, key, _seconds):
		self.calls.append(("expire", key))

	def execute(self):
		key = self.calls[0][1]
		return [self.site.increment(key), True]


def build_frappe(site: TrialSite) -> dict[str, types.ModuleType]:
	frappe = types.ModuleType("frappe")
	frappe.__path__ = []
	frappe.PermissionError = PermissionDeniedError
	frappe.ValidationError = ValidationFailedError
	frappe.DoesNotExistError = ValidationFailedError
	frappe.TooManyRequestsError = TooManyRequestsFailure
	frappe._dict = AttributeDict
	frappe._ = lambda text, context=None: text

	def throw(message, exc=ValidationFailedError):
		raise exc(message)

	def whitelist(*, allow_guest=False, methods=None):
		def decorate(function):
			function.allow_guest = allow_guest
			function.allowed_methods = list(methods or ["GET", "POST"])
			return function

		return decorate

	def log_error(*args, **kwargs):
		site.logged.append((args, kwargs))

	frappe.throw = throw
	frappe.whitelist = whitelist
	frappe.log_error = log_error
	frappe.conf = AttributeDict()
	frappe.local = SimpleNamespace(
		site=TRIAL_SITE,
		request=SimpleNamespace(
			host=TRIAL_SITE,
			headers={},
			args={},
			cookies={},
			method="GET",
			path=f"/api/method/{ENDPOINT}",
		),
		request_ip=VISITOR_ADDRESS,
		response_headers={},
		form_dict=AttributeDict(),
		session=AttributeDict({"user": "Guest", "sid": "Guest", "data": AttributeDict()}),
		initialised=True,
	)
	frappe.form_dict = frappe.local.form_dict
	frappe.session = frappe.local.session
	frappe.response = AttributeDict()
	frappe.cache = SimpleNamespace(make_key=lambda key: f"{TRIAL_SITE}|{key}", pipeline=lambda: CachePipeline(site))
	frappe.db = SimpleNamespace(
		exists=lambda doctype, name: doctype == "DocType" and name == "Wiki Page",
		get_value=lambda doctype, name, field: None,
		get_single_value=lambda doctype, field: "tr-TR",
		get_default=lambda *_args, **_kwargs: None,
	)
	frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda field: field == "language")
	frappe.get_all = site.get_all

	rate_limiter = types.ModuleType("frappe.rate_limiter")

	def rate_limit(**options):
		def decorate(function):
			function.frappe_rate_limit = options
			return function

		return decorate

	rate_limiter.rate_limit = rate_limit
	frappe.rate_limiter = rate_limiter
	# Imported by the shell locale rules. The search does not call them.
	frappe_utils = types.ModuleType("frappe.utils")
	frappe_utils.now_datetime = lambda: None
	frappe_utils.get_system_timezone = lambda: "Europe/Istanbul"
	translate = types.ModuleType("frappe.translate")
	translate.get_all_translations = lambda _language: {}
	frappe.utils, frappe.translate = frappe_utils, translate
	return {
		"frappe": frappe,
		"frappe.rate_limiter": rate_limiter,
		"frappe.utils": frappe_utils,
		"frappe.translate": translate,
	}


class TestCcP445PublicArticleSearch(unittest.TestCase):
	def setUp(self):
		self.site = TrialSite()
		# The whole module table comes back after the test, so a real Frappe bench is not touched.
		self.enterContext(patch.dict(sys.modules))
		for name in [mod for mod in list(sys.modules) if mod == "platform_core" or mod.startswith("platform_core.")]:
			sys.modules.pop(name, None)
		self.enterContext(patch.dict(sys.modules, build_frappe(self.site)))
		self.frappe = sys.modules["frappe"]
		# The api package without its __init__, which loads sign-in modules this test does not need.
		api_package = types.ModuleType("platform_core.api")
		api_package.__path__ = [str(APP_ROOT / "platform_core" / "api")]
		importlib.import_module("platform_core")
		sys.modules["platform_core.api"] = api_package
		self.api = importlib.import_module("platform_core.api.articles")

	def search(self, **params):
		self.frappe.local.form_dict.clear()
		self.frappe.local.form_dict.update(params)
		return self.api.search_public_articles(**params)

	def test_cc_p445_a_inflected_word_finds_the_public_article(self):
		answer = self.search(query="faturalardan")

		names = [hit["name"] for hit in answer["results"]]
		self.assertEqual(names[0], "invoice-guide")
		self.assertNotIn("invoice-guide-de", names)
		self.assertFalse(answer["results"][0]["fallback"])
		self.assertEqual(answer["language"], "tr-TR")

		# Accents are recognized: the plain "odemelerden" finds the accented word of the article.
		answer = self.search(query="odemelerden")
		self.assertEqual([hit["name"] for hit in answer["results"]], ["invoice-guide"])

		# The reader's language comes first, then the fallback language.
		answer = self.search(query="fatura")
		self.assertEqual([hit["name"] for hit in answer["results"]], ["invoice-guide", "invoice-guide-en"])
		self.assertEqual([hit["fallback"] for hit in answer["results"]], [False, True])

		# An English reader gets the English article first and the Turkish one is left out.
		answer = self.search(query="invoices", language="en-GB")
		self.assertEqual([hit["name"] for hit in answer["results"]], ["invoice-guide-en"])

	def test_cc_p445_b_word_only_in_team_article_returns_nothing_and_tells_nothing(self):
		team_answer = self.search(query="maaşlardan")
		unknown_answer = self.search(query="zzyzx")

		self.assertEqual(team_answer["results"], [])
		self.assertEqual(team_answer, {**unknown_answer})
		self.assertNotIn("payroll-secret", repr(team_answer))
		self.assertNotIn("Bordro", repr(team_answer))
		# The team page is never loaded: the filter runs in the database.
		self.assertTrue(all(call == {"published": 1, "allow_guest": 1} for call in self.site.get_all_calls))

	def test_cc_p445_c_too_many_requests_are_limited_for_a_while(self):
		self.frappe.conf["company_request_limits"] = {ENDPOINT: 3}
		for _attempt in range(3):
			self.search(query="fatura")

		with self.assertRaises(TooManyRequestsFailure):
			self.search(query="fatura")
		self.assertTrue(int(self.frappe.local.response_headers["Retry-After"]) >= 1)

		# Each visitor address also has its own Frappe limit. All guests share one user, so the
		# limit is by address, never by user.
		options = self.api.search_public_articles.frappe_rate_limit
		self.assertTrue(options["ip_based"])
		self.assertFalse(options["user_based"])
		self.assertTrue(self.api.search_public_articles.allow_guest)
		self.assertEqual(self.api.search_public_articles.allowed_methods, ["GET"])

	def test_query_is_never_stored_with_the_person(self):
		self.search(query="faturalardan")
		self.assertEqual(self.site.logged, [])
		self.assertFalse(any("faturalardan" in key for key in self.site.counters))
		self.assertEqual(self.frappe.local.response_headers.get("Cache-Control"), "no-store")

	def test_too_long_query_is_refused(self):
		with self.assertRaises(ValidationFailedError):
			self.search(query="a" * 201)


if __name__ == "__main__":
	unittest.main()
