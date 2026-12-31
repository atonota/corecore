# SPDX-License-Identifier: MIT
"""CC-P309: an en-XA pseudo-locale catalog for server messages.

A: `Sign-in failed. {0}` keeps `{0}` and gets the start and end marks.
B: a trial site gets the catalog. Its error response shows a marked message.
   A message that skips the catalog is reported as an embedded text.
C: no product translation file holds an en-XA row.

These tests run without Frappe. A fake `frappe` module stands in for the trial
site and its Translation records. The real error response code runs.
"""

import contextlib
import importlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
SPEC = importlib.util.spec_from_file_location("pseudo_locale", ROOT / "dev" / "pseudo_locale.py")
pseudo_locale = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pseudo_locale
SPEC.loader.exec_module(pseudo_locale)

TRIAL_SITE = "cc-p309.localhost"


class FakeDoc:
    def __init__(self, site, values):
        self.site = site
        self.values = values

    def insert(self):
        self.site.records.setdefault(self.values["doctype"], []).append(dict(self.values))
        return self


class FakeDb:
    def __init__(self, site):
        self.site = site
        self.commits = 0

    def rows(self, doctype, filters):
        return [
            row
            for row in self.site.records.get(doctype, [])
            if all(row.get(key) == wanted for key, wanted in filters.items())
        ]

    def exists(self, doctype, name):
        return any(row.get("language_code") == name for row in self.site.records.get(doctype, []))

    def get_value(self, doctype, filters, field):
        rows = self.rows(doctype, filters)
        return rows[0].get(field, id(rows[0])) if rows else None

    def set_value(self, doctype, name, field, field_value):
        raise AssertionError("A fresh trial site has no row to update.")

    def commit(self):
        self.commits += 1


class FakeSite:
    """One trial site: its Translation records and its language setting."""

    def __init__(self):
        self.records = {}
        self.language = pseudo_locale.LANGUAGE

    def translate(self, message, context=None):
        for row in self.records.get("Translation", []):
            if (
                row["language"] == self.language
                and row["source_text"] == message
                and (row["context"] or None) == (context or None)
            ):
                return row["translated_text"]
        return message


def fake_frappe(site):
    module = types.ModuleType("frappe")
    module.site = None
    module.db = FakeDb(site)
    module.local = types.SimpleNamespace(response={})
    module.init = lambda site, sites_path: setattr(module, "site", site)
    module.connect = lambda: None
    module.set_user = lambda user: setattr(module, "session_user", user)
    module.destroy = lambda: None
    module.clear_cache = lambda: None
    module.clear_messages = lambda: None
    module.get_doc = lambda values: FakeDoc(site, values)
    module._ = lambda message, context=None: site.translate(message, context)
    module.ValidationError = type("ValidationError", (Exception,), {})
    module.PermissionError = type("PermissionError", (Exception,), {})
    module.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
    return module


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.mimetype = "application/json"
        self.is_streamed = False
        self.body_bytes = json.dumps(body).encode()

    def get_data(self):
        return self.body_bytes

    def set_data(self, body_text):
        self.body_bytes = body_text.encode() if isinstance(body_text, str) else body_text


class SignInMessageTests(unittest.TestCase):
    """CC-P309-A."""

    def test_placeholder_stays_and_marks_wrap_the_text(self):
        source = "Sign-in failed. {0}"
        pseudo = pseudo_locale.pseudo_text(source)
        self.assertTrue(pseudo.startswith(pseudo_locale.START_MARK))
        self.assertTrue(pseudo.endswith(pseudo_locale.END_MARK))
        self.assertIn("{0}", pseudo)
        self.assertEqual(pseudo_locale.protected_parts(pseudo), ["{0}"])
        body = pseudo[1:-1]
        self.assertNotIn("Sign", body)
        self.assertTrue(body.startswith("Šîĝñ-îñ ƒåîļéđ. {0}"))
        # The text grows by 40 percent: 19 characters get 8 more.
        self.assertGreaterEqual(len(body), len(source) * 1.4)

    def test_other_placeholders_tags_and_entities_stay(self):
        source = 'Hello %(name)s, <b class="x">%s</b> &amp; {count} <br/>'
        pseudo = pseudo_locale.pseudo_text(source)
        self.assertEqual(
            pseudo_locale.protected_parts(pseudo),
            ["%(name)s", '<b class="x">', "%s", "</b>", "&amp;", "{count}", "<br/>"],
        )
        self.assertNotIn("Hello", pseudo)


