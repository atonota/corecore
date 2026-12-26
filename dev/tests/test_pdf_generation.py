# SPDX-License-Identifier: MIT
"""G-51: PDF output uses the Chrome engine and never loads an outside address.

The expected values come from G-51 in the decision site (src/data/requirements.json):
- Print Settings.pdf_generator is "chrome". Print Formats keep their own engine.
- site_config.chromium_max_concurrent is 2. chromium_path is never written.
- The renderer follows G-146: no outside address, no local file.

The tests run without a site, a database or a browser. Frappe modules are stand-ins.
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
HOST = "https://tenant.example.test"
TURKISH = "Fatura ğüşıöç ĞÜŞİÖÇ"

# Each document asks the renderer to load an address that G-146 forbids.
REFUSED_DOCUMENTS = {
    "metadata image": '<img src="http://169.254.169.254/latest/meta-data/">',
    "metadata https": '<img src="https://169.254.169.254/">',
    "upper case scheme": '<img src="HTTP://169.254.169.254/">',
    "spaces before the address": '<img src="  http://169.254.169.254/">',
    "character reference": '<img src="&#104;ttp://169.254.169.254/">',
    "protocol relative": '<img src="//169.254.169.254/">',
    "backslashes": '<img src="\\\\169.254.169.254/">',
    "decimal address": '<img src="http://2852039166/">',
    "loopback ipv6": '<img src="http://[::1]:8000/">',
    "another site": '<img src="https://example.com/logo.png">',
    "look-alike host": '<img src="https://tenant.example.test.evil.example/logo.png">',
    "user part": '<img src="https://tenant.example.test@169.254.169.254/">',
    "srcset": '<img srcset="/files/a.png 1x, http://169.254.169.254/ 2x">',
    "style sheet": '<link rel="stylesheet" href="http://169.254.169.254/x.css">',
    "inline style": '<div style="background:url(http://169.254.169.254/)">x</div>',
    "css escape": '<div style="background:url(\'\\68 ttp://169.254.169.254/\')">x</div>',
    "style tag": "<style>body{background:url('http://169.254.169.254/')}</style>",
    "style import": '<style>@import "http://169.254.169.254/x.css";</style>',
    "frame": '<iframe src="http://169.254.169.254/"></iframe>',
    "frame source document": '<iframe srcdoc="&lt;img src=&quot;http://169.254.169.254/&quot;&gt;"></iframe>',
    "object": '<object data="http://169.254.169.254/"></object>',
    "embed": '<embed src="http://169.254.169.254/">',
    "video poster": '<video poster="http://169.254.169.254/"></video>',
    "table background": '<table background="http://169.254.169.254/"></table>',
    "svg image": '<svg><image xlink:href="http://169.254.169.254/"/></svg>',
    "svg image href": '<svg><image href="http://169.254.169.254/"/></svg>',
    "base address": '<base href="http://169.254.169.254/"><img src="logo.png">',
    "meta refresh": '<meta http-equiv="refresh" content="0;url=http://169.254.169.254/">',
    "other scheme": '<img src="gopher://169.254.169.254:70/">',
    "ftp": '<img src="ftp://169.254.169.254/x">',
    "local file": '<img src="file:///etc/passwd">',
    "local file upper case": '<iframe src="FILE:///etc/passwd"></iframe>',
    "local file short": '<link rel="stylesheet" href="file:/etc/passwd">',
    "local file in style": "<style>@import url(file:///etc/passwd);</style>",
    "local file in frame source": '<iframe srcdoc="&lt;img src=file:///etc/passwd&gt;"></iframe>',
}

ALLOWED_DOCUMENT = f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><title>{TURKISH}</title>
<link rel="stylesheet" href="/assets/frappe/css/print.css">
<style>@font-face {{font-family: Noto; src: url("/assets/fonts/noto.woff2")}}</style></head>
<body><h1>{TURKISH}</h1>
<p>Müşteri: Örnek Gıda Şirketi. Açıklama: çiçek, ışık, ölçü.</p>
<img src="/files/ürün-görseli.png" alt="Ürün">
<img src="{HOST}/files/logo.png" srcset="/files/logo.png 1x, {HOST}/files/logo-2x.png 2x">
<img src="data:image/png;base64,iVBORw0KGgo=">
<iframe src="about:blank"></iframe>
<a href="https://example.com/">Bağlantı yalnız yazıdır, işleyici bu adresi çekmez.</a>
<a href="tel:+900000000000">Telefon</a>
<div style="background: url('/files/arka-plan.png')">İçerik</div>
</body></html>"""


