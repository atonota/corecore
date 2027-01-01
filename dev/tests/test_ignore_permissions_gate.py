"""Gate: every `ignore_permissions` bypass in app code complies with G-4.

Rule G-4 requires two safeguards for every production bypass under `apps/`
(excluding test files):

1. Every `ignore_permissions=True` call and every
   `*.flags.ignore_permissions = True` assignment must have a non-empty
   `# ignore-permissions: <reason>` comment on the same line or directly above
   the statement.
2. Every `*.flags.ignore_permissions = True` assignment must restore that flag
   in a `try ... finally` block so the flag cannot leak onto later operations.

The detector lives in `ignore_permissions_scanner.py`. Its cases live in
`ignore_permissions_restore_cases.py` and `ignore_permissions_scope_cases.py`.

Run without Frappe:

    python3.14 -B -m unittest dev/tests/test_ignore_permissions_gate.py
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ignore_permissions_restore_cases import RestoreCases  # noqa: E402
from ignore_permissions_scanner import (  # noqa: E402,F401
    APPS,
    MARKER,
    PRAGMA_RE,
    app_files,
    gate_problems,
    scan_source,
)
from ignore_permissions_scope_cases import ScopeCases  # noqa: E402


class IgnorePermissionsGateTest(unittest.TestCase):
    def test_app_code_complies_with_g4(self):
        self.maxDiff = None
        message = (
            "Every ignore_permissions=True call and *.flags.ignore_permissions = True "
            "assignment must have a '# ignore-permissions: <reason>' comment, and flag "
            "assignments must restore the previous value in a try/finally block (G-4)."
        )
        self.assertEqual(gate_problems(), [], message)

    def test_scan_finds_app_files(self):
        self.assertGreater(len(app_files()), 50)


class DetectorTest(RestoreCases, ScopeCases, unittest.TestCase):
    """Detector cases; the mixins hold them by responsibility."""


class _FakeFlags(dict):
    def __getattr__(self, name: str):
        return self.get(name)

    def __setattr__(self, name: str, flag_state) -> None:
        self[name] = flag_state


class _FakeExceptionDoc:
    def __init__(self, *, initial_ignore_permissions, fail_on_save: bool = False):
        self.name = "EIDP-0001"
        self.kind = "grant"
        self.provider_alias = "acme-entra"
        self.issuer = "https://login.microsoftonline.com/tenant/v2.0"
        self.organization = "acme"
        self.supersedes = None
        self.reason = "The provider omits email_verified."
        self.provider_document = "https://docs.example/provider"
        self.expires_on = None
        self.requested_by = "owner@example.test"
        self.approved_by = None
        self.approved_on = None
        self.approval_principal = None
        self.allowed_domains = []
        self.flags = _FakeFlags()
        if initial_ignore_permissions is not None:
            self.flags.ignore_permissions = initial_ignore_permissions
        self.save_calls: list[bool] = []
        self._fail_on_save = fail_on_save

    def get(self, field: str, default=None):
        return getattr(self, field, default)

    def save(self, *, ignore_permissions: bool = False):
        self.save_calls.append(ignore_permissions)
        if ignore_permissions:
            self.flags.ignore_permissions = True
        if self._fail_on_save:
            raise RuntimeError("save failed")
        return self


FORM_CODE = "session-form-code"


def _load_enterprise_membership(doc: _FakeExceptionDoc):
    frappe_mod = types.ModuleType("frappe")
    frappe_mod._ = lambda text, context=None: text
    frappe_mod.ValidationError = type("ValidationError", (Exception,), {})
    frappe_mod.PermissionError = type("PermissionError", (Exception,), {})
    # approve() takes the principal from the request: a cookie session with a checked CSRF token.
    frappe_mod.session = types.SimpleNamespace(user="security@example.test", data={"csrf_token": FORM_CODE})
    frappe_mod.local = types.SimpleNamespace(request=object())
    frappe_mod.get_request_header = {"X-Frappe-CSRF-Token": FORM_CODE}.get
    frappe_mod.only_for = lambda role: None
    frappe_mod.get_doc = lambda doctype, name: doc
    frappe_mod.get_all = lambda *args, **kwargs: []
    frappe_mod.whitelist = lambda *args, **kwargs: lambda fn: fn

    def _throw(message, exc=None):
        raise (exc or frappe_mod.ValidationError)(message)

    frappe_mod.throw = _throw

    utils_mod = types.ModuleType("frappe.utils")
    utils_mod.get_datetime = lambda moment: moment
    utils_mod.get_system_timezone = lambda: "UTC"
    utils_mod.now_datetime = lambda: None
    frappe_mod.utils = utils_mod

    # The membership module reads one role name from the sign-in package at import time.
    login_pkg = types.ModuleType("atonota_login")
    login_platforms = types.ModuleType("atonota_login.platforms")
    login_platforms.ENTERPRISE_SSO_ROLE = "enterprise-sso"
    login_pkg.platforms = login_platforms

    pkg_root = types.ModuleType("platform_core")
    pkg_identity = types.ModuleType("platform_core.identity")
    rules_mod = types.ModuleType("platform_core.identity.enterprise_rules")
    rules_mod.APPROVAL_PRINCIPAL = "human_session"
    rules_mod.EnterpriseRuleError = type("EnterpriseRuleError", (Exception,), {})
    rules_mod.check_record = lambda record: record
    pkg_identity.enterprise_rules = rules_mod
    pkg_root.identity = pkg_identity

    stubs = {
        "frappe": frappe_mod,
        "frappe.utils": utils_mod,
        "atonota_login": login_pkg,
        "atonota_login.platforms": login_platforms,
        "platform_core": pkg_root,
        "platform_core.identity": pkg_identity,
        "platform_core.identity.enterprise_rules": rules_mod,
    }
    module_path = APPS / "platform_core/platform_core/identity/enterprise_membership.py"
    spec = importlib.util.spec_from_file_location("_test_enterprise_membership", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load enterprise_membership module.")
    with mock.patch.dict(sys.modules, stubs):
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, stubs


class EnterpriseMembershipApproveFlagTest(unittest.TestCase):
    def test_approve_restores_ignore_permissions_on_returned_doc(self):
        for previous in (False, None):
            with self.subTest(previous=previous):
                doc = _FakeExceptionDoc(initial_ignore_permissions=previous)
                module, stubs = _load_enterprise_membership(doc)
                with mock.patch.dict(sys.modules, stubs):
                    returned = module.approve(doc.name)
                self.assertIs(returned, doc)
                self.assertEqual(doc.save_calls, [True])
                self.assertEqual(doc.approval_principal, "human_session")
                self.assertEqual(returned.flags.ignore_permissions, previous)

    def test_approve_restores_ignore_permissions_when_save_raises(self):
        doc = _FakeExceptionDoc(initial_ignore_permissions=False, fail_on_save=True)
        module, stubs = _load_enterprise_membership(doc)
        with mock.patch.dict(sys.modules, stubs):
            with self.assertRaisesRegex(RuntimeError, "save failed"):
                module.approve(doc.name)
        self.assertEqual(doc.save_calls, [True])
        self.assertFalse(doc.flags.ignore_permissions)


if __name__ == "__main__":
    unittest.main()