class TrialSiteResponseTests(unittest.TestCase):
    """CC-P309-B."""

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.sites = self.workspace / "sites"
        for name, config in ((TRIAL_SITE, {"allow_tests": True}), ("live.localhost", {})):
            (self.sites / name).mkdir(parents=True)
            (self.sites / name / "site_config.json").write_text(json.dumps(config))
        self.site = FakeSite()
        self.frappe = fake_frappe(self.site)
        saved = sys.modules.get("frappe")
        sys.modules["frappe"] = self.frappe
        sys.path.insert(0, str(APP))
        self.addCleanup(self.restore, saved)
        self.drop_platform_core()
        self.module = importlib.import_module("platform_core.shell.error_response")

    def restore(self, saved):
        sys.path.remove(str(APP))
        if saved is None:
            sys.modules.pop("frappe", None)
        else:
            sys.modules["frappe"] = saved
        self.drop_platform_core()

    @staticmethod
    def drop_platform_core():
        for name in list(sys.modules):
            if name.startswith("platform_core"):
                del sys.modules[name]

    def load_catalog(self):
        rows = pseudo_locale.build_catalog(pseudo_locale.source_messages(pseudo_locale.source_catalogs()))
        output = self.workspace / "catalog" / "en-XA.csv"
        pseudo_locale.write_catalog(rows, output)
        loader = pseudo_locale.SiteCatalogLoader(self.frappe, self.sites)
        return loader.load(TRIAL_SITE, pseudo_locale.read_catalog(output))

    def failing_request(self, action):
        service = self.module.error_response_service()
        with self.assertRaises((self.module.FieldValidationError, self.module.InternalServerError)):
            service.run("demo.api.save", action)
        body = {"exc_type": "InternalServerError", "error": self.frappe.local.response["error"]}
        response = FakeResponse(500, body)
        service.sanitize_http_response(response, "user@example.test", "/api/method/demo.api.save")
        return json.loads(response.get_data())

    def test_error_response_shows_marked_message(self):
        self.assertGreater(self.load_catalog(), 0)
        self.assertEqual(self.frappe.site, TRIAL_SITE)
        self.assertEqual(self.frappe.session_user, "Administrator")
        self.assertTrue(any(r["language_code"] == "en-XA" for r in self.site.records["Language"]))

        def crash():
            raise RuntimeError("database down")

        body = self.failing_request(crash)
        message = body["error"]["message"]
        self.assertTrue(pseudo_locale.is_marked(message), message)
        self.assertEqual(pseudo_locale.embedded_messages(body), [])

    def test_unmarked_message_is_reported_as_embedded_text(self):
        self.load_catalog()
        issue = self.module.FieldIssue(field="email", code="invalid_email", message="Email is wrong.")

        def reject():
            self.module.error_response_service().raise_field_errors([issue])

        body = self.failing_request(reject)
        self.assertEqual(pseudo_locale.embedded_messages(body), ["Email is wrong.", "Email is wrong."])
        response_file = self.workspace / "response.json"
        response_file.write_text(json.dumps(body))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(pseudo_locale.main(["scan", str(response_file)]), 1)
        self.assertIn("embedded text, not from the catalog: Email is wrong.", output.getvalue())

    def test_catalog_goes_only_to_a_trial_site(self):
        loader = pseudo_locale.SiteCatalogLoader(self.frappe, self.sites)
        with self.assertRaises(pseudo_locale.SiteRefusedError):
            loader.load("live.localhost", [pseudo_locale.CatalogRow("Save", "⟦Šåṽé~~⟧")])
        self.assertEqual(self.site.records, {})


class ProductCatalogTests(unittest.TestCase):
    """CC-P309-C."""

    def test_product_translation_files_hold_no_en_xa_row(self):
        self.assertTrue(pseudo_locale.source_catalogs())
        self.assertEqual(pseudo_locale.product_pseudo_rows(), [])

    def test_build_refuses_a_product_path(self):
        target = pseudo_locale.APPS / "platform_core" / "platform_core" / "translations" / "en-XA.csv"
        with self.assertRaises(ValueError):
            pseudo_locale.write_catalog([pseudo_locale.CatalogRow("Save", "⟦Šåṽé~~⟧")], target)
        self.assertFalse(target.exists())

    def test_check_finds_a_pseudo_row(self):
        with tempfile.TemporaryDirectory() as folder:
            apps = Path(folder)
            catalog = apps / "demo" / "demo" / "locale" / "tr.po"
            catalog.parent.mkdir(parents=True)
            catalog.write_text('msgid "Save"\nmsgstr "Kaydet"\n\nmsgid "Save"\nmsgstr "⟦Šåṽé~~⟧"\n', encoding="utf-8")
            (catalog.parent / "en_XA.po").write_text('msgid "Save"\nmsgstr "⟦Šåṽé~~⟧"\n', encoding="utf-8")
            self.assertEqual(
                pseudo_locale.product_pseudo_rows(apps),
                [
                    "demo/demo/locale/en_XA.po: en-XA catalog file",
                    "demo/demo/locale/tr.po:5: en-XA row",
                ],
            )


if __name__ == "__main__":
    unittest.main()
