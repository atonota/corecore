# SPDX-License-Identifier: MIT
"""CC-P272: offer a guest a language and region suggestion without redirecting them.

Expected behaviour comes from task CC-P272 (GILT list, document 1, cluster 1):

- A guest endpoint builds the suggestion from the Accept-Language header and a region provider.
- The region provider is a `GeoRegionProvider`.
- The endpoint never redirects. It returns only the suggestion and its reason.
- A search engine bot gets no suggestion. Every bot request gets the same reply.
- CC-P272-A: Accept-Language de-DE and the region AT give the suggestion de-AT, with no redirect.
- CC-P272-B: a search engine bot asks. The suggestion is empty.
- CC-P272-C: a language that is not open is asked for. The closest open language is suggested.

Each test builds its own `CCP272Sandbox`: one synthetic cc-p272 trial site with its own settings
and a fake region provider. The requests run through the product entry point
`platform_core.api.locale.suggest_locale`. Only the Frappe framework boundary is stood in.
All data is synthetic.
"""

import importlib
import importlib.util
import json
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[2]
SHELL_CONTRACT = ROOT / "contracts" / "platform_core-shell.openapi.yaml"
ROUTE = "/api/method/platform_core.api.locale.suggest_locale"
REAL_FRAPPE = "frappe" in sys.modules or importlib.util.find_spec("frappe") is not None
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
BINGBOT = "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"


def _module(name: str, **attributes) -> types.ModuleType:
	module = types.ModuleType(name)
	module.__dict__.update(attributes)
	return module


def _decorator(*_args, **_kwargs):
	return lambda function: function


def _stand_ins() -> dict[str, types.ModuleType]:
	"""Stand in only the framework boundary when no Frappe bench is installed."""
	api_pkg = _module("platform_core.api")
	api_pkg.__path__ = [str(PACKAGE / "api")]
	return {
		"frappe": _module("frappe", whitelist=_decorator, _=lambda text, context=None: text),
		"frappe.rate_limiter": _module("frappe.rate_limiter", rate_limit=_decorator),
		"platform_core.api": api_pkg,
	}


def _load():
	names = ("platform_core.api.locale", "platform_core.net.locale_suggestion")
	if REAL_FRAPPE:
		return [importlib.import_module(name) for name in names]
	with patch.dict(sys.modules, _stand_ins()):
		if str(PACKAGE.parent) not in sys.path:
			sys.path.insert(0, str(PACKAGE.parent))
		return [importlib.import_module(name) for name in names]


locale_api, locale_suggestion = _load()


class Settings(dict):
	"""Site configuration that reads like `frappe.conf`."""

	def __getattr__(self, key):
		return self.get(key)


class FakeGeoRegionProvider:
	"""Stands in for the GeoIP lookup. It answers one fixed region and records each call."""

	def __init__(self, region):
		self.region = region
		self.calls = []

	def region_for(self, visitor):
		self.calls.append(visitor)
		return self.region


class CCP272Sandbox:
	"""One isolated cc-p272 trial site. The site picks its open languages in its own settings."""

	def __init__(self, site: str, region: str | None, open_languages=None):
		self.site = site
		self.provider = FakeGeoRegionProvider(region)
		settings = Settings()
		if open_languages is not None:
			settings["open_languages"] = list(open_languages)
		self.frappe = SimpleNamespace(
			session=SimpleNamespace(user="Guest"),
			local=SimpleNamespace(site=site, response={}, response_headers={}),
			conf=settings,
			request=None,
			get_hooks=self._hooks,
		)

	def _hooks(self, name):
		# The site plugs the fake provider in through the same hook a GeoIP module would use.
		if name == "geo_region_provider":
			return ["platform_core.tests.test_cc_p272.provider_for_sandbox"]
		return []

	def visit(self, headers: dict, remote_addr: str = "198.51.100.7") -> tuple[dict, dict]:
		"""Call the endpoint the way the guest page script does."""
		self.frappe.local.response = {}
		self.frappe.local.response_headers = {}
		self.frappe.request = SimpleNamespace(headers=headers, remote_addr=remote_addr)
		with ExitStack() as stack:
			stack.enter_context(patch.object(locale_api, "frappe", self.frappe))
			stack.enter_context(patch.object(locale_api, "resolve_provider", self._resolve))
			entry = getattr(locale_api.suggest_locale, "__wrapped__", locale_api.suggest_locale)
			payload = entry()
		return payload, dict(self.frappe.local.response_headers)

	def _resolve(self, path):
		self.assert_hook_path = path
		return lambda _settings: self.provider


