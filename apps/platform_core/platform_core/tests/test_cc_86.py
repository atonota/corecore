# SPDX-License-Identifier: MIT
"""Read one record type on two independent Frappe sites through the metadata API."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platform_core.site_guard import InMemorySessionSiteStore, RequestSiteContext, SiteGuard
from platform_core.tests.test_cc_78 import FakeMeta, meta_api, metadata

DOCTYPE = "CC86 Note"
SITE_A = "a.cc-86.test"
SITE_B = "b.cc-86.test"
USER = "reader@cc-86.test"


class TestCC86(unittest.TestCase):
	def setUp(self):
		title = {"fieldname": "title", "fieldtype": "Data", "label": "Konu"}
		alias = {"fieldname": "custom_alias", "fieldtype": "Data", "label": "Takma ad", "is_custom_field": 1}
		self.sites = {
			SITE_A: {DOCTYPE: FakeMeta(DOCTYPE, [title.copy(), alias])},
			SITE_B: {DOCTYPE: FakeMeta(DOCTYPE, [title.copy()])},
		}

	def read(self, site, endpoint, query_site=""):
		local = SimpleNamespace(site=site, response_headers={})
		runtime = Mock()
		runtime.request_context.return_value = RequestSiteContext(
			active_site=site,
			initialised=True,
			method="GET",
			path=f"/api/method/platform_core.api.meta.{endpoint}",
			command="",
			host_site=site,
			header_site="",
			query_site=query_site,
			edge_forwarded=False,
			has_authorization_header=False,
			raw_session_id=site,
			session_id=site,
			session_user=USER,
			session_site=site,
		)
		runtime.deny.side_effect = PermissionError
		guard = SiteGuard(runtime, InMemorySessionSiteStore())

		def session():
			guard.verify_request(after_auth=True)
			return USER

		frappe = SimpleNamespace(
			local=local,
			session=SimpleNamespace(user=USER),
			db=SimpleNamespace(
				exists=lambda dt, name, cache: name if name in self.sites[local.site] else None
			),
			get_meta=lambda name: self.sites[local.site][name],
			get_roles=lambda user: ["Reader"],
			_=lambda text, context=None: text,
		)
		with (
			patch.object(meta_api, "frappe", frappe),
			patch.object(metadata, "frappe", frappe),
			patch.object(meta_api, "require_session", session),
			patch.object(meta_api, "validate_query"),
			patch.object(meta_api, "conditional_response", lambda payload, user, compact: payload),
			patch.object(metadata, "has_permission", return_value=True),
			patch.object(metadata, "is_system_user", return_value=False),
			patch.object(metadata, "verified_mobile_request", return_value=False),
			patch.object(metadata, "load_metadata_policy", return_value=metadata.MetadataPolicy()),
			patch.object(metadata, "permission_version", return_value="1"),
			patch.object(metadata, "saved_layout", return_value=None),
			# Label translation has its own test (CC-159). Here labels keep their source text.
			patch.object(metadata, "label_translator", return_value=lambda text, **_kwargs: text),
		):
			return getattr(meta_api, endpoint)(doctype=DOCTYPE)

	def test_cc_86_a_alias_appears_only_on_company_a_form(self):
		form = self.read(SITE_A, "get_doctype")["schema"]
		self.assertEqual([field["fieldname"] for field in form["fields"]], ["title", "custom_alias"])
		self.assertEqual(form["fields"][1]["label"], "Takma ad")
		other = self.read(SITE_B, "get_doctype")["schema"]
		self.assertEqual([field["fieldname"] for field in other["fields"]], ["title"])

	def test_cc_86_b_same_type_keeps_company_b_schema(self):
		self.assertEqual(len(self.read(SITE_A, "get_schema")["fields"]), 2)
		schema = self.read(SITE_B, "get_schema")
		self.assertEqual(schema["fields"], [{"fieldname": "title", "fieldtype": "Data", "label": "Konu", "reqd": False, "read_only": False}])

	def test_foreign_site_selector_is_denied_before_metadata_lookup(self):
		for endpoint in ("get_doctype", "get_schema"):
			with self.subTest(endpoint=endpoint), self.assertRaises(PermissionError):
				self.read(SITE_B, endpoint, query_site=SITE_A)
