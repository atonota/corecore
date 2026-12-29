# SPDX-License-Identifier: MIT
"""Every country in scope has a row in every country table (owner decision D-20, 27 December 2026).

The scope is the G20 countries, Cyprus and Northern Cyprus. A country in scope is not open for
sale: `open_markets` stays as it is. Northern Cyprus has no ISO 3166-1 code. Its private code is
for this system only and must not reach a payment, invoice or tax service.
"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
CONFIG = ROOT / "apps" / "platform_core" / "platform_core" / "config"
G20 = [
    "AR",
    "AU",
    "BR",
    "CA",
    "CN",
    "DE",
    "FR",
    "GB",
    "ID",
    "IN",
    "IT",
    "JP",
    "KR",
    "MX",
    "RU",
    "SA",
    "TR",
    "US",
    "ZA",
]
NORTHERN_CYPRUS = "QN"
SCOPE = [*G20, "CY", NORTHERN_CYPRUS]
USER_ASSIGNED = re.compile(r"^(AA|Q[M-Z]|X[A-Z]|ZZ)$")
FORMAT_FIELDS = {
    "locale",
    "date_format",
    "time_format",
    "hour_cycle",
    "number_format",
    "currency",
    "first_day_of_the_week",
    "paper_size",
}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class CountryScopeTest(unittest.TestCase):
    def setUp(self):
        self.locales = load(CONTRACTS / "locales.json")

    def missing(self, codes) -> list[str]:
        return [country for country in SCOPE if country not in codes]

    def test_contract_lists_the_scope(self):
        self.assertEqual(
            sorted(self.locales["country_scope"]["countries"]), sorted(SCOPE)
        )

    def test_scope_does_not_open_a_market(self):
        self.assertEqual(self.locales["open_markets"], ["TR"])
        self.assertEqual(self.locales["open_languages"], ["en", "tr"])

    def test_region_catalogue(self):
        self.assertEqual(
            self.missing(load(CONTRACTS / "region_catalogue.json")["countries"]), []
        )

    def test_measurement_system(self):
        self.assertEqual(
            self.missing(self.locales["measurement_systems"]["countries"]), []
        )

    def test_country_formats(self):
        table = self.locales["country_formats"]["countries"]
        self.assertEqual(self.missing(table), [])
        for country, row in table.items():
            with self.subTest(country):
                self.assertEqual(set(row), FORMAT_FIELDS)

    def test_country_formats_agree_with_the_locale_rows(self):
        rows = self.locales["locale_formats"]["locales"]
        for country, row in self.locales["country_formats"]["countries"].items():
            if row["locale"] in rows:
                with self.subTest(country):
                    self.assertEqual(
                        {key: row[key] for key in FORMAT_FIELDS - {"locale"}},
                        rows[row["locale"]],
                    )

    def test_data_protection_law(self):
        laws = load(CONFIG / "data_protection_laws.json")["laws"]
        self.assertEqual(
            self.missing({country for law in laws for country in law["countries"]}), []
        )

    def test_address_format(self):
        # Northern Cyprus has no billing address: its code must not reach an invoice.
        formats = load(CONTRACTS / "billing_identity.schema.json")["x-address-formats"]
        self.assertEqual(self.missing(formats), [NORTHERN_CYPRUS])

    def test_app_copies_match(self):
        self.assertEqual(
            load(CONFIG / "country_formats.json")["countries"],
            self.locales["country_formats"]["countries"],
        )
        self.assertEqual(
            load(CONFIG / "country_formats.json")["private_countries"],
            self.locales["country_scope"]["private_countries"],
        )
        self.assertEqual(
            load(CONFIG / "region_catalogue.json")["countries"],
            load(CONTRACTS / "region_catalogue.json")["countries"],
        )

    def test_northern_cyprus_has_a_private_code_with_a_reason(self):
        private = self.locales["country_scope"]["private_countries"]
        self.assertEqual(set(private), {NORTHERN_CYPRUS})
        self.assertRegex(NORTHERN_CYPRUS, USER_ASSIGNED)
        self.assertTrue(private[NORTHERN_CYPRUS]["reason"].strip())
        record = load(CONTRACTS / "region_catalogue.json")["countries"][NORTHERN_CYPRUS]
        self.assertRegex(record["alpha3"], r"^Q[M-Z][A-Z]$")
        self.assertRegex(record["numeric"], r"^9[0-9]{2}$")
        # The digits must not claim a code that ISO gave to a country.
        self.assertTrue(record["user_assigned"])

    def test_every_new_law_names_its_source(self):
        for law in load(CONFIG / "data_protection_laws.json")["laws"]:
            if law["law_id"] in {
                "KVKK",
                "GDPR",
                "UK_GDPR",
                "CH_NFADP",
                "US_CCPA_CPRA",
                "CA_PIPEDA",
                "AU_PRIVACY_ACT",
                "RU_152_FZ",
            }:
                continue
            with self.subTest(law["law_id"]):
                self.assertEqual(law["review"], "pending_legal_review")
                self.assertTrue(law["sources"])
                for source in law["sources"]:
                    self.assertTrue(source["url"].startswith("https://"), source)


if __name__ == "__main__":
    unittest.main()
