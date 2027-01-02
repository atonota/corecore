"""Checks for the language and notification contract (AJA-1776, parent AJA-1733).

The contract files are:
- contracts/locales.json: the only list of open languages and the measurement system of each country.
- contracts/critical_messages.json: critical message keys and where they are used.
- contracts/terms_acceptance.schema.json: the terms acceptance record.
- contracts/billing_identity.schema.json: address schema and tax number result.
- contracts/locale-and-notifications.md: the rules in plain words.

Standard library only. Keycloak and Frappe are not needed.

Run: python3 -I -m unittest discover -s contracts/tests -v
"""

from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from decimal import Decimal
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[1]
ROOT = CONTRACTS.parent
LOCALES = CONTRACTS / "locales.json"
CURRENCIES = CONTRACTS / "currencies.json"
FORMATS_COPY = ROOT / "apps" / "platform_core" / "platform_core" / "config" / "locale_formats.json"
MEASUREMENT_COPY = ROOT / "apps" / "platform_core" / "platform_core" / "config" / "measurement_systems.json"
sys.path.insert(0, str(ROOT / "apps" / "platform_core"))
from platform_core import translation_catalog  # noqa: E402
CURRENCIES_COPY = ROOT / "apps" / "platform_core" / "platform_core" / "config" / "currencies.json"
CRITICAL = CONTRACTS / "critical_messages.json"
TERMS = CONTRACTS / "terms_acceptance.schema.json"
BILLING = CONTRACTS / "billing_identity.schema.json"
BILLING_COPY = ROOT / "apps" / "platform_core" / "platform_core" / "config" / "billing_identity.schema.json"
DOC = CONTRACTS / "locale-and-notifications.md"
CONTRACTS_DOC = ROOT / "docs" / "contracts.md"
KEYCLOAK_THEME = ROOT / "identity" / "keycloak" / "themes" / "identity"

SURFACES = {"backend", "keycloak", "ui"}
KEYCLOAK_THEME_TYPES = {"login", "account", "email"}
TAX_ID_RESULTS = {"valid", "invalid", "unavailable"}
PROCESS_MODULES = {"subprocess", "os", "pty", "multiprocessing"}
LANGUAGE = re.compile(r"^[a-z]{2}$")
LOCALE = re.compile(r"^[a-z]{2}(-[A-Z]{2})?$")
CRITICAL_KEY = re.compile(r"^[a-z]+(\.[a-z_]+)+$")
TEMPLATE_MESSAGE = re.compile(
    r"""_\(\s*(["'])(?P<source>.*?)\1(?:\s*,\s*context\s*=\s*(["'])(?P<context>.*?)\3)?\s*\)""",
    re.DOTALL,
)
NAMED_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
PRESS_STATUS_PAGES = ROOT / "apps" / "press_tr" / "press_tr" / "status_pages.py"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def open_languages() -> list[str]:
    return load(LOCALES)["open_languages"]


def translated_languages() -> list[str]:
    """Languages that must hold every critical message. Other open languages fall back to English."""
    return load(LOCALES)["translated_languages"]


def read_properties(path: Path) -> dict[str, str]:
    messages = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith(("#", "!")):
            continue
        key, separator, message_text = line.partition("=")
        if separator:
            messages[key.strip()] = message_text.strip()
    return messages


def read_frappe_catalog(path: Path) -> list[list[str]]:
    return translation_catalog.read_rows(path)


def source_files(app_dir: Path) -> list[Path]:
    """Return source files of a Frappe app, without its tests and translation files.

    The folder is read directly, so no Git process is needed. Hidden folders and
    node_modules hold no app source and are skipped.
    """
    files = []
    for path in sorted(app_dir.rglob("*")):
        parts = path.relative_to(app_dir).parts
        if any(part.startswith(".") or part == "node_modules" for part in parts):
            continue
        if "translations" in parts[:-1] or "tests" in parts[:-1] or path.name.startswith("test_"):
            continue
        if path.suffix in {".py", ".js", ".html", ".json"} and path.is_file():
            files.append(path)
    return files


