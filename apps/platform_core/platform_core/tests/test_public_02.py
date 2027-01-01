# SPDX-License-Identifier: MIT
"""CC-P619 (PUBLIC-02): the Listing Page serves the permitted set of published page summaries.

Expected behaviour from task CC-P619 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: `get_public_page_listing` returns only published summaries and their total.
- Acceptance B: internal fields, drafts, private, scheduled, template and other-company records never
  enter the items or the total.
- Authorization: two isolated companies and a signed-in user without a website role see the same guest set.

The two companies and their pages are the synthetic `public_01` fixtures plus `public_02` records.
"""

from __future__ import annotations

import importlib
import inspect
import json
import sys
import unittest

from platform_core.tests.test_public_01 import (
	ALPHA_BILLING,
	BETA_ORG,
	SHELL_CONTRACT,
	Public01Case,
	TrialValidationError,
)

LISTING_PATH = "/api/method/platform_core.api.shell.get_public_page_listing"
SUMMARY_KEYS = {"route", "title", "summary", "image", "canonical_path"}


class Public02ListingCase(unittest.TestCase):
	"""Reuses the isolated `public_01` companies through the product HTTP entry point."""

	def setUp(self) -> None:
		Public01Case.setUp(self)
		self.harness.alpha.put_record(
			"Web Page",
			"WP-PUBLIC-02-TEMPLATE",
			route="campaigns/template",
			title="Jinja Sayfa",
			language="tr",
			published=1,
			dynamic_template=1,
			content_type="HTML",
			main_section_html="<p>{{ x }}</p>",
		)
		self.harness.alpha.put_record(
			"Web Page",
			"WP-PUBLIC-02-OTHER-ORG",
			route="campaigns/beta-only",
			title="Beta Sirket Sayfasi",
			language="tr",
			published=1,
			organization=BETA_ORG,
			content_type="HTML",
			main_section_html="<p>Beta</p>",
		)
		sys.modules.pop("platform_core.shell.public_listing", None)

	def _call(self, company_site, *, user="Guest", sid="Guest", **query):
		self.harness.activate(company_site, user=user, sid=sid, path=LISTING_PATH, query=query)
		# Frappe passes only the parameters that the function declares. The query policy sees all of them.
		declared = {
			key: query_value
			for key, query_value in query.items()
			if key in {"prefix", "language", "start", "page_length"}
		}
		payload = inspect.unwrap(self.shell_http_api.get_public_page_listing)(**declared)
		return payload, dict(self.harness.local.response_headers)

	def test_listing_serves_only_published_summaries_and_their_total(self) -> None:
		payload, headers = self._call(self.harness.alpha, language="tr")
		routes = [summary["route"] for summary in payload["items"]]
		self.assertEqual(routes, ["about", "campaigns/local-only", "solutions/cloud"])
		self.assertEqual(payload["total"], 3)
		self.assertEqual((payload["source"], payload["language"]), ("web_page", "tr"))
		for summary in payload["items"]:
			self.assertEqual(set(summary), SUMMARY_KEYS)
		cloud = payload["items"][2]
		self.assertEqual(cloud["title"], "Bulut Cozumleri")
		self.assertEqual(cloud["summary"], "Alpha bulut paketi")
		self.assertEqual(
			(cloud["image"], cloud["canonical_path"]), ("/files/alpha-cloud.png", "/solutions/cloud")
		)
		self.assertIn("public", headers.get("Cache-Control", ""))
		from platform_core.tests.test_shell_contract import matches

		contract = json.loads(SHELL_CONTRACT.read_text(encoding="utf-8"))
		self.assertIn(LISTING_PATH, contract["paths"])
		schemas = contract["components"]["schemas"]
		self.assertTrue(matches(payload, schemas["PublicPageListing"], schemas))

		english, _headers = self._call(self.harness.alpha, language="en")
		self.assertEqual([summary["title"] for summary in english["items"]], ["About Alpha", "Cloud Solutions"])
		self.assertEqual(english["total"], 2)
		self.assertIsNone(english["items"][1]["image"])

		window, _headers = self._call(self.harness.alpha, language="tr", start=1, page_length=1)
		self.assertEqual(
			([summary["route"] for summary in window["items"]], window["total"]), (["campaigns/local-only"], 3)
		)
		nested, _headers = self._call(self.harness.alpha, language="tr", prefix="campaigns")
		self.assertEqual(
			([summary["route"] for summary in nested["items"]], nested["total"]), (["campaigns/local-only"], 1)
		)

		declared = {entry["name"]: entry for entry in self.public_page_ai_tools.declare()}
		self.assertEqual(declared["list_public_pages"]["kind"], "read")
		self.harness.activate(self.harness.alpha, path=LISTING_PATH)
		self.assertEqual(self.public_page_ai_tools.list_public_pages(language="tr")["total"], 3)

	def test_listing_excludes_internal_fields_drafts_and_other_company_records(self) -> None:
		guest, _headers = self._call(self.harness.alpha, language="tr")
		member, member_headers = self._call(
			self.harness.alpha, user=ALPHA_BILLING, sid=self.alpha_billing_sid, language="tr"
		)
		self.assertEqual(member, guest)
		self.assertIn("no-store", member_headers.get("Cache-Control", ""))
		serialized = json.dumps(guest)
		for hidden in ("Taslak", "Yonetim", "Gelecek", "Suresi", "Jinja", "Beta", "script", "/private/"):
			self.assertNotIn(hidden, serialized)
		self.assertNotIn(self.alpha_secret_marker, serialized)

		beta, _headers = self._call(self.harness.beta, language="en")
		self.assertEqual(beta["source"], "builder_page")
		self.assertEqual([summary["route"] for summary in beta["items"]], ["solutions/cloud"])
		self.assertEqual((beta["items"][0]["title"], beta["total"]), ("Beta Cloud Platform", 1))
		self.assertNotIn(self.beta_secret_marker, json.dumps(beta))
		self.assertNotIn("Legacy", json.dumps(beta))

		closed, _headers = self._call(self.harness.alpha, language="de")
		self.assertEqual((closed["items"], closed["total"]), ([], 0))
		for bad_query in ({"page_length": 500}, {"start": -1}, {"prefix": "../etc"}, {"draft": 1}):
			with self.subTest(query=bad_query), self.assertRaises(TrialValidationError):
				self._call(self.harness.alpha, language="tr", **bad_query)


if __name__ == "__main__":
	unittest.main()
