# SPDX-License-Identifier: MIT
"""CC-P631 (PUBLIC-14): each App registers its own public content source.

Expected behaviour from task CC-P631 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: an ERP product summary, a project progress page and an accounting donation total,
  each declared by its own App in `public_page_providers`, are served through the same
  `get_public_page` contract (`PublicPage` schema) with company-scoped fake data.
- Acceptance B: a module closed on the site (`closed_app_modules`) serves no content: its route
  returns the same 404 as a missing route and the source leaves `available_sources`. With no
  ERPNext or project App installed the registry stays empty and Web Page keeps working.
- Authorization: two isolated `public_01` companies and an unauthorized role in the same company.

The providers below stand in for the missing business Apps. All data is synthetic `public_14` data.
"""

from __future__ import annotations

import json
import sys
import unittest

from platform_core.tests.test_public_01 import (
	ALPHA_BILLING,
	ALPHA_EDITOR,
	SCHEMA_SNAPSHOT,
	Public01Case,
	TrialPermissionError,
)

FAKE_CONTENT = {
	"erp_product_summary": ("products/summary", {"alpha": "12 products", "beta": "3 products"}),
	"project_progress": ("projects/progress", {"alpha": "4 of 5 tasks done", "beta": "1 of 9 tasks done"}),
	"donation_total": ("donations/total", {"alpha": "TRY 1,250.00 raised", "beta": "TRY 80.00 raised"}),
}
APP_SOURCES = {
	"erpnext": "erp_product_summary",
	"projects": "project_progress",
	"accounting": "donation_total",
}


class FakeAppSource:
	"""Stand-in provider of one business App. It reads only data of the active company site."""

	def __init__(self, source_key: str) -> None:
		self.source_key = source_key
		self.doctype = "Web Page"

	def resolve_page(self, *, route: str, requested_tag: str, requested_language: str, site_gateway):
		from platform_core.shell.public_page import PublicPage, PublicPageBlock, PublicPageSeo

		expected_route, by_company = FAKE_CONTENT[self.source_key]
		if route != expected_route:
			return None
		summary = by_company[site_gateway.active_site().split(".")[0]]
		return PublicPage(
			source=self.source_key, route=route, language=requested_language, title=summary,
			html=f"<section><p>{summary}</p></section>",
			blocks=(PublicPageBlock(block_id="summary", kind="section", values={"summary": summary}),),
			seo=PublicPageSeo(meta_title=summary, meta_description=None, meta_image=None, canonical_path=f"/{route}"),
		)


def build_fake_app_source(app_name: str) -> FakeAppSource:
	return FakeAppSource(APP_SOURCES[app_name])


class Public14AppSourceCase(unittest.TestCase):
	"""Reuses the isolated `public_01` companies through the product HTTP entry point."""

	_call_get_public_page = Public01Case._call_get_public_page
	_call_get_public_page_source = Public01Case._call_get_public_page_source

	def setUp(self) -> None:
		Public01Case.setUp(self)
		self.installed_apps = ["frappe", "platform_core", *APP_SOURCES]
		self.closed_apps: list[str] = []
		frappe_stub = sys.modules["frappe"]
		frappe_stub.get_installed_apps = lambda *_args, **_kwargs: list(self.installed_apps)
		frappe_stub.get_hooks = self._app_hooks
		original_activate = self.harness.activate

		def activate_with_closed_modules(*args, **kwargs) -> None:
			original_activate(*args, **kwargs)
			self.harness.conf["closed_app_modules"] = list(self.closed_apps)

		self.harness.activate = activate_with_closed_modules
		self.schemas = json.loads(SCHEMA_SNAPSHOT.read_text(encoding="utf-8"))

	def _app_hooks(self, hook_name: str, default=None, app_name: str | None = None):
		if hook_name != "public_page_providers" or app_name not in APP_SOURCES:
			return default if default is not None else []
		factory = f"{__name__}.{app_name}_source"
		return {APP_SOURCES[app_name]: [factory]}

	def _serve(self, company_site, source_key: str) -> tuple[int, dict[str, object]]:
		company_site.selected_source = source_key
		status, payload, _headers = self._call_get_public_page(
			company_site, route=FAKE_CONTENT[source_key][0], language="tr"
		)
		return status, payload

	def test_public_14_a_each_app_source_serves_the_same_contract(self) -> None:
		from platform_core.tests.test_shell_contract import matches

		for source_key, (route, by_company) in FAKE_CONTENT.items():
			for company_site, company in ((self.harness.alpha, "alpha"), (self.harness.beta, "beta")):
				with self.subTest(source=source_key, company=company):
					status, page = self._serve(company_site, source_key)
					self.assertEqual(status, 200)
					self.assertEqual((page["source"], page["route"]), (source_key, route))
					self.assertEqual(page["title"], by_company[company])
					self.assertTrue(matches(page, self.schemas["PublicPage"], self.schemas))

		self.harness.alpha.selected_source = "web_page"
		config, _headers = self._call_get_public_page_source(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid
		)
		self.assertEqual(config["available_sources"], ["web_page", *sorted(FAKE_CONTENT)])
		with self.assertRaises(TrialPermissionError):
			self._call_get_public_page_source(self.harness.alpha, user=ALPHA_BILLING, sid=self.alpha_billing_sid)

	def test_public_14_b_closed_module_serves_no_content_and_empty_registry_keeps_web_page(self) -> None:
		_missing_status, missing, _headers = self._call_get_public_page(
			self.harness.alpha, route="no/such-page", language="tr"
		)
		self.closed_apps = ["erpnext"]
		status, payload = self._serve(self.harness.alpha, "erp_product_summary")
		self.assertEqual((status, payload), (404, missing))
		self.assertEqual(self._serve(self.harness.alpha, "donation_total")[0], 200)

		self.harness.alpha.selected_source = "web_page"
		config, _headers = self._call_get_public_page_source(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid
		)
		self.assertEqual(config["available_sources"], ["web_page", "donation_total", "project_progress"])

		self.installed_apps = ["frappe", "platform_core", "accounting"]
		self.closed_apps = []
		self.assertEqual(self._serve(self.harness.alpha, "project_progress")[0], 404)
		self.installed_apps = ["frappe", "platform_core"]
		self.harness.alpha.selected_source = "web_page"
		config, _headers = self._call_get_public_page_source(
			self.harness.alpha, user=ALPHA_EDITOR, sid=self.alpha_editor_sid
		)
		self.assertEqual(config["available_sources"], ["web_page"])
		status, page, _headers = self._call_get_public_page(self.harness.alpha, route="about", language="tr")
		self.assertEqual((status, page["source"]), (200, "web_page"))


erpnext_source = lambda: build_fake_app_source("erpnext")  # noqa: E731
projects_source = lambda: build_fake_app_source("projects")  # noqa: E731
accounting_source = lambda: build_fake_app_source("accounting")  # noqa: E731


if __name__ == "__main__":
	unittest.main()
