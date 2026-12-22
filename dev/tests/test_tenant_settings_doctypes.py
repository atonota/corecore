# SPDX-License-Identifier: MIT
"""Bench-free unit and schema tests for G-97 part 1 (AJA-2536, AJA-2491).

Exercises PLT Tenant Settings, PLT Tenant Branding, tenant_settings_setup,
hooks registration and session_policy tenant timeout handling without a live site.
"""

from __future__ import annotations

import ast
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps" / "platform_core"
PACKAGE = APP / "platform_core"
HOOKS_PATH = PACKAGE / "hooks.py"
SETTINGS_JSON = PACKAGE / "shell" / "doctype" / "plt_tenant_settings" / "plt_tenant_settings.json"
BRANDING_JSON = PACKAGE / "shell" / "doctype" / "plt_tenant_branding" / "plt_tenant_branding.json"

LAYOUT_FIELDTYPES = frozenset({"Section Break", "Column Break", "Tab Break"})
WRITABLE_SETTINGS_FIELDS = frozenset(
    {
        "language",
        "time_zone",
        "date_format",
        "time_format",
        "number_format",
        "session_expiry",
    }
)
READ_ONLY_SETTINGS_FIELDS = frozenset({"email_domain", "email_account"})


class FakeValidationError(Exception):
    pass


class FakePermissionError(Exception):
    pass


class FakeDocument:
    def __init__(self, initial: dict | None = None):
        for key, field_val in (initial or {}).items():
            setattr(self, key, field_val)

    def load_from_db(self):
        return self

    def get(self, key: str, default=None):
        return getattr(self, key, default)

    def set(self, key: str, field_val):
        setattr(self, key, field_val)


def _throw(message: str, exc=FakeValidationError, **_kwargs):
    if isinstance(exc, type) and issubclass(exc, BaseException):
        raise exc(message)
    raise FakeValidationError(message)


def _translate(text: str, context: str | None = None) -> str:
    del context
    return text