def resolve_notification_locale(
    recipient: str | None, tenant: str | None, *, department: str | None = None, system: str | None = None
) -> str:
    """Executable form of the notification language rule in the contract.

    The order comes from locales.json. A value counts only when its language is open.
    """
    locales = load(LOCALES)
    values = {
        "recipient": recipient,
        "department": department,
        "tenant": tenant,
        "system": system,
        "default": locales["default_locale"],
    }
    for source in locales["notification_locale_order"]:
        candidate = values[source]
        if candidate and candidate.split("-")[0] in locales["open_languages"]:
            return candidate
    raise AssertionError("the default locale must always resolve")


class OpenLanguagesTest(unittest.TestCase):
    def test_list_shape(self):
        locales = load(LOCALES)
        languages = locales["open_languages"]
        # The product owner keeps only English and Turkish open (27 December 2026).
        self.assertEqual(languages, ["en", "tr"])
        self.assertEqual(len(languages), len(set(languages)))
        for language in languages:
            self.assertRegex(language, LANGUAGE)

    def test_default_locale_is_en_gb_and_open(self):
        locales = load(LOCALES)
        self.assertEqual(locales["default_locale"], "en-GB")
        self.assertIn(locales["default_locale"].split("-")[0], locales["open_languages"])

    def test_translated_languages_are_open(self):
        # A critical message must exist in these languages. The other open languages show English.
        locales = load(LOCALES)
        self.assertEqual(locales["translated_languages"], ["en", "tr"])
        self.assertLessEqual(set(locales["translated_languages"]), set(locales["open_languages"]))

    def test_open_markets(self):
        self.assertEqual(load(LOCALES)["open_markets"], ["TR"])

    def test_no_other_contract_file_copies_the_list(self):
        for path in sorted(CONTRACTS.glob("*.json")):
            if path == LOCALES:
                continue
            with self.subTest(path.name):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn('"open_languages"', text)
                self.assertNotIn('"supported_locales"', text)
                self.assertNotIn('"supportedLocales"', text)


class MeasurementSystemsTest(unittest.TestCase):
    """Each country has metric or imperial, and the app keeps an exact copy (CC-P247)."""

    def setUp(self):
        self.table = load(LOCALES)["measurement_systems"]

    def test_every_country_has_metric_or_imperial(self):
        self.assertEqual(self.table["default"], "metric")
        self.assertGreaterEqual(len(self.table["countries"]), 249)
        for country, system in self.table["countries"].items():
            with self.subTest(country):
                self.assertRegex(country, r"^[A-Z]{2}$")
                self.assertIn(system, {"metric", "imperial"})

    def test_turkey_is_metric_and_united_states_is_imperial(self):
        self.assertEqual(self.table["countries"]["TR"], "metric")
        self.assertEqual(self.table["countries"]["US"], "imperial")

    def test_app_copy_matches_the_contract(self):
        copy = load(MEASUREMENT_COPY)
        self.assertEqual(copy["default"], self.table["default"])
        self.assertEqual(copy["countries"], self.table["countries"])


class CurrenciesContractTest(unittest.TestCase):
    """ISO 4217 minor-unit digits and cash increments live in contracts/currencies.json (CC-P262)."""

    def setUp(self):
        self.contract = load(CURRENCIES)

    def test_required_iso_4217_minor_units_and_cash_increments(self):
        minor_units = self.contract["minor_units"]
        self.assertEqual(minor_units["JPY"], 0)
        self.assertEqual(minor_units["TRY"], 2)
        self.assertEqual(minor_units["KWD"], 3)
        self.assertEqual(minor_units["CHF"], 2)
        self.assertEqual(self.contract["cash_increments"]["CHF"], "0.05")
        for code, minor_digits in minor_units.items():
            with self.subTest(code=code):
                self.assertRegex(code, r"^[A-Z]{3}$")
                self.assertIn(minor_digits, {0, 2, 3, 4})
        for code, raw_step in self.contract["cash_increments"].items():
            with self.subTest(cash_code=code):
                self.assertIn(code, minor_units)
                step = Decimal(raw_step)
                minor = Decimal(1).scaleb(-minor_units[code])
                self.assertGreater(step, 0)
                self.assertEqual(step.quantize(minor), step)

    def test_app_copy_matches_the_contract(self):
        copy = load(CURRENCIES_COPY)
        self.assertEqual(copy["minor_units"], self.contract["minor_units"])
        self.assertEqual(copy["cash_increments"], self.contract["cash_increments"])