def frappe_stub(**extra):
    stub = SimpleNamespace(
        _=lambda text: text,
        throw=Mock(side_effect=PermissionError),
        PermissionError=PermissionError,
        **extra,
    )
    return stub


def load_guard():
    with patch.object(sys, "path", [str(APP), *sys.path]), patch.dict(sys.modules, {"frappe": frappe_stub()}):
        sys.modules.pop("platform_core.net.pdf_guard", None)
        return importlib.import_module("platform_core.net.pdf_guard")


class HookRegistrationTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(APP), *sys.path]):
            sys.modules.pop("platform_core.hooks", None)
            self.hooks = importlib.import_module("platform_core.hooks")

    def test_settings_run_after_every_migrate(self):
        self.assertIn("platform_core.config.pdf_settings.apply", self.hooks.after_migrate)

    def test_guard_is_installed_for_requests_and_jobs(self):
        # A print view and a download run in a request. Queued print jobs run in a worker.
        self.assertIn("platform_core.net.pdf_guard.install", self.hooks.before_request)
        self.assertIn("platform_core.net.pdf_guard.install", self.hooks.before_job)


class PdfSettingsTests(unittest.TestCase):
    def setUp(self):
        self.print_settings = {"pdf_generator": "wkhtmltopdf"}
        self.site_config = {}
        self.update_site_config = Mock(side_effect=lambda key, setting: self.site_config.update({key: setting}))
        self.frappe = SimpleNamespace(
            db=SimpleNamespace(
                get_single_value=Mock(side_effect=lambda doctype, field: self.print_settings.get(field)),
                set_single_value=Mock(side_effect=self.set_single_value),
                set_value=Mock(),
            ),
            get_site_config=Mock(side_effect=lambda: dict(self.site_config)),
        )

    def set_single_value(self, doctype, field, setting=None):
        self.assertEqual(doctype, "Print Settings")
        self.print_settings[field] = setting

    def run_apply(self):
        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(
                sys.modules,
                {
                    "frappe": self.frappe,
                    "frappe.installer": SimpleNamespace(update_site_config=self.update_site_config),
                },
            ),
        ):
            sys.modules.pop("platform_core.config.pdf_settings", None)
            importlib.import_module("platform_core.config.pdf_settings").apply()

    def test_print_settings_use_chrome(self):
        self.run_apply()
        self.assertEqual(self.print_settings["pdf_generator"], "chrome")

    def test_at_most_two_pdfs_render_at_once(self):
        self.run_apply()
        self.assertEqual(self.site_config, {"chromium_max_concurrent": 2})

    def test_chromium_path_is_never_written(self):
        # The image already holds headless_shell where Frappe looks for it.
        self.run_apply()
        self.assertNotIn("chromium_path", self.site_config)

    def test_print_formats_keep_their_own_engine(self):
        self.run_apply()
        self.frappe.db.set_value.assert_not_called()

    def test_second_run_writes_nothing(self):
        self.run_apply()
        self.frappe.db.set_single_value.reset_mock()
        self.update_site_config.reset_mock()
        self.run_apply()
        self.frappe.db.set_single_value.assert_not_called()
        self.update_site_config.assert_not_called()


class SourceCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guard = load_guard()

    def test_outside_addresses_and_local_files_are_refused(self):
        for name, body in REFUSED_DOCUMENTS.items():
            with self.subTest(name), self.assertRaises(self.guard.PdfSourceError):
                self.guard.check_html(f"<html><body><p>{TURKISH}</p>{body}</body></html>", HOST)

    def test_turkish_document_with_site_files_passes(self):
        self.guard.check_html(ALLOWED_DOCUMENT, HOST)
        self.guard.check_html(ALLOWED_DOCUMENT, HOST + "/")

    def test_refusal_names_no_address(self):
        # The message reaches the user. It must not echo the internal address back.
        with self.assertRaises(self.guard.PdfSourceError) as caught:
            self.guard.check_html(REFUSED_DOCUMENTS["metadata image"], HOST)
        self.assertNotIn("169.254", str(caught.exception))


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.chrome = Mock(name="get_chrome_pdf", return_value=b"%PDF-chrome")
        self.wkhtmltopdf = Mock(name="get_pdf", return_value=b"%PDF-wk")
        self.network = Mock(name="read_external_resource", return_value=(b"secret", {}, 200))
        self.pdf = ModuleType("frappe.utils.pdf")
        self.pdf.get_chrome_pdf = self.chrome
        self.pdf.get_pdf = self.wkhtmltopdf
        self.pdf.get_host_url = Mock(return_value=HOST)
        self.page = ModuleType("frappe.utils.pdf_generator.page")
        self.page.read_external_resource = self.network
        self.frappe = frappe_stub(utils=SimpleNamespace(pdf=self.pdf))
        self.modules = {
            "frappe": self.frappe,
            "frappe.utils": self.frappe.utils,
            "frappe.utils.pdf": self.pdf,
            "frappe.utils.pdf_generator": SimpleNamespace(page=self.page),
            "frappe.utils.pdf_generator.page": self.page,
        }
        self.context = patch.dict(sys.modules, self.modules)
        self.context.start()
        self.addCleanup(self.context.stop)
        with patch.object(sys, "path", [str(APP), *sys.path]):
            sys.modules.pop("platform_core.net.pdf_guard", None)
            self.guard = importlib.import_module("platform_core.net.pdf_guard")
        self.guard.install()

    def test_renderer_never_reads_an_outside_address(self):
        # Frappe's Chrome page hands every outside request to read_external_resource.
        # None makes Frappe fail the request with AccessDenied.
        fetched = self.page.read_external_resource("http://169.254.169.254/latest/meta-data/", 1024)
        self.assertIsNone(fetched)
        self.network.assert_not_called()

    def test_chrome_refuses_a_document_with_an_outside_address(self):
        with self.assertRaises(PermissionError):
            self.pdf.get_chrome_pdf("Standard", REFUSED_DOCUMENTS["metadata image"], {}, None, "chrome")
        self.chrome.assert_not_called()

    def test_chrome_refuses_a_local_file(self):
        with self.assertRaises(PermissionError):
            self.pdf.get_chrome_pdf("Standard", REFUSED_DOCUMENTS["local file"], {}, None, "chrome")
        self.chrome.assert_not_called()

    def test_print_format_engine_is_guarded_too(self):
        # Print Formats may keep wkhtmltopdf until the ERPNext formats pass (G-51).
        with self.assertRaises(PermissionError):
            self.pdf.get_pdf(REFUSED_DOCUMENTS["metadata image"])
        self.wkhtmltopdf.assert_not_called()

    def test_turkish_document_reaches_chrome_unchanged(self):
        # Only the root gains the direction of the print language (CC-P275). The text stays whole.
        rendered = ALLOWED_DOCUMENT.replace('<html lang="tr">', '<html dir="ltr" lang="tr">', 1)
        pdf_bytes = self.pdf.get_chrome_pdf("Standard", ALLOWED_DOCUMENT, {}, None, "chrome")
        self.assertEqual(pdf_bytes, b"%PDF-chrome")
        self.chrome.assert_called_once_with("Standard", rendered, {}, None, "chrome")
        self.assertEqual(self.pdf.get_pdf(ALLOWED_DOCUMENT, {"page-size": "A4"}), b"%PDF-wk")
        self.wkhtmltopdf.assert_called_once_with(rendered, {"page-size": "A4"})

    def test_install_is_idempotent(self):
        chrome, pdf, reader = self.pdf.get_chrome_pdf, self.pdf.get_pdf, self.page.read_external_resource
        self.guard.install()
        self.assertIs(self.pdf.get_chrome_pdf, chrome)
        self.assertIs(self.pdf.get_pdf, pdf)
        self.assertIs(self.page.read_external_resource, reader)
        self.pdf.get_chrome_pdf("Standard", ALLOWED_DOCUMENT, {}, None, "chrome")
        self.chrome.assert_called_once()

    def test_page_without_external_reader_denies_network_fallback(self):
        del self.page.read_external_resource
        send = Mock()
        self.page.Page = type("Page", (), {"send": send, "intercept_request_for_local_resources": Mock()})
        self.page.read_local_resource = Mock()
        self.guard.install()
        self.guard.install()
        page = self.page.Page()
        page.send("Fetch.continueRequest", {"requestId": "one"}, return_future=True)
        send.assert_called_once_with(
            page, "Fetch.failRequest", {"requestId": "one", "errorReason": "AccessDenied"}, True
        )
        page.send("Fetch.fulfillRequest", {"requestId": "two"})
        send.assert_called_with(page, "Fetch.fulfillRequest", {"requestId": "two"}, False)

    def test_missing_entry_point_stops_install(self):
        # A Frappe upgrade may rename an entry point. Then the path would stay open.
        del self.page.read_external_resource
        with self.assertRaises(RuntimeError):
            self.guard.install()


if __name__ == "__main__":
    unittest.main()
