# SPDX-License-Identifier: MIT
"""HTTP checks for the terms acceptance endpoints and the panel gate (CC-P215, CC-P294).

The user signs in through the real Keycloak callback. Only Keycloak itself is faked. The terms
version, the company, the users and the subjects are made up. Each test removes its own records.
"""

import frappe
from frappe.tests.test_api import FrappeAPITestCase

from platform_core.identity.terms_acceptance import (
	ACCEPTANCE_DOCTYPE,
	COMPANY_DOCTYPE,
	CURRENT_TERMS_ID,
	VERSION_DOCTYPE,
	publish_version,
)
from platform_core.identity.tests import helpers as h

METHOD = "/api/method/platform_core.identity.terms_acceptance."
CURRENT = METHOD + "current_terms"
ACCEPT = METHOD + "accept_terms"
PANEL_CALL = "/api/method/frappe.auth.get_logged_user"
AYSE_SUB = "sub-cc-p215-ayse"
MEHMET_SUB = "sub-cc-p215-mehmet"
TEST_COMPANY = "Terms HTTP Test Company"


class TestTermsAcceptanceHttp(FrappeAPITestCase):
	def setUp(self):
		super().setUp()
		h.clear_links()
		h.ensure_user(h.AYSE)
		h.ensure_user(h.MEHMET)
		frappe.set_user("Administrator")
		self._old_default_company = frappe.db.get_default(COMPANY_DOCTYPE)
		self.ensure_company()
		self.clear_terms()
		self.addCleanup(self.cleanup_company)
		self.addCleanup(self.clear_terms)
		h.refresh()

	@staticmethod
	def ensure_company():
		if not frappe.db.exists(COMPANY_DOCTYPE, TEST_COMPANY):
			company = frappe.get_doc(
				doctype=COMPANY_DOCTYPE,
				company_name=TEST_COMPANY,
				abbr="THC",
				default_currency="TRY",
				country="Türkiye",
			)
			company.name = TEST_COMPANY
			company.db_insert()
		frappe.db.set_default(COMPANY_DOCTYPE, TEST_COMPANY)

	def cleanup_company(self):
		frappe.db.set_default(COMPANY_DOCTYPE, self._old_default_company)
		frappe.db.delete(COMPANY_DOCTYPE, {"name": TEST_COMPANY})
		h.refresh()

	@staticmethod
	def clear_terms():
		# A direct delete: both DocTypes refuse delete through the document.
		frappe.db.delete(ACCEPTANCE_DOCTYPE, {"terms_id": CURRENT_TERMS_ID})
		frappe.db.delete(VERSION_DOCTYPE, {"terms_id": CURRENT_TERMS_ID})
		h.refresh()

	def publish(self, version: str):
		for locale in ("tr", "en-GB"):
			publish_version(
				CURRENT_TERMS_ID,
				version,
				jurisdiction="TR",
				locale=locale,
				document_type="terms_of_use",
				text=f"Sample terms {version} {locale}. Not legal content.",
			)
		h.refresh()

	def signed_in(self, subject: str, email: str):
		client = h.new_client()
		h.login_with_keycloak(client, h.userinfo(subject, email))
		return client

	def accept(self, client, version: str, **extra):
		form = {"terms_version": version, "shown_locale": "tr", **extra}
		return h.request(client.post, ACCEPT, data=form, headers=h.csrf_headers(client))

	def records(self, subject: str) -> int:
		h.refresh()
		return frappe.db.count(ACCEPTANCE_DOCTYPE, {"terms_id": CURRENT_TERMS_ID, "user": subject})

	def test_current_terms_guest_denied(self):
		with h.SiteSettings(), h.jwks_patch():
			self.publish("2026-12-01")
			response = h.request(h.new_client().get, CURRENT)
		self.assertEqual(response.status_code, 403)
		self.assertNotIn("terms_version", response.json.get("message") or {})

	def test_current_terms_foreign_data_denied(self):
		with h.SiteSettings(), h.jwks_patch():
			self.publish("2026-12-01")
			mehmet = self.signed_in(MEHMET_SUB, h.MEHMET)
			self.assertEqual(self.accept(mehmet, "2026-12-01").status_code, 200)
			# Mehmet's acceptance does not count for Ayse. A `user` parameter is not taken.
			ayse = self.signed_in(AYSE_SUB, h.AYSE)
			response = h.request(ayse.get, CURRENT, query_string={"user": h.MEHMET})
		self.assertEqual(response.status_code, 200)
		self.assertFalse(response.json["message"]["accepted"])
		self.assertTrue(response.json["message"]["required"])

	def test_accept_terms_guest_denied(self):
		with h.SiteSettings(), h.jwks_patch():
			self.publish("2026-12-01")
			response = self.accept(h.new_client(), "2026-12-01")
		self.assertEqual(response.status_code, 403)
		self.assertEqual(frappe.db.count(ACCEPTANCE_DOCTYPE, {"terms_id": CURRENT_TERMS_ID}), 0)

	def test_accept_terms_foreign_data_denied(self):
		with h.SiteSettings(), h.jwks_patch():
			self.publish("2026-12-01")
			ayse = self.signed_in(AYSE_SUB, h.AYSE)
			response = self.accept(ayse, "2026-12-01", user=MEHMET_SUB, jurisdiction="GB", country="GB")
		# The record carries the session subject and the company country, never client parameters.
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json["message"]["user"], AYSE_SUB)
		self.assertEqual(response.json["message"]["jurisdiction"], "TR")
		self.assertEqual(self.records(MEHMET_SUB), 0)

	def test_cc_p215_accept_new_version_and_twice(self):
		with h.SiteSettings(), h.jwks_patch():
			self.publish("2026-11-01")
			ayse = self.signed_in(AYSE_SUB, h.AYSE)
			# Before the acceptance the panel call stops with 403.
			self.assertEqual(h.request(ayse.get, PANEL_CALL).status_code, 403)
			# CC-P215-A: the acceptance writes one record and the panel works.
			self.assertEqual(self.accept(ayse, "2026-11-01").status_code, 200)
			self.assertEqual(self.records(AYSE_SUB), 1)
			self.assertEqual(h.request(ayse.get, PANEL_CALL).json.get("message"), h.AYSE)
			# CC-P215-C: the same version again leaves one record.
			self.assertEqual(self.accept(ayse, "2026-11-01").status_code, 200)
			self.assertEqual(self.records(AYSE_SUB), 1)
			# CC-P215-B: a new version stops the next panel call with 403.
			self.publish("2026-12-01")
			response = h.request(ayse.get, PANEL_CALL)
			self.assertEqual(response.status_code, 403)
			self.assertEqual(response.json.get("exc_type"), "TermsNotAccepted")
			# The read endpoint stays open and names the new version.
			current = h.request(ayse.get, CURRENT)
			self.assertEqual(current.status_code, 200)
			self.assertEqual(current.json["message"]["terms_version"], "2026-12-01")
			self.assertEqual(self.accept(ayse, "2026-12-01").status_code, 200)
			self.assertEqual(h.request(ayse.get, PANEL_CALL).status_code, 200)
			self.assertEqual(self.records(AYSE_SUB), 2)
