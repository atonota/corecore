# SPDX-License-Identifier: MIT
# ruff: noqa: RUF001
"""CC-P281: a document for an outside recipient uses the recipient's language.

Expected behaviour comes from task CC-P281:

- CC-P281-A: a Turkish tenant sends a quote to a German recipient. The quote is in German.
- CC-P281-B: the bilingual mode opens with tr and en. Every row shows both languages.
- CC-P281-C: the recipient's language is unknown. The document is in the tenant language and
  the warning field is filled.

The tests call `CounterpartyDocumentService.render_quote`, the place where the product builds the
document. The site settings are read by `SiteDocumentSettings`. When no Frappe bench is installed,
only the framework boundary is stood in. Each test uses its own made up recipient and quote.
"""

import sys
import types
import unittest
from unittest.mock import patch

from platform_core.sdk.counterparty import (
	BILINGUAL,
	COUNTERPARTY_FIRST,
	LANGUAGE_UNKNOWN,
	LANGUAGE_UNSUPPORTED,
	CounterpartyDocumentService,
	CounterpartyProfile,
	SiteDocumentSettings,
	TenantDocumentSettings,
)


def _quote(number, descriptions):
	return {
		"number": number,
		"issued_on": "2026-12-26",
		"valid_until": "2027-01-25",
		"currency": "EUR",
		"lines": [
			{"line_id": "1", "description": descriptions, "net": {"value": "1234.50", "currency": "EUR"}},
		],
		"totals": {
			"net": {"value": "1234.50", "currency": "EUR"},
			"tax": {"value": "246.90", "currency": "EUR"},
			"gross": {"value": "1481.40", "currency": "EUR"},
		},
	}


class FixedSettings:
	def __init__(self, settings):
		self._settings = settings

	def document_settings(self):
		return self._settings


def _site_frappe(tenant_language, site_config, sender_language="tr"):
	"""Stand-in for the Frappe boundary. The sender is a site user whose language is set."""
	frappe = types.ModuleType("frappe")
	frappe.session = types.SimpleNamespace(user="sender@example.test")
	reads = []

	def get_single_value(doctype, field):
		reads.append((doctype, field))
		if (doctype, field) != ("System Settings", "language"):
			raise AssertionError(f"unexpected setting {doctype}.{field}")
		return tenant_language

	def get_value(doctype, name, field):
		reads.append((doctype, field))
		return sender_language

	frappe.db = types.SimpleNamespace(get_single_value=get_single_value, get_value=get_value)
	frappe.get_site_config = lambda: dict(site_config)
	return frappe, reads