def _read_hooks() -> dict[str, object]:
    parsed: dict[str, object] = {}
    tree = ast.parse(HOOKS_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    try:
                        parsed[target.id] = ast.literal_eval(node.value)
                    except ValueError:
                        continue
    return parsed


class TenantSettingsSchemaAndHooksTests(unittest.TestCase):
    def test_tenant_settings_doctype_json_is_single_with_exact_fields(self):
        self.assertTrue(SETTINGS_JSON.is_file(), "plt_tenant_settings.json must exist")
        schema = json.loads(SETTINGS_JSON.read_text(encoding="utf-8"))
        self.assertEqual(schema["name"], "PLT Tenant Settings")
        self.assertEqual(schema["module"], "Shell")
        self.assertEqual(schema["issingle"], 1)
        self.assertEqual(schema["permissions"], [])
        self.assertTrue(schema.get("description"))

        data_fields = [f for f in schema["fields"] if f["fieldtype"] not in LAYOUT_FIELDTYPES]
        writable = {f["fieldname"] for f in data_fields if not f.get("read_only")}
        read_only = {f["fieldname"] for f in data_fields if f.get("read_only") == 1}
        self.assertEqual(writable, WRITABLE_SETTINGS_FIELDS)
        self.assertEqual(read_only, READ_ONLY_SETTINGS_FIELDS)
        for field_def in data_fields:
            self.assertTrue(field_def.get("description"), field_def["fieldname"])

    def test_tenant_branding_doctype_json_is_single_with_logo_and_two_colors(self):
        self.assertTrue(BRANDING_JSON.is_file(), "plt_tenant_branding.json must exist")
        schema = json.loads(BRANDING_JSON.read_text(encoding="utf-8"))
        self.assertEqual(schema["name"], "PLT Tenant Branding")
        self.assertEqual(schema["module"], "Shell")
        self.assertEqual(schema["issingle"], 1)
        self.assertEqual(schema["permissions"], [])
        self.assertTrue(schema.get("description"))

        data_fields = {
            f["fieldname"]: f for f in schema["fields"] if f["fieldtype"] not in LAYOUT_FIELDTYPES
        }
        self.assertEqual(
            {name: f["fieldtype"] for name, f in data_fields.items()},
            {
                "logo": "Attach Image",
                "primary_color": "Color",
                "accent_color": "Color",
            },
        )
        for name, field_def in data_fields.items():
            self.assertTrue(field_def.get("description"), name)
            self.assertFalse(field_def.get("reqd"), name)

    def test_hooks_register_tenant_settings_setup_and_close_ai_writes(self):
        defined_hooks = _read_hooks()
        setup_hook = "platform_core.shell.tenant_settings_setup.ensure"
        self.assertIn(setup_hook, defined_hooks["after_install"])
        self.assertIn(setup_hook, defined_hooks["after_migrate"])
        self.assertIn("PLT Tenant Settings", defined_hooks["ai_write_closed_doctypes"])
        self.assertIn("PLT Tenant Branding", defined_hooks["ai_write_closed_doctypes"])


class TenantSettingsAndBrandingControllerTests(unittest.TestCase):
    def setUp(self):
        self.singles: dict[str, dict[str, object]] = {
            "System Settings": {
                "language": "tr",
                "time_zone": "Europe/Istanbul",
                "date_format": "dd.mm.yyyy",
                "time_format": "HH:mm",
                "number_format": "#.###,##",
                "session_expiry": "01:00",
                "enable_mcp": 0,
                "allow_error_traceback": 0,
            },
            "PLT Tenant Settings": {},
            "PLT Tenant Branding": {},
        }
        self.defaults: dict[str, object] = {}
        self.languages = {"tr", "en-GB", "en"}
        self.public_files = {"/files/tenant-logo.png"}
        self.private_files = {"/private/files/secret-logo.png"}
        self.email_accounts = [
            {
                "name": "B Secondary Outgoing",
                "email_id": "secondary@tenant.example.test",
                "domain": "tenant-domain",
                "enable_outgoing": 1,
                "default_outgoing": 1,
            },
            {
                "name": "A Primary Outgoing",
                "email_id": "noreply@tenant.example.test",
                "domain": "tenant-domain",
                "enable_outgoing": 1,
                "default_outgoing": 1,
            },
        ]
        self.email_domains = {"tenant-domain": "tenant.example.test"}
        self.custom_docperms: list[dict[str, object]] = []
        self.clear_settings_cache = Mock()
        self.set_default_language = Mock(side_effect=lambda lang: self.defaults.update(lang=lang))
        self.invalidate_permissions = Mock()
        self.validate_perms = Mock()
        self.update_custom_docperm = Mock()

        self.fake_frappe = SimpleNamespace(
            _=Mock(side_effect=_translate),
            ValidationError=FakeValidationError,
            PermissionError=FakePermissionError,
            throw=Mock(side_effect=_throw),
            clear_cache=Mock(),
            local=SimpleNamespace(system_settings={"cached": True}),
            db=SimpleNamespace(
                exists=Mock(side_effect=self._db_exists),
                get_value=Mock(side_effect=self._db_get_value),
                get_single_value=Mock(
                    side_effect=lambda dt, field: self.singles.get(dt, {}).get(field)
                ),
                get_singles_dict=Mock(side_effect=lambda dt: dict(self.singles.get(dt, {}))),
                set_single_value=Mock(side_effect=self._db_set_single_value),
                set_default=Mock(side_effect=lambda key, val: self.defaults.update({key: val})),
                get_default=Mock(side_effect=lambda key: self.defaults.get(key)),
            ),
            get_all=Mock(side_effect=self._get_all),
            get_doc=Mock(side_effect=self._get_doc),
            utils=SimpleNamespace(
                cint=lambda val: int(val or 0),
                cstr=lambda val: "" if val is None else str(val),
                now_datetime=Mock(),
                time_diff_in_seconds=Mock(return_value=0),
            ),
            cache=SimpleNamespace(
                set_value=Mock(),
                get_value=Mock(return_value=None),
                delete_value=Mock(),
            ),
        )

    def _db_exists(self, doctype: str, name_or_filters):
        if doctype == "Language":
            return name_or_filters in self.languages
        if doctype == "Role":
            return name_or_filters == "Tenant Admin"
        if doctype == "DocType":
            return name_or_filters in {"PLT Tenant Settings", "PLT Tenant Branding", "System Settings"}
        if doctype == "File" and isinstance(name_or_filters, dict):
            url = name_or_filters.get("file_url")
            is_private = name_or_filters.get("is_private")
            is_folder = name_or_filters.get("is_folder")
            if is_folder != 0:
                return False
            if is_private == 0:
                return url in self.public_files
            return url in self.private_files
        if doctype == "Custom DocPerm" and isinstance(name_or_filters, dict):
            return any(
                all(row.get(k) == v for k, v in name_or_filters.items())
                for row in self.custom_docperms
            )
        return False

    def _db_get_value(self, doctype: str, filters, fieldname=None):
        if doctype == "Email Domain":
            if fieldname == "domain_name" and isinstance(filters, str):
                return self.email_domains.get(filters)
        if doctype == "Custom DocPerm":
            if isinstance(filters, dict):
                for idx, row in enumerate(self.custom_docperms):
                    if all(row.get(k) == v for k, v in filters.items()):
                        return f"cdp-{idx}"
                return None
            if isinstance(filters, str) and filters.startswith("cdp-") and fieldname:
                idx = int(filters.split("-", 1)[1])
                return self.custom_docperms[idx].get(fieldname)
        return None

    def _db_set_single_value(self, doctype: str, field_or_dict, single_val=None):
        target = self.singles.setdefault(doctype, {})
        if isinstance(field_or_dict, dict):
            target.update(field_or_dict)
        else:
            target[field_or_dict] = single_val

    def _get_all(self, doctype: str, filters=None, fields=None, order_by=None, limit=None):
        del fields
        if doctype == "Email Account":
            rows = [
                row
                for row in self.email_accounts
                if all(row.get(k) == v for k, v in (filters or {}).items())
            ]
            if order_by == "name asc":
                rows.sort(key=lambda r: str(r["name"]))
            return rows[:limit] if limit else rows
        if doctype == "Email Domain":
            rows = [{"domain_name": dom} for dom in sorted(self.email_domains.values())]
            return rows[:limit] if limit else rows
        return []

    def _get_doc(self, payload):
        if isinstance(payload, dict) and payload.get("doctype") == "Custom DocPerm":
            record = dict(payload)

            def _insert():
                self.custom_docperms.append(record)
                return record

            return SimpleNamespace(insert=_insert)
        raise AssertionError(f"Unexpected get_doc payload: {payload!r}")

    def _load_modules(self):
        fake_modules = {
            "frappe": self.fake_frappe,
            "frappe.utils": self.fake_frappe.utils,
            "frappe.model": SimpleNamespace(),
            "frappe.model.document": SimpleNamespace(Document=FakeDocument),
            "frappe.translate": SimpleNamespace(set_default_language=self.set_default_language),
            "frappe.core": SimpleNamespace(),
            "frappe.core.doctype": SimpleNamespace(),
            "frappe.core.doctype.system_settings": SimpleNamespace(),
            "frappe.core.doctype.system_settings.system_settings": SimpleNamespace(
                clear_system_settings_cache=self.clear_settings_cache
            ),
            "frappe.core.doctype.custom_docperm": SimpleNamespace(),
            "frappe.core.doctype.custom_docperm.custom_docperm": SimpleNamespace(
                update_custom_docperm=self.update_custom_docperm
            ),
            "frappe.core.doctype.doctype": SimpleNamespace(),
            "frappe.core.doctype.doctype.doctype": SimpleNamespace(
                validate_permissions_for_doctype=self.validate_perms
            ),
            "platform_core.shell.cache": SimpleNamespace(
                invalidate_permissions=self.invalidate_permissions
            ),
            "platform_core.shell.api": SimpleNamespace(forget_user_bootstrap=Mock()),
        }
        for mod_name in (
            "platform_core.shell.branding",
            "platform_core.shell.doctype.plt_tenant_settings.plt_tenant_settings",
            "platform_core.shell.doctype.plt_tenant_branding.plt_tenant_branding",
            "platform_core.shell.tenant_settings_setup",
            "platform_core.identity.session_policy",
        ):
            sys.modules.pop(mod_name, None)

        with (
            patch.object(sys, "path", [str(APP), *sys.path]),
            patch.dict(sys.modules, fake_modules),
        ):
            branding_helper = importlib.import_module("platform_core.shell.branding")
            settings_mod = importlib.import_module(
                "platform_core.shell.doctype.plt_tenant_settings.plt_tenant_settings"
            )
            branding_mod = importlib.import_module(
                "platform_core.shell.doctype.plt_tenant_branding.plt_tenant_branding"
            )
            setup_mod = importlib.import_module("platform_core.shell.tenant_settings_setup")
            session_mod = importlib.import_module("platform_core.identity.session_policy")
            return branding_helper, settings_mod, branding_mod, setup_mod, session_mod

    def test_tenant_settings_loads_and_syncs_only_allowlisted_fields_to_system_settings(self):
        _bh, settings_mod, _bm, _sm, _sp = self._load_modules()
        with patch.dict(sys.modules, {"frappe": self.fake_frappe}):
            doc = settings_mod.PLTTenantSettings({})
            doc.load_from_db()
            self.assertEqual(doc.language, "tr")
            self.assertEqual(doc.time_zone, "Europe/Istanbul")
            self.assertEqual(doc.email_domain, "tenant.example.test")
            self.assertEqual(doc.email_account, "noreply@tenant.example.test")

            doc.language = "en-GB"
            doc.time_zone = "Europe/London"
            doc.date_format = "dd/mm/yyyy"
            doc.time_format = "HH:mm:ss"
            doc.number_format = "#,###.##"
            doc.session_expiry = "00:30"
            doc.enable_mcp = 1
            doc.allow_error_traceback = 1
            doc.validate()
            doc.on_update()

        self.assertEqual(self.singles["System Settings"]["language"], "en-GB")
        self.assertEqual(self.singles["System Settings"]["time_zone"], "Europe/London")
        self.assertEqual(self.singles["System Settings"]["date_format"], "dd/mm/yyyy")
        self.assertEqual(self.singles["System Settings"]["time_format"], "HH:mm:ss")
        self.assertEqual(self.singles["System Settings"]["number_format"], "#,###.##")
        self.assertEqual(self.singles["System Settings"]["session_expiry"], "00:30")
        self.assertEqual(self.singles["System Settings"]["enable_mcp"], 0)
        self.assertEqual(self.singles["System Settings"]["allow_error_traceback"], 0)
        self.assertEqual(self.defaults["lang"], "en-GB")
        self.assertEqual(self.defaults["session_expiry"], "00:30")
        self.clear_settings_cache.assert_called_once_with()
        self.invalidate_permissions.assert_called_once_with()

    def test_tenant_settings_rejects_email_modification_with_permission_error(self):
        _bh, settings_mod, _bm, _sm, _sp = self._load_modules()
        base = {
            "language": "tr",
            "time_zone": "Europe/Istanbul",
            "date_format": "dd.mm.yyyy",
            "time_format": "HH:mm",
            "number_format": "#.###,##",
            "session_expiry": "00:30",
            "email_domain": "tenant.example.test",
            "email_account": "noreply@tenant.example.test",
        }
        for tampered in (
            {"email_domain": "evil.example.test"},
            {"email_account": "attacker@evil.example.test"},
            {"email_domain": ""},
            {"email_domain": ["tenant.example.test"]},
        ):
            with self.subTest(tampered=tampered):
                doc = settings_mod.PLTTenantSettings({**base, **tampered})
                with self.assertRaises(FakePermissionError):
                    doc.validate()

    def test_tenant_settings_validates_o25_session_ceiling_ascii_digits_and_types(self):
        _bh, settings_mod, _bm, _sm, _sp = self._load_modules()
        valid_base = {
            "language": "tr",
            "time_zone": "Europe/Istanbul",
            "date_format": "dd.mm.yyyy",
            "time_format": "HH:mm",
            "number_format": "#.###,##",
            "session_expiry": "01:00",
            "email_domain": "tenant.example.test",
            "email_account": "noreply@tenant.example.test",
        }
        for bad_expiry in (
            "00:00",
            "01:01",
            "02:00",
            "170:00",
            "\u0660\u0660:\u0663\u0660",
            "00:60",
            "abc",
            ["00:30"],
        ):
            with self.subTest(session_expiry=bad_expiry):
                doc = settings_mod.PLTTenantSettings({**valid_base, "session_expiry": bad_expiry})
                with self.assertRaises(FakeValidationError):
                    doc.validate()

        for field_name, bad_input in (
            ("language", "fr"),
            ("language", ["tr"]),
            ("time_zone", "Mars/Olympus"),
            ("time_zone", "../etc/hosts"),
            ("date_format", "yyyy/dd/mm"),
            ("time_format", "hh:mm a"),
            ("number_format", "0,0"),
        ):
            with self.subTest(field=field_name, bad_input=bad_input):
                doc = settings_mod.PLTTenantSettings({**valid_base, field_name: bad_input})
                with self.assertRaises(FakeValidationError):
                    doc.validate()

    def test_tenant_branding_validates_colors_and_public_raster_logo(self):
        _bh, _sm, branding_mod, _setup, _sp = self._load_modules()
        valid_doc = branding_mod.PLTTenantBranding(
            {
                "logo": "/files/tenant-logo.png",
                "primary_color": "#12AB34",
                "accent_color": "#B35C1E",
            }
        )
        valid_doc.validate()
        self.assertEqual(valid_doc.primary_color, "#12ab34")
        self.assertEqual(valid_doc.accent_color, "#B35C1E")
        valid_doc.on_update()
        self.invalidate_permissions.assert_called_once_with()

        empty_doc = branding_mod.PLTTenantBranding(
            {"logo": "", "primary_color": "", "accent_color": ""}
        )
        empty_doc.validate()

        for bad_color in (
            "k\u0131rm\u0131z\u0131; x",
            "red",
            "rgb(18, 171, 52)",
            "#12ab34; background:url(javascript:alert(1))",
            "#123",
            "#1234567",
            "#gggggg",
            ["#12ab34"],
        ):
            for color_field in ("primary_color", "accent_color"):
                with self.subTest(field=color_field, color=bad_color):
                    doc = branding_mod.PLTTenantBranding(
                        {"logo": "", "primary_color": "", "accent_color": "", color_field: bad_color}
                    )
                    with self.assertRaises(FakeValidationError):
                        doc.validate()

        for bad_logo in (
            "javascript:alert(1)",
            "data:image/png;base64,AAAA",
            "https://evil.example/logo.png",
            "/private/files/secret-logo.png",
            "/files/vector.svg",
            "/files/../secret.png",
            "/files/%2e%2e/secret.png",
            "/files/missing.png",
        ):
            with self.subTest(logo=bad_logo):
                doc = branding_mod.PLTTenantBranding(
                    {"logo": bad_logo, "primary_color": "", "accent_color": ""}
                )
                with self.assertRaises(FakeValidationError):
                    doc.validate()

    def test_setup_grants_only_tenant_admin_seeds_empty_brand_and_clamps_expiry(self):
        _bh, _settings_mod, _branding_mod, setup_mod, session_mod = self._load_modules()
        setup_mod.ensure()

        granted = {(row["parent"], row["role"], row["read"], row["write"]) for row in self.custom_docperms}
        self.assertEqual(
            granted,
            {
                ("PLT Tenant Settings", "Tenant Admin", 1, 1),
                ("PLT Tenant Branding", "Tenant Admin", 1, 1),
            },
        )
        self.assertEqual(
            self.singles["PLT Tenant Branding"],
            {"logo": "", "primary_color": "", "accent_color": ""},
        )
        self.assertEqual(self.singles["PLT Tenant Settings"]["session_expiry"], "01:00")

        # Saved shorter tenant session expiry survives both setup.ensure() and session_policy.apply().
        self.singles["PLT Tenant Settings"]["session_expiry"] = "00:15"
        self.singles["PLT Tenant Settings"]["time_zone"] = "Europe/London"
        self.singles["System Settings"]["session_expiry"] = "00:15"
        setup_mod.ensure()
        session_mod.apply()
        self.assertEqual(self.singles["PLT Tenant Settings"]["session_expiry"], "00:15")
        self.assertEqual(self.singles["PLT Tenant Settings"]["time_zone"], "Europe/London")
        self.assertEqual(self.singles["System Settings"]["session_expiry"], "00:15")
        self.assertEqual(session_mod.effective_idle_seconds(), 900)
        self.assertEqual(session_mod.effective_idle_timeout(), "00:15:00")

        # Excessive session expiry above O-25 ceiling is clamped back to 01:00.
        self.singles["PLT Tenant Settings"]["session_expiry"] = "170:00"
        self.singles["System Settings"]["session_expiry"] = "170:00"
        setup_mod.ensure()
        session_mod.apply()
        self.assertEqual(self.singles["PLT Tenant Settings"]["session_expiry"], "01:00")
        self.assertEqual(self.singles["System Settings"]["session_expiry"], "01:00")


if __name__ == "__main__":
    unittest.main()