class LocaleFormatsTest(unittest.TestCase):
    """One row of regional formats per market locale, and an exact app copy (CC-P334)."""

    def setUp(self):
        self.table = load(LOCALES)["locale_formats"]

    def test_every_row_has_the_same_fields(self):
        fields = {
            "date_format",
            "time_format",
            "hour_cycle",
            "number_format",
            "currency",
            "first_day_of_the_week",
            "paper_size",
        }
        self.assertIn("tr-TR", self.table["locales"])
        for tag, row in self.table["locales"].items():
            with self.subTest(tag):
                self.assertRegex(tag, LOCALE)
                self.assertEqual(set(row), fields)
                self.assertIn(row["paper_size"], {"A4", "Letter"})
                self.assertIn(row["first_day_of_the_week"], {"Monday", "Sunday"})
                self.assertIn(row["hour_cycle"], {"h12", "h23"})
                self.assertRegex(row["currency"], r"^[A-Z]{3}$")

    def test_letter_only_in_the_united_states_and_canada(self):
        for tag, row in self.table["locales"].items():
            with self.subTest(tag):
                expected = "Letter" if tag.endswith(("-US", "-CA")) else "A4"
                self.assertEqual(row["paper_size"], expected)

    def test_every_open_language_has_a_default_locale(self):
        defaults = self.table["language_defaults"]
        # Rows of closed languages stay, so their regional formats are ready.
        self.assertLessEqual(set(open_languages()), set(defaults))
        for language, tag in defaults.items():
            with self.subTest(language):
                self.assertEqual(tag.split("-")[0], language)
                self.assertIn(tag, self.table["locales"])

    def test_app_copy_matches_the_contract(self):
        copy = load(FORMATS_COPY)
        self.assertEqual(copy["language_defaults"], self.table["language_defaults"])
        self.assertEqual(copy["locales"], self.table["locales"])


