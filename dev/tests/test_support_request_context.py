# SPDX-License-Identifier: MIT
"""Check the tenant auth hook before server code changes the user and queues work."""

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
TRIAL = ROOT / "apps/platform_core/platform_core/tests/test_cc_p231.py"


class TestSupportRequestContext(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("support_trial", TRIAL)
        trial = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(trial)
        fixture = trial.TestCCP231ConsentImpersonation()
        self.addCleanup(fixture.doCleanups)
        self.site, _, self.record, self.member_sid, self.support_sid = fixture._switched_tenant(
            "support-request.example.test"
        )

    def test_changed_user_keeps_support_only_on_the_support_request(self):
        def after_auth(frappe, _support, impersonation):
            from platform_core.identity import support_jobs

            # The trial site's set_user only sets the user. Frappe 16 also
            # replaces the session ID and clears the impersonator in data.
            frappe.set_user("Administrator")
            frappe.session.sid = frappe.session.user
            frappe.session.data = {}
            role = SimpleNamespace(doctype="Role")
            if is_support:
                self.assertEqual(getattr(frappe.local, "plt_support_sid", None), self.support_sid)
                self.assertEqual(support_jobs.job_marks(), {support_jobs.META_KEY: self.record})
                with self.assertRaisesRegex(PermissionError, "cannot be modified during impersonation"):
                    impersonation.guard_impersonated_write(role)
            else:
                self.assertFalse(getattr(frappe.local, "plt_support_sid", None))
                self.assertEqual(support_jobs.job_marks(), {})
                impersonation.guard_impersonated_write(role)

        for is_support, sid in ((True, self.support_sid), (False, self.member_sid)):
            with self.subTest(is_support=is_support):
                self.site.run(after_auth, sid=sid, method="POST", run_auth_hooks=True)

    def test_customer_change_does_not_erase_support_on_a_shared_row(self):
        def update_row(frappe, _support, _impersonation):
            from platform_core.identity import support_automation as automation

            fields = {"custom_plt_support_session", "custom_plt_support_link"}
            meta = SimpleNamespace(has_field=fields.__contains__)
            with patch.object(frappe, "get_meta", return_value=meta):
                marks = automation._row_marks()
            queue = self.site.tables[automation.QUEUE]
            if "waiting" in queue:
                automation._add_marks("waiting", marks)
            else:
                queue["waiting"] = marks

        for support_first in (True, False):
            with self.subTest(support_first=support_first):
                queue = self.site.tables["Automation Trigger Queue"] = {}
                order = (self.support_sid, self.member_sid)
                for sid in order if support_first else reversed(order):
                    self.site.run(update_row, sid=sid, method="POST", run_auth_hooks=True)
                self.assertEqual(queue["waiting"]["custom_plt_support_session"], self.record)
                self.assertIsNone(queue["waiting"]["custom_plt_support_link"])
