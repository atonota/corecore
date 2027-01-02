# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-53 (deploy/live/desk_policy.py).

This module checks what the app writes, the findings and the form of the report.

These tests need no container. The trial reads the report of its probe with probe_report of
deploy/live/turkey_defaults.py: test_live_turkey_defaults.py holds the checks of the bytes.
Shared made-up data lives in live_desk_policy_fakes.py.
"""

import ast
import json
import unittest

# The made-up data puts deploy/live and deploy/parity on the path of the import.
from live_desk_policy_fakes import SITE, APP, TASK, right_site, report_of, assigned, FakeDocker, FakeBench
import desk_policy
import secret_files


class AppTest(unittest.TestCase):
    """The trial expects what the app writes, compares as the app compares and names what the app names."""

    POLICY = APP / "config/desk_policy.py"

    def test_trial_expects_the_settings_and_the_home_page_of_the_app(self):
        self.assertEqual(desk_policy.SETTINGS, ast.literal_eval(assigned(self.POLICY, "SYSTEM_SETTINGS")))
        self.assertEqual(desk_policy.HOME_PAGE, ast.literal_eval(assigned(self.POLICY, "PANEL_ROUTE")))
        # The app writes the route of the panel into the field home_page, and into no other field.
        written = assigned(self.POLICY, "WEBSITE_SETTINGS")
        fields = {ast.literal_eval(name):
                  ast.literal_eval(assigned(self.POLICY, held.id) if isinstance(held, ast.Name) else held)
                  for name, held in zip(written.keys, written.values)}
        self.assertEqual(fields, {"home_page": desk_policy.HOME_PAGE})

    def test_trial_sends_the_task_that_holds_what_the_app_writes(self):
        self.assertEqual(TASK["settings"], desk_policy.SETTINGS)
        self.assertEqual(TASK["hooks"], desk_policy.HOOKS)
        self.assertEqual(TASK["home_page"], desk_policy.HOME_PAGE)
        self.assertEqual(TASK["may_follow"], desk_policy.MAY_FOLLOW)

    def test_probe_calls_a_field_right_only_when_it_equals_the_number_of_the_setup(self):
        # The setup of the app writes a field when what the site holds differs from the number.
        # A text, a part of a number and another sign differ from the number.
        table = (0, 1, 2, -1, 0.5, False, True, 0.0, 1.0, "0", "1", " 1", "", None)
        equal = {0: ["0", "False", "0.0"], 1: ["1", "True", "1.0"]}
        for name, wanted in desk_policy.SETTINGS.items():
            with self.subTest(name=name):
                right = []
                for held in table:
                    bench = FakeBench(held={("System Settings", name): held})
                    entry = desk_policy.read_policy(bench, TASK, {SITE: ""})["sites"][SITE]
                    if entry["settings"][name]:
                        right.append(repr(held))
                self.assertEqual(right, equal[wanted])

    def test_trial_names_the_roles_of_the_app(self):
        self.assertEqual(desk_policy.OPERATOR_ROLE, ast.literal_eval(assigned(self.POLICY, "OPERATOR_ROLE")))
        admin = APP / "access/tenant_admin.py"
        self.assertEqual(desk_policy.TENANT_ADMIN_ROLE, ast.literal_eval(assigned(admin, "ROLE")))

    def test_app_lists_the_three_hooks(self):
        tree = ast.parse(self.POLICY.read_text(encoding="utf-8"))
        defined = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        for name, wanted in desk_policy.HOOKS.items():
            with self.subTest(name=name):
                self.assertIn(wanted, ast.literal_eval(assigned(APP / "hooks.py", name)))
                module, _, function = wanted.rpartition(".")
                self.assertEqual(module, "platform_core.config.desk_policy")
                self.assertIn(function, defined)

    def test_app_lists_after_a_hook_only_the_hooks_that_may_follow_it(self):
        self.assertEqual(sorted(desk_policy.MAY_FOLLOW), ["auth_hooks", "website_path_resolver"])
        for name, may_follow in desk_policy.MAY_FOLLOW.items():
            with self.subTest(name=name):
                listed = ast.literal_eval(assigned(APP / "hooks.py", name))
                self.assertEqual(listed.count(desk_policy.HOOKS[name]), 1)
                self.assertEqual(listed[listed.index(desk_policy.HOOKS[name]) + 1:], may_follow)


class FindingsTest(unittest.TestCase):
    def found(self, entry):
        findings = desk_policy.findings_of(report_of(entry))
        # Every finding names the site of the entry.
        for finding in findings:
            self.assertEqual(finding["site"], SITE)
        return [(finding["kind"], finding["what"]) for finding in findings]

    def test_site_with_the_policy_has_no_finding(self):
        self.assertEqual(desk_policy.findings_of(report_of(right_site())), [])

    def test_each_wrong_setting_is_one_finding_that_names_the_field(self):
        for name, wanted in desk_policy.SETTINGS.items():
            with self.subTest(name=name):
                entry = right_site()
                entry["settings"][name] = False
                self.assertEqual(self.found(entry), [
                    ("wrong setting", f"System Settings {name} is not {wanted}")])

    def test_other_home_page_is_a_finding(self):
        entry = right_site()
        entry["home_page"] = False
        self.assertEqual(self.found(entry), [
            ("wrong home page", "Website Settings home_page is not 'panel'")])

    def test_each_missing_hook_is_one_finding_that_names_the_list(self):
        for name, wanted in desk_policy.HOOKS.items():
            with self.subTest(name=name):
                entry = right_site()
                entry["hooks"][name] = "missing"
                self.assertEqual(self.found(entry), [
                    ("hook missing", f"the hook list {name} does not hold {wanted}")])

    def test_hook_that_another_hook_follows_is_one_finding_that_names_the_list(self):
        for name in desk_policy.MAY_FOLLOW:
            with self.subTest(name=name):
                entry = right_site()
                entry["hooks"][name] = "followed"
                self.assertEqual(self.found(entry), [
                    ("hook followed", f"a hook that may not follow {desk_policy.HOOKS[name]} "
                                      f"stands after it in the hook list {name}")])

    def test_findings_of_a_site_come_in_the_order_of_the_steps(self):
        entry = right_site()
        entry["settings"] = dict.fromkeys(entry["settings"], False)
        entry["home_page"] = False
        entry["hooks"] = dict.fromkeys(entry["hooks"], "missing")
        entry["operator_role"] = None
        entry["tenant_admin_role"] = {"disabled": True, "desk_access": True}
        entry["managers_without_operator_role"] = 3
        self.assertEqual(self.found(entry), [
            ("wrong setting", "System Settings enable_onboarding is not 0"),
            ("wrong setting", "System Settings disable_system_update_notification is not 1"),
            ("wrong setting", "System Settings disable_change_log_notification is not 1"),
            ("wrong home page", "Website Settings home_page is not 'panel'"),
            ("hook missing", "the hook list before_request does not hold "
                             "platform_core.config.desk_policy.before_request"),
            ("hook missing", "the hook list auth_hooks does not hold "
                             "platform_core.config.desk_policy.after_auth"),
            ("hook missing", "the hook list website_path_resolver does not hold "
                             "platform_core.config.desk_policy.resolve_website_path"),
            ("role missing", "the role Platform Operator does not exist"),
            ("wrong role", "the role Tenant Admin has the Desk switch on"),
            ("manager outside", "3 enabled users hold System Manager without the role Platform Operator"),
        ])

    def test_missing_operator_role_is_a_finding(self):
        entry = right_site()
        entry["operator_role"] = None
        self.assertEqual(self.found(entry), [("role missing", "the role Platform Operator does not exist")])

    def test_operator_role_that_is_off_or_opens_no_desk_is_a_finding(self):
        for held in ({"disabled": True, "desk_access": True}, {"disabled": False, "desk_access": False},
                     {"disabled": True, "desk_access": False}):
            with self.subTest(held=held):
                entry = right_site()
                entry["operator_role"] = held
                self.assertEqual(self.found(entry), [
                    ("wrong role", "the role Platform Operator is off or does not open the Desk")])

    def test_missing_tenant_administrator_role_is_a_finding(self):
        entry = right_site()
        entry["tenant_admin_role"] = None
        self.assertEqual(self.found(entry), [("role missing", "the role Tenant Admin does not exist")])

    def test_tenant_administrator_role_that_opens_the_desk_is_a_finding(self):
        for disabled in (False, True):
            with self.subTest(disabled=disabled):
                entry = right_site()
                entry["tenant_admin_role"] = {"disabled": disabled, "desk_access": True}
                self.assertEqual(self.found(entry),
                                 [("wrong role", "the role Tenant Admin has the Desk switch on")])

    def test_tenant_administrator_role_that_is_off_and_opens_no_desk_is_no_finding(self):
        entry = right_site()
        entry["tenant_admin_role"] = {"disabled": True, "desk_access": False}
        self.assertEqual(self.found(entry), [])

    def test_manager_without_the_operator_role_is_a_finding_with_a_count(self):
        entry = right_site()
        entry["managers_without_operator_role"] = 2
        self.assertEqual(self.found(entry), [
            ("manager outside", "2 enabled users hold System Manager without the role Platform Operator")])

    def test_site_that_could_not_be_read_is_one_finding_and_the_other_site_is_judged(self):
        wrong = right_site()
        wrong["home_page"] = False
        report = {"sites": {"a.test": {"unreadable": "OperationalError"}, "b.test": wrong}}
        self.assertEqual(desk_policy.findings_of(report), [
            {"kind": "not read", "site": "a.test", "what": "the site could not be read (OperationalError)"},
            {"kind": "wrong home page", "site": "b.test",
             "what": "Website Settings home_page is not 'panel'"},
        ])


class FormTest(unittest.TestCase):
    """The trial reads only the form of an entry that its probe writes."""

    def changed(self, **names):
        return right_site() | names

    def test_entries_that_the_probe_can_write_are_read(self):
        role_off = {"disabled": True, "desk_access": False}
        written = {
            "a right site": right_site(),
            "every setting differs": self.changed(
                settings=dict.fromkeys(sorted(desk_policy.SETTINGS), False)),
            "another home page": self.changed(home_page=False),
            "every hook is missing": self.changed(hooks=dict.fromkeys(sorted(desk_policy.HOOKS), "missing")),
            "another hook follows the resolver": self.changed(
                hooks=right_site()["hooks"] | {"website_path_resolver": "followed"}),
            "another hook follows the hook of the sign-in": self.changed(
                hooks=right_site()["hooks"] | {"auth_hooks": "followed"}),
            "no operator role": self.changed(operator_role=None),
            "no tenant administrator role": self.changed(tenant_admin_role=None),
            "roles that are off": self.changed(operator_role=role_off, tenant_admin_role=dict(role_off)),
            "very many managers outside": self.changed(managers_without_operator_role=2 ** 63 - 1),
            "a site that could not be read": {"unreadable": "OperationalError"},
        }
        for kind, entry in written.items():
            with self.subTest(kind=kind):
                self.assertTrue(desk_policy.is_site_entry(entry))
                report = desk_policy.run_trial(FakeDocker(sites={SITE: entry}), "made-up")
                self.assertEqual(report["sites"], {SITE: entry})

    def not_written(self):
        site = right_site()
        settings, hooks, operator = site["settings"], site["hooks"], site["operator_role"]
        first_setting, first_hook = sorted(settings)[0], sorted(hooks)[0]
        entries = {
            "a list": [],
            "a list of the name": ["unreadable"],
            "a text": "read",
            "the name as a text": "unreadable",
            "a number": 5,
            "nothing": None,
            "no name": {},
            "a name that the probe does not write": self.changed(other=1),
            "a site that is read and unreadable": self.changed(unreadable="OSError"),
            "the names in another order": dict(reversed(list(site.items()))),
            "a setting that is missing": self.changed(
                settings={name: held for name, held in settings.items() if name != first_setting}),
            "a setting that the probe does not read": self.changed(settings=settings | {"other": True}),
            "the settings in another order": self.changed(settings=dict(reversed(list(settings.items())))),
            "settings as text": self.changed(settings="none"),
            "settings as a list": self.changed(settings=[True, True, True]),
            "settings as the list of their names": self.changed(settings=sorted(settings)),
            "hooks as the list of their names": self.changed(hooks=sorted(hooks)),
            "a role as the list of its names": self.changed(operator_role=list(operator)),
            "a hook list that is missing": self.changed(
                hooks={name: held for name, held in hooks.items() if name != first_hook}),
            "a hook list that the probe does not read": self.changed(hooks=hooks | {"other": "held"}),
            "the hook lists in another order": self.changed(hooks=dict(reversed(list(hooks.items())))),
            "hooks as text": self.changed(hooks="held"),
            "a role name that the probe does not write": self.changed(
                operator_role=operator | {"other": True}),
            "the switches of a role in another order": self.changed(
                operator_role={"desk_access": True, "disabled": False}),
            "a role without the Desk switch": self.changed(operator_role={"disabled": False}),
            "a role without a switch": self.changed(tenant_admin_role={}),
            "a role as text": self.changed(operator_role="on"),
            "a role as a switch": self.changed(tenant_admin_role=False),
            "a role as a list": self.changed(operator_role=[False, True]),
        }
        for held in (0, 1, "true", "", None, [], 1.0):
            entries[f"a setting as {held!r}"] = self.changed(settings=settings | {first_setting: held})
            entries[f"the home page as {held!r}"] = self.changed(home_page=held)
            entries[f"the Desk switch of a role as {held!r}"] = self.changed(
                operator_role=operator | {"desk_access": held})
            entries[f"the off switch of a role as {held!r}"] = self.changed(
                tenant_admin_role=operator | {"disabled": held})
        for held in ("last", "not last", "Held", "held ", "", True, None, 0, ["held"], {"held": True}):
            entries[f"a state of a hook as {held!r}"] = self.changed(hooks=hooks | {first_hook: held})
        # The place of a hook counts only in the lists of the order.
        entries["before_request as followed"] = self.changed(hooks=hooks | {"before_request": "followed"})
        for held in ("0", None, False, True, -1, [], 0.0, 1.5, {}, 2 ** 63):
            entries[f"the count as {held!r}"] = self.changed(managers_without_operator_role=held)
        for held in (False, None, "", 1, "no name", "class", "Tür", ["OSError"]):
            entries[f"unreadable as {held!r}"] = {"unreadable": held}
        entries["unreadable with a second name"] = {"unreadable": "OSError", "other": True}
        return entries

    def test_entry_that_the_probe_cannot_write_is_no_entry(self):
        for kind, entry in self.not_written().items():
            with self.subTest(kind=kind):
                self.assertFalse(desk_policy.is_site_entry(entry))

    def test_answer_with_an_entry_that_the_probe_cannot_write_stops_the_trial(self):
        for kind, entry in self.not_written().items():
            with self.subTest(kind=kind):
                answer = json.dumps({"sites": {SITE: entry}}) + "\n"
                with self.assertRaisesRegex(secret_files.TrialError, "did not end with a report"):
                    desk_policy.run_trial(FakeDocker(answer=answer), "made-up")

    def test_answer_that_does_not_end_as_the_probe_ends_stops_the_trial(self):
        report = json.dumps({"sites": {SITE: right_site()}}).encode("ascii")
        as_the_probe_ends = desk_policy.run_trial(FakeDocker(output=b"\n" + report + b"\n"), "made-up")
        self.assertEqual(as_the_probe_ends["findings"], [])
        # The rules of the bytes are tested with the reader of the report. Here one case shows that
        # this trial uses that reader.
        with self.assertRaisesRegex(secret_files.TrialError, "did not end with a report"):
            desk_policy.run_trial(FakeDocker(output=b"\n" + report + b"\nthe wrapper is done\n"), "made-up")
        # The probe writes nothing before the line end of its report: another line there is not the probe's.
        with self.assertRaisesRegex(secret_files.TrialError, "did not end with a report"):
            desk_policy.run_trial(FakeDocker(output=b"the wrapper starts\n" + report + b"\n"), "made-up")


if __name__ == "__main__":
    unittest.main()
