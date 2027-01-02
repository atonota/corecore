# SPDX-License-Identifier: MIT
"""CC-P628 (PUBLIC-11): a publication change clears the cached detail and listing addresses.

Expected behaviour from task CC-P628 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: after a page is unpublished, neither its detail address nor its listing address serves
  the old content, in Frappe's website page cache or through the public page endpoints.
- Acceptance B: the cache of another company site (tenant) stays untouched.
- Authorization: two isolated companies and a signed-in user without a website role.

The hook is read from `hooks.doc_events`, where Frappe calls it. Frappe's
`frappe.website.utils.clear_cache(path)` is represented by a stand-in on the active site's cache.
All companies and pages are synthetic `public_11` fixtures on top of the `public_01` companies.
"""

from __future__ import annotations

import importlib
import inspect
import sys
import types
import unittest

from platform_core.tests.test_public_01 import ALPHA_BILLING, Public01Case

CACHE_PREFIX = "website_page::"
DETAIL_PATH = "campaigns/spring-public-11"
LISTING_PATH = "campaigns"
OLD_HTML = {"tr": "<p>Eski bahar kampanyasi public_11</p>"}


class PublicationDocument:
	"""Saved Web Page stand-in with Frappe's `get_doc_before_save`."""

	def __init__(self, fields: dict[str, object], before: dict[str, object] | None) -> None:
		self._fields, self._before = dict(fields), before
		self.doctype = str(fields["doctype"])

	def get(self, key: str, default=None):
		return self._fields.get(key, default)

	def get_doc_before_save(self):
		return None if self._before is None else PublicationDocument(self._before, None)


class Public11CacheCase(unittest.TestCase):
	def setUp(self) -> None:
		Public01Case.setUp(self)
		self.page = self.harness.alpha.put_record(
			"Web Page", "WP-PUBLIC-11-SPRING", route=DETAIL_PATH, title="Bahar Kampanyasi public_11",
			language="tr", published=1, content_type="HTML", main_section_html=OLD_HTML["tr"],
		)
		self.cleared: list[tuple[str, str]] = []
		for site in (self.harness.alpha, self.harness.beta):
			for path in (DETAIL_PATH, LISTING_PATH, "about"):
				site.cache.set_value(f"{CACHE_PREFIX}{path}", dict(OLD_HTML))

		def clear_cache(path=None) -> None:
			# Frappe 16 deletes `website_page::<path>` of the current site only.
			self.assertTrue(path, "a full website cache clear would also drop unrelated pages")
			self.cleared.append((self.harness.active_site.site_name, path))
			self.harness.active_site.cache.store.pop(f"{CACHE_PREFIX}{path}", None)

		sys.modules["frappe.website"] = types.ModuleType("frappe.website")
		sys.modules["frappe.website.utils"] = types.ModuleType("frappe.website.utils")
		sys.modules["frappe.website.utils"].clear_cache = clear_cache
		sys.modules["frappe"].db.after_commit = types.SimpleNamespace(add=lambda callback: callback())
		sys.modules.pop("platform_core.shell.public_cache", None)
		hooks = importlib.import_module("platform_core.hooks")
		self.page_events = hooks.doc_events["Web Page"]

	def _run_event(self, event: str, before: dict[str, object] | None, after: dict[str, object]) -> None:
		self.harness.activate(self.harness.alpha, user="Administrator", sid="Guest")
		document = PublicationDocument(after, before)
		handlers = self.page_events[event]
		for hook_path in [handlers] if isinstance(handlers, str) else handlers:
			self.harness.get_attr(hook_path)(document, event)

	def _cached(self, site, path: str):
		return site.cache.get_value(f"{CACHE_PREFIX}{path}")

	def _public_views(self, user: str = "Guest", sid: str = "Guest") -> tuple[int, dict[str, object]]:
		status, detail, _headers = Public01Case._call_get_public_page(
			self, self.harness.alpha, route=DETAIL_PATH, language="tr", user=user, sid=sid
		)
		self.harness.activate(self.harness.alpha, user=user, sid=sid, query={"prefix": LISTING_PATH})
		listing = inspect.unwrap(self.shell_http_api.get_public_page_listing)(prefix=LISTING_PATH, language="tr")
		return status, {"detail": detail, "listing": listing}

	def test_unpublish_clears_detail_and_listing_addresses(self) -> None:
		before = dict(self.page)
		fields = {key: field_entry for key, field_entry in before.items() if key not in {"doctype", "name"}}
		self.harness.alpha.put_record("Web Page", "WP-PUBLIC-11-SPRING", **{**fields, "published": 0})
		self._run_event("on_update", before, {**before, "published": 0})

		self.assertIsNone(self._cached(self.harness.alpha, DETAIL_PATH))
		self.assertIsNone(self._cached(self.harness.alpha, LISTING_PATH))
		for user, sid in (("Guest", "Guest"), (ALPHA_BILLING, self.alpha_billing_sid)):
			status, views = self._public_views(user, sid)
			self.assertEqual(status, 404)
			self.assertNotIn("public_11", repr(views))

	def test_other_company_cache_and_unrelated_pages_are_kept(self) -> None:
		before = dict(self.page)
		self._run_event("on_update", before, {**before, "published": 0})

		for path in (DETAIL_PATH, LISTING_PATH, "about"):
			self.assertEqual(self._cached(self.harness.beta, path), OLD_HTML)
		self.assertEqual(self._cached(self.harness.alpha, "about"), OLD_HTML)
		self.assertTrue(all(site == self.harness.alpha.site_name for site, _path in self.cleared))

	def test_moved_and_deleted_pages_clear_their_old_addresses(self) -> None:
		before = dict(self.page)
		self._run_event("on_update", before, {**before, "route": "offers/spring"})
		self.assertIsNone(self._cached(self.harness.alpha, DETAIL_PATH))
		self.assertIn(("alpha.public-01.example.test", "offers"), self.cleared)

		self.harness.alpha.cache.set_value(f"{CACHE_PREFIX}{DETAIL_PATH}", dict(OLD_HTML))
		self._run_event("on_trash", None, before)
		self.assertIsNone(self._cached(self.harness.alpha, DETAIL_PATH))

	def test_draft_edit_keeps_the_cache(self) -> None:
		draft = {**self.page, "published": 0}
		self._run_event("on_update", draft, {**draft, "title": "Yeni taslak"})

		self.assertEqual(self.cleared, [])
		self.assertEqual(self._cached(self.harness.alpha, DETAIL_PATH), OLD_HTML)


if __name__ == "__main__":
	unittest.main()
