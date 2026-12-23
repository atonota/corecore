# SPDX-License-Identifier: MIT
"""G-53: test the Desk redirect rule without a Frappe site.

The site-backed test suite lives in `apps/platform_core/platform_core/tests/test_desk_policy.py`.
This test loads `platform_core.config.desk_policy` with stand-in modules so CI runs it without a site.
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2] / "apps" / "platform_core"
MEMBER = "member@example.test"
OPERATOR = "operator@example.test"
ROLES = ("Employee",)


class RedirectError(Exception):
    def __init__(self, response=None):
        super().__init__(response)
        self.response = response


def _module(name, is_package=False, **attrs):
    module = ModuleType(name)
    if is_package:
        module.__path__ = []
    module.__dict__.update(attrs)
    return module


class DeskPolicyGuardTests(unittest.TestCase):
    def setUp(self):
        self.singles = {}
        self.writes = []
        self.backup_steps = 0

    def backup_step(self):
        self.backup_steps += 1

    def get_single(self, doctype, field):
        return self.singles.get((doctype, field))

    def set_single(self, doctype, values):
        self.writes.append((doctype, dict(values)))
        for field, setting_value in values.items():
            self.singles[(doctype, field)] = setting_value

    def load_policy(self, *, user="Guest", roles=(), path="/", method="GET"):
        sys_settings = "frappe.core.doctype.system_settings.system_settings"
        resolver = "frappe.website.path_resolver"
        routing = "werkzeug.routing.exceptions"
        stand_ins = {
            "frappe": _module(
                "frappe",
                is_package=True,
                _=lambda text, *_args, **_kwargs: text,
                local=SimpleNamespace(request=SimpleNamespace(path=path, method=method)),
                session=SimpleNamespace(user=user),
                get_roles=lambda _user=None: list(roles),
                cache=SimpleNamespace(delete_value=lambda _key: None),
                db=SimpleNamespace(get_single_value=self.get_single, set_single_value=self.set_single),
            ),
            sys_settings: _module(sys_settings, clear_system_settings_cache=lambda: None),
            resolver: _module(resolver, resolve_path=lambda route: route),
            "werkzeug.exceptions": _module("werkzeug.exceptions", HTTPException=RedirectError),
            routing: _module(routing, RequestRedirect=RedirectError),
            "werkzeug.utils": _module("werkzeug.utils", redirect=lambda url, code=302: (url, code)),
        }
        # `desk_policy` imports the G-49 step, and that step imports this module.
        stand_ins["frappe.installer"] = _module("frappe.installer", update_site_config=None)
        for name in list(stand_ins):
            while "." in name:
                name, _ = name.rsplit(".", 1)
                stand_ins.setdefault(name, _module(name, is_package=True))
        for name, module in stand_ins.items():
            if "." in name:
                parent, child = name.rsplit(".", 1)
                setattr(stand_ins[parent], child, module)
        for cm in (patch.dict(sys.modules, stand_ins), patch.object(sys, "path", [str(APP), *sys.path])):
            cm.start()
            self.addCleanup(cm.stop)
        for name in list(sys.modules):
            if name == "platform_core" or name.startswith("platform_core."):
                sys.modules.pop(name, None)
        policy = importlib.import_module("platform_core.config.desk_policy")
        # G-49 runs inside `apply`. Its own test without a site is test_backup_encryption_step.py.
        policy.backup_encryption.apply = self.backup_step
        return policy

    def test_is_desk_path_returns_true_for_desk_paths(self):
        policy = self.load_policy()
        for path in ("/app", "/app/user", "/desk", "/desk.html", "/desk/..", "/./desk"):
            with self.subTest(path=path):
                self.assertTrue(policy.is_desk_path(path))

    def test_is_desk_path_returns_false_for_non_desk_paths(self):
        policy = self.load_policy()
        for path in ("/apple", "/panel", "/api/method/x", ""):
            with self.subTest(path=path):
                self.assertFalse(policy.is_desk_path(path))

    def test_before_request_redirects_non_operator_to_panel(self):
        policy = self.load_policy(user=MEMBER, roles=ROLES, path="/app/user")
        with self.assertRaises(RedirectError) as caught:
            policy.before_request()
        self.assertEqual(caught.exception.response, ("/panel", 302))

    def test_after_auth_redirects_non_operator_to_panel(self):
        policy = self.load_policy(user=MEMBER, roles=ROLES, path="/app/user")
        with self.assertRaises(RedirectError) as caught:
            policy.after_auth()
        self.assertEqual(caught.exception.response, ("/panel", 302))

    def test_platform_operator_is_not_redirected(self):
        policy = self.load_policy(user=OPERATOR, roles=("Platform Operator",), path="/app/user")
        policy.before_request()
        policy.after_auth()

    def test_guest_is_not_redirected(self):
        policy = self.load_policy(user="Guest", path="/app")
        policy.before_request()
        policy.after_auth()

    def test_options_request_is_not_redirected(self):
        policy = self.load_policy(user=MEMBER, roles=ROLES, path="/app/user", method="OPTIONS")
        policy.before_request()
        policy.after_auth()

    def test_non_operator_request_to_panel_is_not_redirected(self):
        policy = self.load_policy(user=MEMBER, roles=ROLES, path="/panel")
        policy.before_request()
        policy.after_auth()

    def test_apply_writes_four_settings_only_on_first_call(self):
        policy = self.load_policy()
        policy.apply()
        self.assertEqual(self.backup_steps, 1)
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(sum(len(values) for _, values in self.writes), 4)
        get_val = policy.frappe.db.get_single_value
        self.assertEqual(get_val("System Settings", "enable_onboarding"), 0)
        self.assertEqual(get_val("System Settings", "disable_system_update_notification"), 1)
        self.assertEqual(get_val("System Settings", "disable_change_log_notification"), 1)
        self.assertEqual(get_val("Website Settings", "home_page"), "panel")
        policy.apply()
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.backup_steps, 2)


if __name__ == "__main__":
    unittest.main()