class CriticalMessagesTest(unittest.TestCase):
    def setUp(self):
        self.messages = load(CRITICAL)["messages"]

    def test_examples_from_the_task_are_critical(self):
        keys = {message["key"] for message in self.messages}
        for key in ("auth.sign_in_failed", "auth.account_locked", "billing.payment_failed"):
            self.assertIn(key, keys)

    def test_every_entry_has_name_purpose_and_places(self):
        keys = [message["key"] for message in self.messages]
        self.assertEqual(len(keys), len(set(keys)), "a key is written twice")
        for message in self.messages:
            with self.subTest(message["key"]):
                self.assertRegex(message["key"], CRITICAL_KEY)
                self.assertTrue(message["purpose"].strip())
                self.assertTrue(message["used_in"], "the key has no place of use")
                for place in message["used_in"]:
                    self.assertIn(place["surface"], SURFACES)
                    if place["surface"] == "keycloak":
                        self.assertIn(place["theme"], KEYCLOAK_THEME_TYPES)
                        self.assertTrue(place["message_key"])
                    elif place["surface"] == "backend":
                        self.assertTrue((ROOT / place["app"]).is_dir(), place["app"])
                        self.assertTrue(place["source"].strip())
                        if "template" in place:
                            template_file = ROOT / place["app"] / place["template"]
                            self.assertTrue(template_file.is_file(), place["template"])
                    else:
                        self.assertEqual(place["repo"], "atonota-web")
                        self.assertTrue(place["message_key"])

    def test_keycloak_key_exists_in_every_translated_language(self):
        for message in self.messages:
            for place in message["used_in"]:
                if place["surface"] != "keycloak":
                    continue
                folder = KEYCLOAK_THEME / place["theme"] / "messages"
                for language in translated_languages():
                    with self.subTest(key=message["key"], language=language):
                        path = folder / f"messages_{language}.properties"
                        self.assertTrue(path.is_file(), f"{path} is missing")
                        text = read_properties(path).get(place["message_key"], "")
                        self.assertTrue(text, f"{place['message_key']} is missing in {path.name}")

    def test_locked_account_text_matches_failed_sign_in(self):
        # The same text keeps a locked account from telling that the account exists.
        places = {
            message["key"]: [place for place in message["used_in"] if place["surface"] == "keycloak"]
            for message in self.messages
        }
        failed = {place["theme"]: place["message_key"] for place in places["auth.sign_in_failed"]}
        self.assertTrue(places["auth.account_locked"], "auth.account_locked has no keycloak place")
        for place in places["auth.account_locked"]:
            self.assertIn(place["theme"], failed, "auth.sign_in_failed has no text in the same theme")
            folder = KEYCLOAK_THEME / place["theme"] / "messages"
            # Every open language with its own file must keep the rule, also a partly translated one.
            # Both keys are missing together, so both fall back to the same English text (CC-P334).
            for language in open_languages():
                path = folder / f"messages_{language}.properties"
                if language not in translated_languages() and not path.is_file():
                    continue
                with self.subTest(theme=place["theme"], language=language):
                    texts = read_properties(path)
                    locked_text = texts.get(place["message_key"], "")
                    failed_text = texts.get(failed[place["theme"]], "")
                    if language in translated_languages():
                        self.assertTrue(locked_text)
                    self.assertEqual(locked_text, failed_text)

    def test_contract_tests_start_no_process(self):
        # The contract tests only read files. A process call would need a security exception.
        for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
            with self.subTest(file=path.name):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                imported = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imported.update(alias.name.split(".")[0] for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imported.add(node.module.split(".")[0])
                self.assertFalse(imported & PROCESS_MODULES, "contract tests must not start a process")

    def test_backend_message_exists_in_every_translated_language(self):
        for message in self.messages:
            for place in message["used_in"]:
                if place["surface"] != "backend":
                    continue
                app_dir = ROOT / place["app"]
                required_texts = [(place["source"], place.get("context"))]
                template_rel = place.get("template")
                if template_rel:
                    template_file = app_dir / template_rel
                    self.assertTrue(template_file.is_file(), f"{template_file} is missing")
                    template_source = template_file.read_text(encoding="utf-8")
                    extracted = [
                        (match.group("source"), match.group("context"))
                        for match in TEMPLATE_MESSAGE.finditer(template_source)
                    ]
                    self.assertTrue(extracted, f"{template_rel} holds no translated text")
                    self.assertIn((place["source"], place.get("context")), extracted)
                    required_texts = extracted
                for language in translated_languages():
                    with self.subTest(key=message["key"], language=language):
                        if language == "en":
                            # English is the Frappe source text. It must be in the template or app code.
                            if template_rel:
                                self.assertTrue((app_dir / template_rel).is_file())
                            else:
                                found = any(
                                    place["source"] in path.read_text(encoding="utf-8")
                                    for path in source_files(app_dir)
                                )
                                self.assertTrue(found, f"English source text is not in {place['app']}")
                            continue
                        path = translation_catalog.catalog_path(app_dir, language)
                        self.assertTrue(path.is_file(), f"{path} is missing")
                        catalog_rows = read_frappe_catalog(path)
                        for source, context in required_texts:
                            rows = [row for row in catalog_rows if row[0] == source]
                            if context:
                                rows = [row for row in rows if len(row) > 2 and row[2] == context]
                            self.assertTrue(
                                rows and rows[0][1].strip(),
                                f"no {language} text for {message['key']}: {source}",
                            )
                            self.assertEqual(
                                NAMED_PLACEHOLDER.findall(source),
                                NAMED_PLACEHOLDER.findall(rows[0][1]),
                                f"placeholder mismatch in {language} for {message['key']}",
                            )

    def test_press_status_announcement_locales_match_contract(self):
        locales = load(LOCALES)
        # Announcements are critical messages. They are sent only in translated languages (CC-P334).
        constants = {}
        for node in ast.parse(PRESS_STATUS_PAGES.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                try:
                    constants[node.targets[0].id] = ast.literal_eval(node.value)
                except ValueError:
                    continue
        self.assertEqual(list(constants["OPEN_LANGUAGES"]), locales["translated_languages"])
        self.assertEqual(constants["DEFAULT_LOCALE"], locales["default_locale"])
        self.assertEqual(list(constants["LOCALE_ORDER"]), locales["notification_locale_order"])
        months_table = constants["MONTHS"]
        for language in locales["translated_languages"]:
            with self.subTest(language=language):
                self.assertIn(language, months_table)
                self.assertEqual(len(months_table[language]), 12)
                self.assertTrue(all(isinstance(name, str) and name.strip() for name in months_table[language]))

    def test_file_does_not_hold_a_language_list(self):
        critical = load(CRITICAL)
        self.assertEqual(set(critical), {"$comment", "info", "paths", "messages"})


class NotificationLocaleTest(unittest.TestCase):
    def test_order(self):
        self.assertEqual(
            load(LOCALES)["notification_locale_order"], ["recipient", "department", "tenant", "system", "default"]
        )

    def test_recipient_language_wins(self):
        self.assertEqual(resolve_notification_locale("tr", "en-GB"), "tr")

    def test_empty_recipient_falls_back_to_tenant(self):
        self.assertEqual(resolve_notification_locale(None, "tr"), "tr")
        self.assertEqual(resolve_notification_locale("", "tr"), "tr")

    def test_both_empty_gives_en_gb(self):
        self.assertEqual(resolve_notification_locale(None, None), "en-GB")

    def test_closed_language_is_skipped(self):
        self.assertEqual(resolve_notification_locale("pl", "tr"), "tr")
        self.assertEqual(resolve_notification_locale("pl", "ja"), "en-GB")
        self.assertEqual(resolve_notification_locale("de-CH", "tr"), "tr")
        self.assertEqual(resolve_notification_locale("en-US", "tr"), "en-US")

    def test_department_comes_before_tenant_and_system_before_default(self):
        self.assertEqual(resolve_notification_locale(None, "en-GB", department="tr-TR"), "tr-TR")
        self.assertEqual(resolve_notification_locale(None, None, system="tr"), "tr")


class TermsAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.schema = load(TERMS)

    def test_required_fields(self):
        self.assertEqual(
            set(self.schema["required"]),
            {
                "acceptance_id",
                "terms_id",
                "terms_version",
                "jurisdiction",
                "shown_locale",
                "text_sha256",
                "user",
                "accepted_at",
            },
        )
        self.assertFalse(self.schema["additionalProperties"])

    def test_terms_version_carries_country_language_type_and_digest(self):
        version = self.schema["$defs"]["terms_version"]
        self.assertEqual(
            set(version["required"]),
            {"terms_id", "terms_version", "jurisdiction", "locale", "document_type", "text_sha256"},
        )
        self.assertEqual(
            set(version["properties"]["document_type"]["enum"]),
            {"terms_of_use", "data_processing_agreement", "imprint", "accessibility_statement"},
        )
        self.assertEqual(version["x-fallback-locale"], load(LOCALES)["default_locale"])
        self.assertTrue(version["x-immutable"])

    def test_every_field_has_a_description(self):
        groups = [self.schema["properties"], self.schema["$defs"]["terms_version"]["properties"]]
        for properties in groups:
            for name, field in properties.items():
                with self.subTest(name):
                    self.assertTrue(field.get("description"))

    def test_digest_shape(self):
        pattern = self.schema["$defs"]["text_sha256"]["pattern"]
        self.assertRegex("a" * 64, pattern)
        self.assertNotRegex("A" * 64, pattern)
        self.assertNotRegex("a" * 63, pattern)

    def test_shown_locale_shape(self):
        pattern = self.schema["properties"]["shown_locale"]["pattern"]
        self.assertEqual(pattern, LOCALE.pattern)
        self.assertRegex("tr", pattern)
        self.assertRegex("en-GB", pattern)
        self.assertNotRegex("tr_TR", pattern)

    def test_record_is_append_only(self):
        self.assertTrue(self.schema["x-append-only"])

    def test_examples_follow_the_schema(self):
        for example in self.schema["examples"]:
            with self.subTest(example["acceptance_id"]):
                self.assertEqual(set(example), set(self.schema["required"]))
                self.assertRegex(example["shown_locale"], LOCALE)
                self.assertIn(example["shown_locale"].split("-")[0], translated_languages())
                self.assertRegex(example["text_sha256"], self.schema["$defs"]["text_sha256"]["pattern"])
                self.assertRegex(example["jurisdiction"], self.schema["$defs"]["jurisdiction"]["pattern"])


class BillingIdentityTest(unittest.TestCase):
    def setUp(self):
        self.schema = load(BILLING)

    def test_tax_id_result_has_three_values(self):
        values = set(self.schema["$defs"]["tax_id_check"]["properties"]["result"]["enum"])
        self.assertEqual(values, TAX_ID_RESULTS)

    def test_address_comes_from_billing_country_not_language(self):
        formats = self.schema["x-address-formats"]
        self.assertIn("TR", formats)
        self.assertIn("default", formats)
        text = json.dumps(self.schema)
        self.assertNotIn("locale", text)
        self.assertNotIn('"language"', text)

    def test_turkey_requires_province(self):
        self.assertIn("province", self.schema["x-address-formats"]["TR"]["required"])
        self.assertNotIn("province", self.schema["x-address-formats"]["default"]["required"])

    def test_priority_markets_and_libaddressinput_source(self):
        source_meta = self.schema["x-address-formats-source"]
        self.assertEqual(source_meta["name"], "google/libaddressinput")
        self.assertEqual(source_meta["license"], "Apache-2.0")
        formats = self.schema["x-address-formats"]
        for market in ("TR", "DE", "GB", "US", "JP", "default"):
            with self.subTest(market=market):
                self.assertIn(market, formats)
                entry = formats[market]
                self.assertEqual(set(entry), {"fields", "required", "postal_code_pattern"})
                self.assertTrue(entry["fields"])
                self.assertTrue(set(entry["required"]).issubset(entry["fields"]))
                for field_name in entry["fields"]:
                    self.assertIn(field_name, self.schema["$defs"]["address"]["properties"])
        self.assertIsNone(formats["default"]["postal_code_pattern"])
        self.assertIsNone(re.fullmatch(formats["DE"]["postal_code_pattern"], "1011", re.ASCII))
        self.assertIsNotNone(re.fullmatch(formats["DE"]["postal_code_pattern"], "10115", re.ASCII))
        self.assertIsNotNone(re.fullmatch(formats["GB"]["postal_code_pattern"], "SW1A 1AA", re.ASCII))
        self.assertIsNotNone(re.fullmatch(formats["US"]["postal_code_pattern"], "94043-1351", re.ASCII))
        self.assertIsNotNone(re.fullmatch(formats["JP"]["postal_code_pattern"], "100-0001", re.ASCII))
        self.assertEqual(formats["JP"]["fields"], ["postal_code", "region", "line1", "line2"])

    def test_address_schema_enforces_country_required_fields(self):
        # A schema validator must enforce each listed country rule and fall back to default.
        formats = self.schema["x-address-formats"]
        countries = [code for code in formats if code != "default"]
        rules = self.schema["$defs"]["address"].get("allOf", [])
        self.assertEqual(len(rules), len(countries) + 1)
        by_country = {
            rule["if"]["properties"]["billing_country"]["const"]: rule
            for rule in rules
            if "const" in rule["if"]["properties"]["billing_country"]
        }
        self.assertEqual(set(by_country), set(countries))
        for code, rule in by_country.items():
            with self.subTest(country=code):
                self.assertIn("billing_country", rule["if"]["required"])
                self.assertEqual(set(rule["then"]["required"]), set(formats[code]["required"]))
                postal_prop = rule["then"]["properties"]["postal_code"]
                self.assertEqual(postal_prop["pattern"], formats[code]["postal_code_pattern"])
        fallback_rules = [
            rule for rule in rules if "not" in rule["if"]["properties"]["billing_country"]
        ]
        self.assertEqual(len(fallback_rules), 1)
        self.assertEqual(
            set(fallback_rules[0]["if"]["properties"]["billing_country"]["not"]["enum"]),
            set(countries),
        )
        self.assertEqual(set(fallback_rules[0]["then"]["required"]), set(formats["default"]["required"]))

    def test_app_copy_matches_the_billing_contract(self):
        self.assertEqual(load(BILLING_COPY), self.schema)

    def test_single_part_name_is_allowed(self):
        name = self.schema["$defs"]["party"]["properties"]["name"]
        self.assertEqual(name["minLength"], 1)
        self.assertNotIn("last_name", self.schema["$defs"]["party"]["properties"])


class DocumentTest(unittest.TestCase):
    def test_doc_states_the_rules(self):
        text = DOC.read_text(encoding="utf-8")
        for word in ("`recipient`", "`tenant`", "`en-GB`", "`terms_version`", "`shown_locale`"):
            self.assertIn(word, text)
        for tax_id_result in TAX_ID_RESULTS:
            self.assertIn(f"`{tax_id_result}`", text)

    def test_contracts_doc_links_the_contract(self):
        self.assertIn("contracts/locale-and-notifications.md", CONTRACTS_DOC.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
