"""Exercise the registered G-41 hooks without a site or a database."""

import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
SYSTEM_SETTINGS = {
    "country": "Türkiye",
    "time_zone": "Europe/Istanbul",
    "currency": "TRY",
    "number_format": "#.###,##",
    "date_format": "dd.mm.yyyy",
    "time_format": "HH:mm",
    "first_day_of_the_week": "Monday",
    "float_precision": "2",
    "currency_precision": "2",
    "rounding_method": "Commercial Rounding",
}
# G-48: upload security values from src/data/requirements.json.
UPLOAD_SECURITY = {
    "max_file_size": 25,
    "strip_exif_metadata_from_uploaded_images": 1,
    "allow_guests_to_upload_files": 0,
    "only_allow_system_managers_to_upload_public_files": 1,
}
ALLOWED_EXTENSIONS = (
    "pdf", "jpg", "jpeg", "png", "webp", "gif", "heic", "csv", "txt",
    "xlsx", "xls", "ods", "docx", "doc", "odt", "pptx", "xml", "zip",
)  # fmt: skip
WHITELIST = {"allowed_file_extensions": "\n".join(ext.upper() for ext in ALLOWED_EXTENSIONS)}
BRAND = "Atonota"
# Decision 44 (AJA-3656): the site language stays as the site was created; the hook never writes it.
SITE_LANGUAGE = "en-GB"
TENANT_SETTINGS = "PLT Tenant Settings"
UNTOUCHED = ("Accounts Settings", "Selling Settings", "Buying Settings")


class TurkeySetupDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.system = {
            "float_precision": "3",
            "rounding_method": "Banker's Rounding",
            "language": SITE_LANGUAGE,
        }
        self.global_defaults = {"default_currency": "USD", "default_company": "Example"}
        self.print_settings = {"pdf_generator": "chrome", "pdf_page_size": "A4"}
        self.defaults = {"currency": "USD", "lang": SITE_LANGUAGE}
        self.users = {"ayse@example.com": {"language": "tr"}}
        self.currency = {"enabled": 0}
        # G-97: None means the PLT Tenant Settings DocType is not installed yet.
        self.tenant_settings = None
        self.documents = {
            name: Mock(get=values.get, update=values.update)
            for name, values in (
                ("System Settings", self.system),
                ("Global Defaults", self.global_defaults),
                ("Print Settings", self.print_settings),
            )
        }
        self.clear_settings_cache = Mock()
        self.set_language = Mock(side_effect=lambda lang: self.defaults.update(lang=lang))
        self.frappe = SimpleNamespace(
            db=SimpleNamespace(
                exists=Mock(side_effect=self.doctype_exists),
                get_singles_dict=Mock(side_effect=lambda doctype: dict(self.tenant_settings or {})),
                get_default=self.defaults.get,
                set_default=Mock(side_effect=lambda key, value: self.defaults.update({key: value})),
                set_single_value=Mock(side_effect=self.set_single_value),
                get_value=Mock(side_effect=lambda doctype, name, field: self.currency.get(field)),
                set_value=Mock(
                    side_effect=lambda doctype, name, field, value: self.currency.update({field: value})
                ),
            ),
            get_single=self.documents.__getitem__,
            get_installed_apps=Mock(return_value=["frappe", "erpnext", "platform_core"]),
            conf={"identity_brand_name": BRAND},
        )

    def doctype_exists(self, doctype, name):
        return doctype == "DocType" and name == TENANT_SETTINGS and self.tenant_settings is not None

    def set_single_value(self, doctype, values):
        self.documents[doctype].update(values)

    def run_hook(self, event, *args, extensions=None):
        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(
                sys.modules,
                {
                    "frappe": self.frappe,
                    "frappe.core.doctype.system_settings.system_settings": SimpleNamespace(
                        clear_system_settings_cache=self.clear_settings_cache,
                    ),
                    "frappe.translate": SimpleNamespace(set_default_language=self.set_language),
                },
            ),
        ):
            hooks = importlib.import_module("platform_core.hooks")
            methods = [
                method
                for method in getattr(hooks, event, [])
                if method.startswith("platform_core.config.turkey_setup.")
            ]
            self.assertEqual(len(methods), 1, event)
            module, name = methods[0].rsplit(".", 1)
            loaded = importlib.import_module(module)
            if extensions is not None:
                # Some tests replace the decided list (G-48, AJA-701) with their own.
                loaded.ALLOWED_FILE_EXTENSIONS = extensions
            getattr(loaded, name)(*args)

    def assert_defaults(self):
        self.assertEqual(self.system, self.expected_system())
        self.assertEqual(
            self.global_defaults,
            {"country": "Türkiye", "default_currency": "TRY", "default_company": "Example"},
        )
        self.assertEqual(self.defaults, SYSTEM_SETTINGS | {"lang": SITE_LANGUAGE})
        self.assert_erpnext_settings_untouched()
        self.assertEqual(self.currency, {"enabled": 1})
        for doc in self.documents.values():
            doc.save.assert_not_called()

    def expected_system(self):
        return SYSTEM_SETTINGS | UPLOAD_SECURITY | WHITELIST | {"app_name": BRAND, "language": SITE_LANGUAGE}

    def assert_erpnext_settings_untouched(self):
        # Accounts, Selling and Buying keep the ERPNext defaults.
        written = {call.args[0] for call in self.frappe.db.set_single_value.call_args_list}
        self.assertFalse(written & set(UNTOUCHED), written)

    def test_wizard_completion_restores_all_defaults(self):
        self.run_hook("setup_wizard_complete", {"country": "Türkiye"})
        self.assert_defaults()
        self.clear_settings_cache.assert_called_once_with()

    def test_migrate_repairs_settings_once(self):
        self.run_hook("after_migrate")
        self.assert_defaults()
        writes = (
            self.frappe.db.set_single_value,
            self.frappe.db.set_default,
            self.set_language,
            self.frappe.db.set_value,
            self.clear_settings_cache,
        )
        for write in writes:
            write.reset_mock()
        self.run_hook("after_migrate")
        for write in writes:
            write.assert_not_called()

    def test_migrate_repairs_stale_global_currency(self):
        self.system.update(SYSTEM_SETTINGS | UPLOAD_SECURITY | WHITELIST | {"app_name": BRAND})
        self.global_defaults.update(country="Türkiye", default_currency="TRY")
        self.currency["enabled"] = 1
        self.defaults.update(SYSTEM_SETTINGS | {"currency": "USD"})
        self.run_hook("after_migrate")
        self.assert_defaults()
        self.frappe.db.set_default.assert_called_once_with("currency", "TRY")
        self.frappe.db.set_single_value.assert_not_called()
        self.clear_settings_cache.assert_not_called()

    def test_migrate_on_frappe_without_erpnext(self):
        self.frappe.get_installed_apps.return_value = ["frappe", "platform_core"]
        self.run_hook("after_migrate")
        self.assertEqual(self.system, self.expected_system())
        self.frappe.db.set_single_value.assert_called_once_with(
            "System Settings", SYSTEM_SETTINGS | UPLOAD_SECURITY | WHITELIST | {"app_name": BRAND}
        )
        self.frappe.db.get_value.assert_not_called()

    def test_rounding_method_is_commercial(self):
        self.run_hook("after_migrate")
        self.assertEqual(self.system["rounding_method"], "Commercial Rounding")

    def test_app_name_comes_from_identity_brand_name(self):
        self.frappe.conf = {"identity_brand_name": "  Deneme Marka  "}
        self.run_hook("after_migrate")
        self.assertEqual(self.system["app_name"], "Deneme Marka")

    def test_missing_brand_name_leaves_app_name_alone(self):
        for conf in ({}, {"identity_brand_name": ""}, {"identity_brand_name": "   "}):
            with self.subTest(conf=conf):
                self.system.pop("app_name", None)
                self.frappe.conf = conf
                self.run_hook("after_migrate")
                self.assertNotIn("app_name", self.system)

    # G-48: upload security settings. One test per setting.

    def test_max_file_size_is_25_mb(self):
        self.system["max_file_size"] = 100
        self.run_hook("after_migrate")
        self.assertEqual(self.system["max_file_size"], 25)

    def test_exif_metadata_is_stripped(self):
        self.system["strip_exif_metadata_from_uploaded_images"] = 0
        self.run_hook("after_migrate")
        self.assertEqual(self.system["strip_exif_metadata_from_uploaded_images"], 1)

    def test_guests_cannot_upload(self):
        self.system["allow_guests_to_upload_files"] = 1
        self.run_hook("setup_wizard_complete", {"country": "Türkiye"})
        self.assertEqual(self.system["allow_guests_to_upload_files"], 0)

    def test_only_system_managers_upload_public_files(self):
        self.system["only_allow_system_managers_to_upload_public_files"] = 0
        self.run_hook("after_migrate")
        self.assertEqual(self.system["only_allow_system_managers_to_upload_public_files"], 1)

    def test_allowed_extensions_are_written_as_upper_case_lines(self):
        self.system["allowed_file_extensions"] = ""
        self.run_hook("after_migrate", extensions=(" pdf", "Jpg ", "png"))
        # Frappe compares the upper-case extension with each line of this field.
        self.assertEqual(self.system["allowed_file_extensions"], "PDF\nJPG\nPNG")

    def test_allowed_extensions_second_run_is_a_no_op(self):
        self.run_hook("after_migrate", extensions=("pdf",))
        self.frappe.db.set_single_value.reset_mock()
        self.run_hook("after_migrate", extensions=("pdf",))
        self.frappe.db.set_single_value.assert_not_called()

    def test_empty_whitelist_leaves_field_alone(self):
        # An empty list never clears a site value.
        self.system["allowed_file_extensions"] = "CSV"
        self.run_hook("after_migrate", extensions=())
        self.assertEqual(self.system["allowed_file_extensions"], "CSV")

    def test_shipped_whitelist_matches_the_decision(self):
        # Orchestrator decision on 25 November 2026 (AJA-701). The decision may change later.
        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(
                sys.modules,
                {
                    "frappe": self.frappe,
                    "frappe.core.doctype.system_settings.system_settings": SimpleNamespace(
                        clear_system_settings_cache=self.clear_settings_cache,
                    ),
                    "frappe.translate": SimpleNamespace(set_default_language=self.set_language),
                },
            ),
        ):
            module = importlib.import_module("platform_core.config.turkey_setup")
            self.assertEqual(module.ALLOWED_FILE_EXTENSIONS, ALLOWED_EXTENSIONS)

    def test_migrate_writes_the_decided_whitelist(self):
        self.run_hook("after_migrate")
        lines = self.system["allowed_file_extensions"].splitlines()
        self.assertEqual(lines, [ext.upper() for ext in ALLOWED_EXTENSIONS])
        self.assertIn("XML", lines)  # e-invoice and e-archive files

    def test_script_capable_extensions_are_not_allowed(self):
        self.run_hook("after_migrate")
        lines = self.system["allowed_file_extensions"].splitlines()
        for ext in ("SVG", "HTML", "HTM", "JS", "EXE", "SH", "BAT", "PHP"):
            with self.subTest(ext=ext):
                self.assertNotIn(ext, lines)

    def test_new_site_keeps_en_gb_after_the_wizard(self):
        self.run_hook("setup_wizard_complete", {"country": "Türkiye", "language": "English (United Kingdom)"})
        self.assertEqual(self.system["language"], SITE_LANGUAGE)
        self.assertEqual(self.defaults["lang"], SITE_LANGUAGE)
        self.set_language.assert_not_called()

    def test_migrate_keeps_site_language_and_sets_turkish_locale(self):
        for _ in range(2):
            self.run_hook("after_migrate")
            self.assertEqual(self.system["language"], SITE_LANGUAGE)
            self.assertEqual(self.defaults["lang"], SITE_LANGUAGE)
            self.assertEqual(self.system["currency"], "TRY")
            self.assertEqual(self.system["time_zone"], "Europe/Istanbul")
            self.assertEqual(self.defaults["currency"], "TRY")
            self.assertEqual(self.defaults["time_zone"], "Europe/Istanbul")
        self.set_language.assert_not_called()

    def test_hook_never_writes_a_language_field(self):
        self.run_hook("after_migrate")
        for call in self.frappe.db.set_single_value.call_args_list:
            self.assertNotIn("language", call.args[1])
        for call in self.frappe.db.set_default.call_args_list:
            self.assertNotIn(call.args[0], {"language", "lang"})

    def test_user_profile_language_is_untouched(self):
        self.run_hook("after_migrate")
        self.assertEqual(self.users, {"ayse@example.com": {"language": "tr"}})
        doctypes = {call.args[0] for call in self.frappe.db.set_value.call_args_list}
        self.assertNotIn("User", doctypes)

    # G-51: the PDF generator is a Print Settings field.

    def test_migrate_switches_the_site_to_the_headless_browser(self):
        self.print_settings["pdf_generator"] = "wkhtmltopdf"
        self.run_hook("after_migrate")
        self.assertEqual(self.print_settings["pdf_generator"], "chrome")

    def test_wizard_completion_switches_the_site_to_the_headless_browser(self):
        self.print_settings["pdf_generator"] = "wkhtmltopdf"
        self.run_hook("setup_wizard_complete", {"country": "Türkiye"})
        self.assertEqual(self.print_settings["pdf_generator"], "chrome")

    def test_browser_path_and_other_print_settings_stay_untouched(self):
        self.print_settings["pdf_generator"] = "wkhtmltopdf"
        self.run_hook("after_migrate")
        self.frappe.db.set_single_value.assert_any_call("Print Settings", {"pdf_generator": "chrome"})
        self.assertEqual(self.print_settings, {"pdf_generator": "chrome", "pdf_page_size": "A4"})

    def test_migrate_keeps_time_zone_saved_in_tenant_settings(self):
        # G-97: a Tenant Admin choice survives migrate; unsaved fields still get the defaults.
        self.tenant_settings = {"time_zone": "Europe/Berlin", "date_format": ""}
        self.system["time_zone"] = "Europe/Berlin"
        self.defaults["time_zone"] = "Europe/Berlin"
        self.run_hook("after_migrate")
        self.assertEqual(self.system["time_zone"], "Europe/Berlin")
        self.assertEqual(self.defaults["time_zone"], "Europe/Berlin")
        self.assertEqual(self.system["date_format"], "dd.mm.yyyy")
        self.frappe.db.get_singles_dict.assert_called_once_with(TENANT_SETTINGS)

    def test_wizard_ignores_saved_tenant_settings(self):
        self.tenant_settings = {"time_zone": "Europe/Berlin"}
        self.run_hook("setup_wizard_complete", {"country": "Türkiye"})
        self.assertEqual(self.system["time_zone"], "Europe/Istanbul")
        self.frappe.db.get_singles_dict.assert_not_called()