class TestCCP272LocaleSuggestion(unittest.TestCase):
	def assert_no_redirect(self, payload, headers, response):
		self.assertNotIn("Location", headers)
		self.assertNotIn("http_status_code", response)
		self.assertNotIn("location", response)
		self.assertNotIn("redirect_to", json.dumps(payload))
		self.assertEqual(set(payload), {"suggestion", "reason"})

	def test_cc_p272_a_german_visitor_in_austria_gets_de_at_and_no_redirect(self):
		sandbox = CCP272Sandbox("cc-p272-a.test", "AT", open_languages=("en", "tr", "de"))
		payload, headers = sandbox.visit(
			{"Accept-Language": "de-DE,de;q=0.9,en;q=0.5", "User-Agent": BROWSER}
		)
		self.assertEqual(payload["suggestion"], {"locale": "de-AT", "language": "de", "region": "AT"})
		self.assertEqual(payload["reason"], {"language": "accept_language", "region": "geo_region"})
		self.assert_no_redirect(payload, headers, sandbox.frappe.local.response)
		self.assertEqual(len(sandbox.provider.calls), 1)
		self.assertEqual(sandbox.provider.calls[0].remote_addr, "198.51.100.7")
		# A shared cache must not hand one visitor's suggestion to another.
		self.assertEqual(headers["Cache-Control"], "private, no-store")
		self.assertIn("Accept-Language", headers["Vary"])
		self.assertIn("User-Agent", headers["Vary"])

	def test_cc_p272_b_search_engine_bot_gets_an_empty_suggestion(self):
		sandbox = CCP272Sandbox("cc-p272-b.test", "AT", open_languages=("en", "tr", "de"))
		replies = [
			sandbox.visit({"Accept-Language": "de-DE", "User-Agent": GOOGLEBOT}),
			sandbox.visit({"Accept-Language": "tr-TR", "User-Agent": BINGBOT}, remote_addr="203.0.113.9"),
			sandbox.visit({"User-Agent": GOOGLEBOT}),
		]
		for payload, headers in replies:
			self.assertEqual(payload, {"suggestion": None, "reason": None})
			self.assertNotIn("Location", headers)
		# Every bot gets the same reply, and the region of a bot is never looked up.
		self.assertEqual(len({json.dumps(payload, sort_keys=True) for payload, _headers in replies}), 1)
		self.assertEqual(sandbox.provider.calls, [])

	def test_cc_p272_c_closed_language_gets_the_closest_open_language(self):
		# Azerbaijani is not open. Turkish is the closest open language.
		sandbox = CCP272Sandbox("cc-p272-c.test", "AZ")
		payload, headers = sandbox.visit({"Accept-Language": "az-AZ,ru;q=0.8", "User-Agent": BROWSER})
		self.assertEqual(payload["suggestion"], {"locale": "tr-AZ", "language": "tr", "region": "AZ"})
		self.assertEqual(payload["reason"], {"language": "closest_open_language", "region": "geo_region"})
		self.assertIn(payload["suggestion"]["language"], locale_suggestion.contract_open_languages())
		self.assert_no_redirect(payload, headers, sandbox.frappe.local.response)

	def test_closed_language_with_no_close_relative_gets_the_default_language(self):
		sandbox = CCP272Sandbox("cc-p272-d.test", None)
		payload, _headers = sandbox.visit({"Accept-Language": "fr-FR", "User-Agent": BROWSER})
		self.assertEqual(payload["suggestion"], {"locale": "en-FR", "language": "en", "region": "FR"})
		self.assertEqual(payload["reason"], {"language": "default_language", "region": "accept_language"})

	def test_no_region_anywhere_gets_the_default_locale(self):
		sandbox = CCP272Sandbox("cc-p272-e.test", None)
		payload, _headers = sandbox.visit({"User-Agent": BROWSER})
		self.assertEqual(payload["suggestion"], {"locale": "en-GB", "language": "en", "region": "GB"})
		self.assertEqual(payload["reason"], {"language": "default_language", "region": "default_locale"})

	def test_quality_order_and_refused_ranges_are_respected(self):
		sandbox = CCP272Sandbox("cc-p272-f.test", "TR")
		payload, _headers = sandbox.visit(
			{"Accept-Language": "en;q=0.4, tr;q=0, fr;q=0.9, tr-TR;q=0.6", "User-Agent": BROWSER}
		)
		# fr is closed, tr-TR (0.6) outranks en (0.4).
		self.assertEqual(payload["suggestion"]["locale"], "tr-TR")
		refused = sandbox.visit({"Accept-Language": "tr;q=0, en;q=0.1", "User-Agent": BROWSER})[0]
		self.assertEqual(refused["suggestion"]["language"], "en")

	def test_site_cannot_open_a_malformed_language(self):
		sandbox = CCP272Sandbox("cc-p272-g.test", "TR", open_languages=("<script>", "", 7))
		payload, _headers = sandbox.visit({"Accept-Language": "tr", "User-Agent": BROWSER})
		self.assertEqual(payload["suggestion"]["locale"], "tr-TR")

	def test_unknown_region_from_the_provider_is_ignored(self):
		sandbox = CCP272Sandbox("cc-p272-h.test", "XX")
		payload, _headers = sandbox.visit({"Accept-Language": "tr-CY", "User-Agent": BROWSER})
		self.assertEqual(payload["suggestion"]["locale"], "tr-CY")
		self.assertEqual(payload["reason"]["region"], "accept_language")