class CounterpartyLanguageTest(unittest.TestCase):
	def test_cc_p281_a_turkish_tenant_sends_german_quote(self):
		frappe, reads = _site_frappe("tr", {})
		recipient = CounterpartyProfile(email="Einkauf@Kunde-A.example", language="de-DE", region="DE")
		quote = _quote("TKL-A-0001", {"tr": "Kurulum hizmeti", "de": "Installationsleistung"})

		with patch.dict(sys.modules, {"frappe": frappe}):
			document = CounterpartyDocumentService(SiteDocumentSettings()).render_quote(quote, recipient)

		self.assertEqual(document.language, "de")
		self.assertEqual(document.languages, ("de",))
		self.assertEqual(document.warnings, ())
		self.assertEqual(document.recipient, "einkauf@kunde-a.example")
		texts = {row.key: row.texts[0] for row in document.rows}
		values = {row.key: row.values[0] for row in document.rows}
		self.assertEqual(texts["title"], "Angebot")
		self.assertEqual(texts["line:1"], "Installationsleistung")
		self.assertEqual(values["issued_on"], "26. Dezember 2026")
		self.assertEqual(values["gross"], "1.481,40 EUR")
		self.assertEqual(document.legal_language, "de")
		self.assertEqual(
			texts["legal_language"], "Die rechtlich verbindliche Sprache dieses Dokuments ist Deutsch."
		)
		self.assertIn('<article class="counterparty-document" lang="de">', document.html)
		self.assertNotIn("Teklif", document.html)
		# The sender's own language is never read.
		self.assertEqual(reads, [("System Settings", "language")])

	def test_cc_p281_b_bilingual_tr_en_shows_every_row_in_both(self):
		frappe, _reads = _site_frappe("tr", {"counterparty_document": {"column_order": "tenant_first"}})
		recipient = CounterpartyProfile(email="buyer@client-b.example", language="en-GB")
		quote = _quote("TKL-B-0002", {"tr": "Yazılım lisansı", "en": "Software licence"})

		with patch.dict(sys.modules, {"frappe": frappe}):
			document = CounterpartyDocumentService(SiteDocumentSettings()).render_quote(
				quote, recipient, mode=BILINGUAL
			)

		self.assertTrue(document.bilingual)
		self.assertEqual(document.languages, ("tr", "en"))
		self.assertEqual(document.language, "en")
		self.assertEqual(document.warnings, ())
		for row in document.rows:
			self.assertEqual(len(row.texts), 2, row.key)
			self.assertTrue(all(row.texts), row.key)
			self.assertEqual(len(row.values), 2, row.key)
		rows = {row.key: row for row in document.rows}
		self.assertEqual(rows["title"].texts, ("Teklif", "Quote"))
		self.assertEqual(rows["line:1"].texts, ("Yazılım lisansı", "Software licence"))
		self.assertEqual(rows["net"].values, ("1.234,50 EUR", "1,234.50 EUR"))
		self.assertEqual(rows["issued_on"].values, ("26 Aralık 2026", "26 December 2026"))
		# The binding language is stated in both columns. With no setting it is the tenant language.
		self.assertEqual(document.legal_language, "tr")
		self.assertEqual(
			rows["legal_language"].texts,
			(
				"Bu belgenin hukuken geçerli dili Türkçedir.",
				"The legally binding language of this document is Turkish.",
			),
		)
		self.assertEqual(document.html.count('<td lang="tr">'), len(document.rows))
		self.assertEqual(document.html.count('<td lang="en">'), len(document.rows))

	def test_cc_p281_c_unknown_language_uses_tenant_language_with_warning(self):
		frappe, _reads = _site_frappe("tr", {})
		recipient = CounterpartyProfile(email="info@firma-c.example")
		quote = _quote("TKL-C-0003", {"tr": "Danışmanlık", "en": "Consulting"})

		with patch.dict(sys.modules, {"frappe": frappe}):
			document = CounterpartyDocumentService(SiteDocumentSettings()).render_quote(quote, recipient)

		self.assertEqual(document.language, "tr")
		self.assertEqual(document.languages, ("tr",))
		self.assertTrue(document.warnings)
		self.assertEqual([warning.code for warning in document.warnings], [LANGUAGE_UNKNOWN])
		self.assertEqual({row.key: row.texts[0] for row in document.rows}["title"], "Teklif")


class CounterpartyDocumentRulesTest(unittest.TestCase):
	def test_column_order_comes_from_tenant_setting(self):
		settings = FixedSettings(
			TenantDocumentSettings("tr", column_order=COUNTERPARTY_FIRST, legal_language="en")
		)
		recipient = CounterpartyProfile(email="order@client-d.example", language="en")
		document = CounterpartyDocumentService(settings).render_quote(
			_quote("TKL-D-0004", {"tr": "Destek", "en": "Support"}), recipient, mode=BILINGUAL
		)
		self.assertEqual(document.languages, ("en", "tr"))
		self.assertEqual(document.legal_language, "en")
		self.assertEqual(
			{row.key: row for row in document.rows}["legal_language"].texts[1],
			"Bu belgenin hukuken geçerli dili İngilizcedir.",
		)

	def test_unsupported_language_falls_back_to_tenant_with_warning(self):
		settings = FixedSettings(TenantDocumentSettings("tr"))
		recipient = CounterpartyProfile(email="achat@client-e.example", language="fr-FR")
		document = CounterpartyDocumentService(settings).render_quote(
			_quote("TKL-E-0005", {"tr": "Eğitim"}), recipient
		)
		self.assertEqual(document.languages, ("tr",))
		self.assertEqual([warning.code for warning in document.warnings], [LANGUAGE_UNSUPPORTED])
		self.assertEqual(recipient.region, "FR")

	def test_profile_round_trip_and_validation(self):
		profile = CounterpartyProfile(email="x@client-f.example", language="de_at")
		self.assertEqual(
			profile.to_dict(), {"email": "x@client-f.example", "language": "de-AT", "region": "AT"}
		)
		self.assertEqual(CounterpartyProfile.from_dict(profile.to_dict()), profile)
		with self.assertRaises(ValueError):
			CounterpartyProfile(email="not-an-email")
		with self.assertRaises(ValueError):
			CounterpartyProfile(email="x@client-f.example", region="DEU")


if __name__ == "__main__":
	unittest.main()
