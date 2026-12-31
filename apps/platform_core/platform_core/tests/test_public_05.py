# SPDX-License-Identifier: MIT
"""CC-P622 (PUBLIC-05): public page fields follow an explicit allowlist.

Expected behaviour from task CC-P622 and `contracts/platform_core-shell.openapi.yaml`:

- Acceptance A: a field newly added to the page model (or to its `Web Page Block` rows) never
  reaches the published projection, for guests, signed-in editors, an unauthorized role and AI tools.
- Acceptance B: a related private field stays closed. A listed field with Frappe field permission
  (`permlevel > 0`) on the page or on its child table rows is left out of the projection.

The checks run on two isolated `public_01` companies with synthetic data only.
"""

from __future__ import annotations

import json
import secrets
from types import SimpleNamespace

from platform_core.tests.test_public_01 import ALPHA_BILLING, ALPHA_EDITOR, Public01Case


def _field(fieldname: str, fieldtype: str, *, permlevel: int = 0, options: str | None = None) -> SimpleNamespace:
	return SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, permlevel=permlevel, options=options)


class TestPublic05FieldAllowlist(Public01Case):
	"""Allowlist of record fields intersected with Frappe field permissions."""

	def _link_block_meta(self, **permlevels: int) -> None:
		site = self.harness.alpha
		site.metas["Web Page"] = tuple(
			_field("page_blocks", "Table", options="Web Page Block") if entry.fieldname == "page_blocks" else entry
			for entry in site.metas["Web Page"]
		)
		site.metas["Web Page Block"] = tuple(
			_field(fname, ftype, permlevel=permlevels.get(fname, 0))
			for fname, ftype in (("web_template", "Link"), ("web_template_values", "JSON"), ("hide_block", "Check"))
		)

	def _read_as_everyone(self, company_site, route: str, language: str) -> list[str]:
		payloads = []
		for user, sid in (("Guest", "Guest"), (ALPHA_EDITOR, self.alpha_editor_sid), (ALPHA_BILLING, self.alpha_billing_sid)):
			status, page, _headers = self._call_get_public_page(company_site, route=route, language=language, user=user, sid=sid)
			self.assertEqual(status, 200)
			payloads.append(json.dumps(page))
		self.harness.activate(company_site, user=ALPHA_EDITOR, sid=self.alpha_editor_sid)
		payloads.append(json.dumps(self.public_page_ai_tools.read_public_page(route=route, language=language)))
		return payloads

	def test_public_05_a_new_model_field_never_reaches_the_publication(self) -> None:
		marker = f"new-field-{secrets.token_hex(8)}"
		self._link_block_meta()
		self.harness.alpha.metas["Web Page"] += (_field("custom_partner_margin", "Small Text"),)
		self.harness.alpha.metas["Web Page Block"] += (_field("custom_owner_note", "Data"),)
		cloud_tr = self.harness.alpha.records["Web Page"]["WP-PUBLIC-01-CLOUD-TR"]
		cloud_tr["custom_partner_margin"] = marker
		cloud_tr["page_blocks"][0]["custom_owner_note"] = marker
		self.harness.beta.metas["Builder Page"] += (_field("custom_partner_margin", "Small Text"),)
		self.harness.beta.records["Builder Page"]["BP-PUBLIC-01-CLOUD-EN"]["custom_partner_margin"] = marker

		for payload in self._read_as_everyone(self.harness.alpha, "solutions/cloud", "tr"):
			self.assertIn("Kurumsal Bulut", payload)
			self.assertNotIn(marker, payload)
		status, beta_page, _headers = self._call_get_public_page(self.harness.beta, route="solutions/cloud", language="en")
		self.assertEqual(status, 200)
		self.assertIn("Beta Published Cloud Offer", json.dumps(beta_page))
		self.assertNotIn(marker, json.dumps(beta_page))
		self.assertNotIn("Kurumsal Bulut", json.dumps(beta_page))

	def test_public_05_b_related_private_field_stays_closed(self) -> None:
		self._link_block_meta(web_template_values=1)
		self.harness.alpha.metas["Web Page"] = tuple(
			_field(entry.fieldname, entry.fieldtype, permlevel=1) if entry.fieldname == "meta_description" else entry
			for entry in self.harness.alpha.metas["Web Page"]
		)
		self.harness.beta.metas["Builder Page"] = tuple(
			_field(entry.fieldname, entry.fieldtype, permlevel=2) if entry.fieldname == "meta_description" else entry
			for entry in self.harness.beta.metas["Builder Page"]
		)

		for payload in self._read_as_everyone(self.harness.alpha, "solutions/cloud", "tr"):
			page = json.loads(payload)
			self.assertEqual([block["kind"] for block in page["blocks"]], ["hero"])
			self.assertEqual(page["blocks"][0]["values"], {})
			self.assertNotIn("Kurumsal Bulut", payload)
			self.assertIsNone(page["seo"]["meta_description"])
			self.assertEqual(page["seo"]["meta_title"], "Bulut Cozumleri | Alpha")
		status, beta_page, _headers = self._call_get_public_page(self.harness.beta, route="solutions/cloud", language="en")
		self.assertEqual(status, 200)
		self.assertIsNone(beta_page["seo"]["meta_description"])
		self.assertEqual(beta_page["seo"]["meta_title"], "Beta Cloud Platform")

		self._link_block_meta(hide_block=1)
		status, page, _headers = self._call_get_public_page(self.harness.alpha, route="solutions/cloud", language="tr")
		self.assertEqual(status, 200)
		self.assertIn("Kurumsal Bulut", json.dumps(page))
		self.assertNotIn("Gizli Taslak Blok", json.dumps(page))
