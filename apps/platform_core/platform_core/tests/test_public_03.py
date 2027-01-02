# SPDX-License-Identifier: MIT
"""CC-P620 (PUBLIC-03): the Single Page serves one published record of the active company.

Expected behaviour from task CC-P620 and `contracts/platform_core-shell.openapi.yaml` (`getPublicPage`):

- Acceptance A: the same short route never opens a record of another company. This also holds on a
  site that is not bound to any IDPass organization.
- Acceptance B: a record taken out of publication returns the same 404 as a missing route, and its
  Builder draft is never served through the public API.

The test calls `platform_core.api.shell.get_public_page`, the entry point Frappe serves. Guests, a
company editor and a user without a website role all get the same result. Every site, record and
account is a synthetic `public_03` fixture on the isolated `public_01` companies.
"""

from __future__ import annotations

import json

from platform_core.tests.test_public_01 import ALPHA_BILLING, ALPHA_EDITOR, ALPHA_ORG, BETA_ORG, Public01Case

SHARED_ROUTE = "offers/public-03"
NOT_FOUND = {"error": {"code": "not_found", "message": "Page not found."}}


class Public03SinglePageCase(Public01Case):
	"""Single Page checks on two isolated companies with synthetic `public_03` records."""

	def _callers(self) -> tuple[tuple[str, str], ...]:
		return (("Guest", "Guest"), (ALPHA_EDITOR, self.alpha_editor_sid), (ALPHA_BILLING, self.alpha_billing_sid))

	def _put_alpha_page(self, record_name: str, *, organization: str, title: str, published: int = 1, route: str = SHARED_ROUTE) -> None:
		self.harness.alpha.put_record(
			"Web Page", record_name, route=route, title=title, language="tr", published=published,
			organization=organization, content_type="HTML", main_section_html=f"<p>{title} icerik</p>",
		)

	def _assert_not_found(self, company_site, route: str, *, user: str = "Guest", sid: str = "Guest") -> None:
		status, payload, headers = self._call_get_public_page(company_site, route=route, language="tr" if company_site is self.harness.alpha else "en", user=user, sid=sid)
		self.assertEqual(status, 404)
		self.assertEqual(payload, NOT_FOUND)
		self.assertEqual(headers.get("Cache-Control"), "private, no-store")

	def test_public_03_a_same_route_never_opens_another_company_record(self) -> None:
		"""PUBLIC-03-A: a route shared by two companies resolves only to the active company's record."""
		self._put_alpha_page("WP-PUBLIC-03-BETA-SHARED", organization=BETA_ORG, title="Beta Teklifi")
		self._put_alpha_page("WP-PUBLIC-03-ALPHA-SHARED", organization=ALPHA_ORG, title="Alpha Teklifi")
		self._put_alpha_page("WP-PUBLIC-03-BETA-ONLY", organization=BETA_ORG, title="Yalniz Beta", route="offers/beta-only-03")
		self.harness.beta.put_record(
			"Builder Page", "BP-PUBLIC-03-BETA-SHARED", route=SHARED_ROUTE, page_title="Beta Builder Offer",
			language="en", published=1, blocks=json.dumps([{"element": "p", "innerHTML": "Beta Builder Body"}]),
		)

		for user, sid in self._callers():
			with self.subTest(caller=user):
				status, page, _headers = self._call_get_public_page(self.harness.alpha, route=SHARED_ROUTE, language="tr", user=user, sid=sid)
				self.assertEqual(status, 200)
				self.assertEqual(page["title"], "Alpha Teklifi")
				self.assertNotIn("Beta", json.dumps(page))
				self._assert_not_found(self.harness.alpha, "offers/beta-only-03", user=user, sid=sid)

		status, beta_page, _headers = self._call_get_public_page(self.harness.beta, route=SHARED_ROUTE, language="en")
		self.assertEqual(status, 200)
		self.assertEqual(beta_page["title"], "Beta Builder Offer")
		self.assertNotIn("Alpha", json.dumps(beta_page))
		self._assert_not_found(self.harness.beta, "offers/beta-only-03")

		# A site without a bound organization cannot prove that a company record is its own.
		self.harness.alpha.organization_id = ""
		self._assert_not_found(self.harness.alpha, SHARED_ROUTE)
		self._assert_not_found(self.harness.alpha, "offers/beta-only-03")
		self._put_alpha_page("WP-PUBLIC-03-UNTAGGED", organization="", title="Genel Sayfa", route="offers/untagged-03")
		status, untagged, _headers = self._call_get_public_page(self.harness.alpha, route="offers/untagged-03", language="tr")
		self.assertEqual(status, 200)
		self.assertEqual(untagged["title"], "Genel Sayfa")

	def test_public_03_b_unpublished_record_returns_not_found(self) -> None:
		"""PUBLIC-03-B: after unpublishing, the record answers exactly like a missing route."""
		self._put_alpha_page("WP-PUBLIC-03-WITHDRAWN", organization=ALPHA_ORG, title="Geri Cekilen")
		status, page, _headers = self._call_get_public_page(self.harness.alpha, route=SHARED_ROUTE, language="tr")
		self.assertEqual((status, page["title"]), (200, "Geri Cekilen"))

		self._put_alpha_page("WP-PUBLIC-03-WITHDRAWN", organization=ALPHA_ORG, title="Geri Cekilen", published=0)
		for user, sid in self._callers():
			with self.subTest(caller=user):
				self._assert_not_found(self.harness.alpha, SHARED_ROUTE, user=user, sid=sid)

		builder_fields = {
			"route": SHARED_ROUTE, "page_title": "Beta Withdrawn", "language": "en",
			"blocks": json.dumps([{"element": "p", "innerHTML": "Beta Live Body"}]),
			"draft_blocks": json.dumps([{"element": "p", "innerHTML": "Beta Draft Body"}]),
		}
		self.harness.beta.put_record("Builder Page", "BP-PUBLIC-03-WITHDRAWN", published=1, **builder_fields)
		status, beta_page, _headers = self._call_get_public_page(self.harness.beta, route=SHARED_ROUTE, language="en")
		self.assertEqual(status, 200)
		self.assertIn("Beta Live Body", beta_page["html"])
		self.assertNotIn("Beta Draft Body", json.dumps(beta_page))

		self.harness.beta.put_record("Builder Page", "BP-PUBLIC-03-WITHDRAWN", published=0, **builder_fields)
		self._assert_not_found(self.harness.beta, SHARED_ROUTE)
		self.assertEqual(self.harness.alpha.cache.hashes.get("page_cache", {}), {})
		self.assertEqual(self.harness.beta.cache.hashes.get("page_cache", {}), {})
