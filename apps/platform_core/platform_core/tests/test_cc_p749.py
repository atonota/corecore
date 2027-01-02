# SPDX-License-Identifier: MIT
"""CC-P749 (HYB-PANEL06): Web Page and Builder Page share one publication owner per site and route.

Frappe 16 (`frappe/website/path_resolver.py` at 1e59ebb: custom `page_renderer` hooks run before
`DocumentPage`) lets an installed frappe/builder serve a route that a `Web Page` also publishes, while
the headless contract (CC-P618) serves only the site's selected source. Both builders keep drafts out of
publication through `published`; the same `validate` hook now holds one owner for both.

- Acceptance A: a published Builder Page cannot take a route a Web Page already publishes in the same
  language on the same company site, and the reverse is refused too.
- Acceptance B: a draft, another language, another organization or another site never blocks the other
  builder, and no record is copied or written to a second place.

The validator comes from `platform_core.hooks.doc_events`, the place Frappe calls it. Only Frappe
services are test doubles, shared with `test_public_04`. All data is a synthetic `public_04` fixture.
"""

from __future__ import annotations

import unittest

from platform_core.tests import test_public_04 as base
from platform_core.tests.test_public_04 import ALPHA_SITE, BETA_SITE, TrialValidationError, _page

WEB_PAGE = "Web Page"
BUILDER_PAGE = "Builder Page"


class SharedPublicationOwnerTest(base.PublicRouteUniquenessTest):
	"""Cross-builder publication ownership through the real `doc_events` validate hook."""

	test_same_language_route_conflict_is_refused = None
	test_other_language_site_or_organization_may_reuse_the_route = None

	def test_other_builder_cannot_publish_an_owned_route(self) -> None:
		for first, second in ((WEB_PAGE, BUILDER_PAGE), (BUILDER_PAGE, WEB_PAGE)):
			route = f"offer-{first[0].lower()}"
			self._save(ALPHA_SITE, _page(first, f"{first}-{route}", route, "tr"))
			for name, raw_route, language in (("same", route, "tr"), ("slash", f"/{route}/", "tr-u-nu-latn")):
				with self.subTest(first=first, second=second, route=raw_route):
					with self.assertRaises(TrialValidationError) as refused:
						self._save(ALPHA_SITE, _page(second, f"{second}-{name}", raw_route, language))
					self.assertIn("already published in this language", str(refused.exception))
					self.assertNotIn(first, str(refused.exception))
		self._save(ALPHA_SITE, _page(WEB_PAGE, "Web Page-home", "/"))
		with self.assertRaises(TrialValidationError):
			self._save(ALPHA_SITE, _page(BUILDER_PAGE, "Builder Page-home", "index"))
		owners = [(row["doctype"], row["route"]) for row in self.sites.records[ALPHA_SITE]]
		self.assertEqual(owners, [(WEB_PAGE, "offer-w"), (BUILDER_PAGE, "offer-b"), (WEB_PAGE, "/")])

	def test_draft_language_organization_or_site_never_blocks_the_other_builder(self) -> None:
		self._save(ALPHA_SITE, _page(WEB_PAGE, "Web Page-offer", "offer", "tr", organization="org-a"))
		self._save(ALPHA_SITE, _page(BUILDER_PAGE, "Builder Page-draft", "offer", "tr", published=0))
		self._save(ALPHA_SITE, _page(BUILDER_PAGE, "Builder Page-en", "/offer", "en"))
		self._save(ALPHA_SITE, _page(BUILDER_PAGE, "Builder Page-org-b", "offer/", "tr", organization="org-b"))
		self._save(BETA_SITE, _page(BUILDER_PAGE, "Builder Page-offer", "offer", "tr", organization="org-a"))
		self._save(ALPHA_SITE, _page(WEB_PAGE, "Web Page-offer", "offer", "tr", organization="org-a"))
		self.assertEqual(len(self.sites.records[ALPHA_SITE]), 5)
		self.assertEqual([row["doctype"] for row in self.sites.records[BETA_SITE]], [BUILDER_PAGE])


if __name__ == "__main__":
	unittest.main()
