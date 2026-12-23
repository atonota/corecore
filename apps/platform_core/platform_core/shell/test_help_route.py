# SPDX-License-Identifier: MIT
"""AJA-6323 acceptance: page help by route pattern (F9) and the tenant support link (F8).

Requirement G-138: a help topic can also target a route pattern. A field or page
without a help topic shows a generic answer with a request-help action. The
request-help link comes from the tenant setting, never from a fixed address.
"""

import re
import unittest
from pathlib import Path

from platform_core.shell import help_content
from platform_core.shell.test_help_content import resolve, topic
from platform_core.shell.test_help_links import LINKS

SUPPORT = "https://support.tenant.test/new"


def route(name, pattern, layer="Tenant", **values):
	return topic(name, layer, target_type="Route", route_pattern=pattern, app="erpnext", **values)


class RoutePatternTest(unittest.TestCase):
	def test_literal_and_placeholder_segments(self):
		for pattern, path, expected in (
			("/app/sales-invoice", "/app/sales-invoice", True),
			("/app/sales-invoice/", "/app/sales-invoice", True),
			("/app/sales-invoice", "/app/sales-invoice/", True),
			("/app/sales-invoice", "/app/sales-invoice?x=1#top", True),
			("/app/sales-invoice/:name", "/app/sales-invoice/SINV-0001", True),
			("/app/sales-invoice/*", "/app/sales-invoice/SINV-0001", True),
			("/app/sales-invoice/:name", "/app/sales-invoice", False),
			("/app/sales-invoice", "/app/sales-invoice/SINV-0001", False),
			("/app/sales-invoice", "/app/sales-order", False),
			("/app/*/new", "/app/sales-invoice/new", True),
			("", "/app", False),
			("/", "/", True),
		):
			with self.subTest(pattern=pattern, path=path):
				self.assertIs(help_content.route_matches(pattern, path), expected)


class RouteHelpTest(unittest.TestCase):
	def resolve(self, topics, **values):
		args = {
			"route": "/app/sales-invoice/SINV-0001",
			"topics": topics,
			"language": "tr-TR",
			"versions": {"erpnext": "16.1.0"},
			"roles": ["Accounts User"],
			"support_url": SUPPORT,
		}
		args.update(values)
		return help_content.resolve_route_help(**args)

	def test_page_topic_returns_text_and_three_links(self):
		answer = self.resolve([route("page", "/app/sales-invoice/:name", **LINKS)])
		self.assertEqual(answer["source"], "tenant")
		self.assertEqual(answer["topic"], "page")
		self.assertEqual(answer["content"], "Content page")
		self.assertEqual(answer["route_pattern"], "/app/sales-invoice/:name")
		for key, link in LINKS.items():
			self.assertEqual(answer[key], link)

	def test_tenant_before_application_then_more_literal_pattern(self):
		app = route("app", "/app/sales-invoice/:name", "App")
		broad = route("broad", "/app/*/:name")
		exact = route("exact", "/app/sales-invoice/SINV-0001")
		self.assertEqual(self.resolve([app, broad])["topic"], "broad")
		self.assertEqual(self.resolve([broad, exact])["topic"], "exact")
		self.assertEqual(self.resolve([app])["source"], "app")

	def test_other_targets_drafts_roles_language_and_version_are_skipped(self):
		other = route("other", "/app/sales-order/:name")
		candidates = [
			topic("field", "Tenant"),
			route("draft", "/app/sales-invoice/:name", status="Draft"),
			route("private", "/app/sales-invoice/:name", roles=["Accounts Manager"]),
			route("english", "/app/sales-invoice/:name", language="en"),
			route("old", "/app/sales-invoice/:name", version="15.0.0"),
			other,
		]
		self.assertEqual(self.resolve(candidates)["source"], "none")

	def test_page_without_topic_returns_the_tenant_support_link(self):
		answer = self.resolve([])
		self.assertEqual(answer["source"], "none")
		self.assertIsNone(answer["topic"])
		self.assertIsNone(answer["content"])
		self.assertEqual(answer["message"], help_content.NO_PAGE_HELP_MESSAGE)
		self.assertEqual(answer["actions"], [help_content.REQUEST_HELP])
		self.assertEqual(answer["support_url"], SUPPORT)
		self.assertIsNone(answer["tour_url"])
		self.assertIsNone(answer["doc_url"])

	def test_blank_or_unsafe_tenant_setting_returns_no_link(self):
		for setting in (None, "", "  ", "javascript:alert(1)", "http://support.test"):
			with self.subTest(setting=setting):
				self.assertIsNone(self.resolve([], support_url=setting)["support_url"])

	def test_selected_topic_links_never_mix_with_the_tenant_setting(self):
		answer = self.resolve([route("page", "/app/sales-invoice/:name")])
		self.assertIsNone(answer["support_url"])


class FieldSupportLinkTest(unittest.TestCase):
	def test_field_without_topic_returns_the_tenant_support_link(self):
		for answer in (
			resolve([], description="", support_url=SUPPORT),
			resolve([], support_url=SUPPORT),
		):
			with self.subTest(source=answer["source"]):
				self.assertEqual(answer["support_url"], SUPPORT)
				self.assertIsNone(answer["tour_url"])
				self.assertIsNone(answer["doc_url"])

	def test_blank_tenant_setting_returns_no_link(self):
		for setting in (None, "", "  ", "javascript:alert(1)"):
			with self.subTest(setting=setting):
				self.assertIsNone(resolve([], description="", support_url=setting)["support_url"])

	def test_topic_and_unreadable_field_ignore_the_tenant_setting(self):
		self.assertIsNone(resolve([topic("tenant", "Tenant")], support_url=SUPPORT)["support_url"])
		self.assertIsNone(resolve([], readable=False, support_url=SUPPORT)["support_url"])


class NoFixedSupportAddressTest(unittest.TestCase):
	def test_help_modules_hold_no_fixed_web_address(self):
		folder = Path(help_content.__file__).parent
		for name in ("help_content.py", "help.py"):
			with self.subTest(name=name):
				self.assertIsNone(re.search(r"https?://\w", (folder / name).read_text()))


if __name__ == "__main__":
	unittest.main()