class TestCCP272RegionProvider(unittest.TestCase):
	def visitor(self, headers, remote_addr="10.0.0.5"):
		return locale_suggestion.VisitorRequest(headers=headers, remote_addr=remote_addr)

	def test_edge_header_is_read_only_from_a_trusted_peer(self):
		provider = locale_suggestion.EdgeHeaderGeoRegionProvider.from_settings(
			Settings(geo_region_header="X-Visitor-Country", geo_region_peers=["10.0.0.5"])
		)
		self.assertIsInstance(provider, locale_suggestion.GeoRegionProvider)
		self.assertEqual(provider.region_for(self.visitor({"X-Visitor-Country": "at"})), "AT")
		self.assertIsNone(provider.region_for(self.visitor({"X-Visitor-Country": "AT"}, "203.0.113.4")))

	def test_unconfigured_site_has_no_region(self):
		provider = locale_suggestion.EdgeHeaderGeoRegionProvider.from_settings(Settings())
		self.assertIsNone(provider.region_for(self.visitor({"X-Visitor-Country": "AT"})))

	def test_endpoint_uses_the_edge_provider_without_a_hook(self):
		provider = locale_api.region_provider(SimpleNamespace(get_hooks=lambda _name: [], conf=Settings()))
		self.assertIsInstance(provider, locale_suggestion.EdgeHeaderGeoRegionProvider)


class TestCCP272Contract(unittest.TestCase):
	def test_contract_describes_a_guest_get_without_redirect(self):
		contract = json.loads(SHELL_CONTRACT.read_text(encoding="utf-8"))
		operation = contract["paths"][ROUTE]["get"]
		self.assertEqual(operation["security"], [])
		self.assertNotIn("302", operation["responses"])
		self.assertNotIn("301", operation["responses"])
		schema = contract["components"]["schemas"]["LocaleSuggestionReply"]
		self.assertEqual(set(schema["required"]), {"suggestion", "reason"})


if __name__ == "__main__":
	unittest.main()
