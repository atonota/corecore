# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-53 (deploy/live/desk_policy.py).

This module checks how the probe reads the sites.

These tests need no container. The trial reads the report of its probe with probe_report of
deploy/live/turkey_defaults.py: test_live_turkey_defaults.py holds the checks of the bytes.
Shared made-up data lives in live_desk_policy_fakes.py.
"""

import itertools
import json
import unittest
from unittest import mock

# The made-up data puts deploy/live and deploy/parity on the path of the import.
from live_desk_policy_fakes import SITE, TASK, right_site, Misuse, FakeBench
import desk_policy
import turkey_defaults


class ReadPolicyTest(unittest.TestCase):
    SITES = ["a.test", "b.test", "c.test"]

    def reading(self, bench, found=None):
        return desk_policy.read_policy(bench, TASK, found or dict.fromkeys(self.SITES, ""))

    def entry_of(self, **changed):
        return self.reading(FakeBench(**changed), {SITE: ""})["sites"][SITE]

    def test_reading_of_right_sites_has_no_finding_but_the_manager_outside(self):
        bench = FakeBench()
        report = self.reading(bench)
        wanted = right_site()
        # The made-up site holds one enabled manager without the operator role. The built-in
        # administrator, the manager who is off and the manager with both roles do not count.
        wanted["managers_without_operator_role"] = 1
        self.assertEqual(report, {"sites": dict.fromkeys(self.SITES, wanted)})
        self.assertEqual(bench.closed, self.SITES)
        kinds = {finding["kind"] for finding in desk_policy.findings_of(report)}
        self.assertEqual(kinds, {"manager outside"})

    def test_report_names_the_sites_and_the_fields_in_the_order_that_the_trial_reads(self):
        report = self.reading(FakeBench())
        self.assertEqual(list(report["sites"]), self.SITES)
        entry = report["sites"]["a.test"]
        self.assertEqual(list(entry), desk_policy.ENTRY_NAMES)
        self.assertEqual(list(entry["settings"]), sorted(desk_policy.SETTINGS))
        self.assertEqual(list(entry["hooks"]), sorted(desk_policy.HOOKS))
        self.assertEqual(list(entry["operator_role"]), desk_policy.ROLE_NAMES)

    def test_setting_is_compared_as_the_setup_of_the_app_compares_it(self):
        # The setup writes the field when "held != wanted". A text is not the number.
        for name, wanted in desk_policy.SETTINGS.items():
            kept = [wanted, float(wanted), bool(wanted)]
            rewritten = [1 - wanted, None, str(wanted), "", [wanted]]
            for held in kept + rewritten:
                with self.subTest(name=name, held=held):
                    entry = self.entry_of(held={("System Settings", name): held})
                    wanted_entry = right_site() | {"managers_without_operator_role": 1}
                    wanted_entry["settings"][name] = held in kept
                    self.assertEqual(entry, wanted_entry)
                    self.assertIs(type(entry["settings"][name]), bool)

    def test_home_page_is_compared_as_the_setup_of_the_app_compares_it(self):
        for held, same in (("panel", True), ("login", False), ("", False), (None, False), ("Panel", False),
                           (" panel", False), ("panel/", False), (0, False)):
            with self.subTest(held=held):
                entry = self.entry_of(held={("Website Settings", "home_page"): held})
                self.assertIs(entry["home_page"], same)
                self.assertEqual(entry["settings"], right_site()["settings"])

    def test_hook_list_without_the_hook_is_missing(self):
        for name, wanted in desk_policy.HOOKS.items():
            for held in ([], ["other.hook"], ["not." + wanted], [wanted + ".other"], [[wanted]]):
                with self.subTest(name=name, held=held):
                    entry = self.entry_of(hooks={name: held})
                    self.assertEqual(entry["hooks"], right_site()["hooks"] | {name: "missing"})

    def test_hook_of_another_app_after_the_hook_counts_in_the_lists_of_the_order(self):
        own = "platform_core.config.guest_probe.after_auth"
        for name, wanted in desk_policy.HOOKS.items():
            follows = "followed" if name in desk_policy.MAY_FOLLOW else "held"
            # Only the list of the hooks of the sign-in names a hook of the app that may follow.
            own_follows = "held" if name == "auth_hooks" else follows
            for held, state in (([wanted], "held"), (["other.hook", wanted], "held"),
                                ([wanted, "other.hook"], follows),
                                ([wanted, "other.hook", wanted], "held"),
                                ([wanted, wanted, "other.hook"], follows),
                                (["other.hook", wanted, "other.hook"], follows),
                                ([wanted, own], own_follows), ([own, wanted], "held"),
                                ([wanted, own, own], own_follows),
                                ([wanted, own, "other.hook"], follows),
                                ([wanted, "other.hook", own], follows),
                                ([wanted, own, own, "other.hook"], follows),
                                ([wanted, own, "other.hook", own], follows),
                                ([wanted, own, own, own, "other.hook"], follows),
                                ([wanted, "other.hook", own, own, own], follows),
                                # Another hook of this trial may not follow the wanted one.
                                ([wanted, sorted(set(desk_policy.HOOKS.values()) - {wanted})[0]], follows),
                                ([wanted, own + ".other"], follows),
                                ([wanted, own.upper()], follows), ([wanted, own + " "], follows),
                                # A hook that the app lists before the wanted one may not follow it.
                                ([wanted, "platform_core.identity.service_token.validate"], follows),
                                ([wanted, None], follows), ([wanted, ["other.hook"]], follows)):
                with self.subTest(name=name, held=held):
                    entry = self.entry_of(hooks={name: held})
                    self.assertEqual(entry["hooks"], right_site()["hooks"] | {name: state})

    def test_role_is_read_as_two_switches_or_as_no_role(self):
        both_off = {"disabled": False, "desk_access": False}
        for row, wanted in (({"disabled": 0, "desk_access": 1}, {"disabled": False, "desk_access": True}),
                            ({"disabled": 1, "desk_access": 0}, {"disabled": True, "desk_access": False}),
                            ({"disabled": None, "desk_access": None}, both_off),
                            (None, None)):
            for role, name in (("Platform Operator", "operator_role"), ("Tenant Admin", "tenant_admin_role")):
                with self.subTest(row=row, role=role):
                    entry = self.entry_of(roles={role: row})
                    self.assertEqual(entry[name], wanted)

    def test_role_whose_name_differs_in_the_case_of_a_letter_is_not_the_role(self):
        # The app sends a user to the panel unless the user holds the role under its exact name.
        row = {"disabled": 0, "desk_access": 1}
        for role, name in (("Platform Operator", "operator_role"), ("Tenant Admin", "tenant_admin_role")):
            for stored in (role.lower(), role.upper(), role + " "):
                with self.subTest(stored=stored):
                    bench = FakeBench()
                    del bench.roles[role]
                    bench.roles[stored] = row
                    entry = self.reading(bench, {SITE: ""})["sites"][SITE]
                    self.assertIsNone(entry[name])
                    # The other role, under its exact name, is still read.
                    other = "tenant_admin_role" if name == "operator_role" else "operator_role"
                    self.assertEqual(entry[other], right_site()[other])

    def test_user_who_holds_a_role_under_a_name_in_another_case_does_not_hold_the_role(self):
        managers = ["both@example.test", "manager@example.test"]
        for holders, outside in (
                ({"System Manager": managers, "Platform Operator": ["both@example.test"]}, 1),
                ({"System Manager": managers, "platform operator": ["both@example.test"]}, 2),
                ({"System Manager": managers, "Platform Operator ": ["both@example.test"]}, 2),
                ({"system manager": managers, "Platform Operator": ["both@example.test"]}, 0),
                ({"System Manager ": managers, "Platform Operator": ["both@example.test"]}, 0),
                ({"System Manager": managers, "Platform Operator": []}, 2),
                ({"System Manager": managers}, 2),
                ({"System Manager": [], "Platform Operator": ["both@example.test"]}, 0),
                ({"System Manager": ["Administrator", "off@example.test"], "Platform Operator": []}, 0)):
            with self.subTest(holders=holders):
                self.assertEqual(self.entry_of(holders=holders)["managers_without_operator_role"], outside)

    def test_manager_is_counted_only_when_the_user_exists_and_is_enabled(self):
        four = ["both@example.test", "manager@example.test", "operator@example.test", "second@example.test"]
        for managers, operators, outside in (
                (["manager@example.test"], ["operator@example.test"], 1),
                (four, [], 4),
                (four, ["operator@example.test"], 3),
                # Two rows of one user are one user.
                (["manager@example.test", "manager@example.test"], [], 1),
                # A row of the role can outlive its user.
                (["gone@example.test"], [], 0),
                (["gone@example.test", "manager@example.test"], [], 1),
                (["off@example.test"], [], 0),
                # The framework gives every role to the built-in administrator.
                (["Administrator"], [], 0),
                # No site should give the role to a guest. Such a guest counts.
                (["Guest"], [], 1),
                (["Guest", "manager@example.test", "operator@example.test"], ["operator@example.test"], 2),
                # A row can name its user in another case: the database answers with the user.
                (["MANAGER@example.test"], [], 1),
                (["MANAGER@example.test"], ["manager@example.test"], 0),
                (["manager@example.test"], ["MANAGER@example.test "], 0)):
            with self.subTest(managers=managers, operators=operators):
                holders = {"System Manager": managers, "Platform Operator": operators}
                self.assertEqual(self.entry_of(holders=holders)["managers_without_operator_role"], outside)

    def test_probe_asks_for_no_user_when_no_row_holds_the_role(self):
        for holders, asked in (
                ({"System Manager": [], "Platform Operator": []}, []),
                ({"System Manager": ["manager@example.test"], "Platform Operator": []},
                 [["manager@example.test"]]),
                ({"System Manager": [], "Platform Operator": ["operator@example.test"]},
                 [["operator@example.test"]]),
                # A row under a name in another case is no row of the role.
                ({"system manager": ["manager@example.test"], "Platform Operator": []}, [])):
            with self.subTest(holders=holders):
                bench = FakeBench(holders=holders)
                self.reading(bench, {SITE: ""})
                self.assertEqual(bench.asked_users, asked)

    def test_probe_does_not_catch_what_the_made_up_bench_refuses(self):
        bench = FakeBench()
        bench.get_hooks = mock.Mock(side_effect=Misuse("refused"))
        with self.assertRaises(Misuse):
            self.reading(bench, {SITE: ""})
        # The probe still closed the site that it had opened.
        self.assertEqual(bench.closed, [SITE])

    def test_every_entry_that_the_probe_writes_has_the_form_that_the_trial_reads(self):
        fields = [None, 0, 1, "1", "panel"]
        # None: every hook list of the made-up bench holds its hook.
        lists = [None, [], ["other.hook"], [TASK["hooks"]["website_path_resolver"], "other.hook"]]
        rows = [None, {"disabled": 1, "desk_access": 1}, {"disabled": None, "desk_access": 0}]
        managers = [[], ["manager@example.test"], ["manager@example.test", "Guest"]]
        states, counts = set(), set()
        for field, hooks, row, outside in itertools.product(fields, lists, rows, managers):
            with self.subTest(field=field, hooks=hooks, row=row, outside=outside):
                bench = FakeBench(held=dict.fromkeys(list(FakeBench().held), field),
                                  hooks=None if hooks is None else dict.fromkeys(desk_policy.HOOKS, hooks),
                                  roles={"Platform Operator": row, "Tenant Admin": row},
                                  holders={"System Manager": outside})
                report = self.reading(bench, {SITE: ""})
                entry = report["sites"][SITE]
                # The site was read: a made-up bench that refuses a call does not pass here.
                self.assertEqual(list(entry), desk_policy.ENTRY_NAMES)
                self.assertTrue(desk_policy.is_site_entry(entry))
                printed = b"\n" + json.dumps(report).encode("ascii") + b"\n"
                self.assertEqual(turkey_defaults.probe_report(printed, desk_policy.is_site_entry), report)
                states.update(entry["hooks"].values())
                counts.add(entry["managers_without_operator_role"])
        self.assertEqual((states, counts), (set(desk_policy.HOOK_STATES), {0, 1, 2}))

    def test_report_holds_no_user_name_and_no_text_of_a_site(self):
        bench = FakeBench(held={("Website Settings", "home_page"): "a page of the site"})
        report = self.reading(bench)
        # Every site was read, so the report could hold what the bench answered.
        for site in self.SITES:
            self.assertEqual(list(report["sites"][site]), desk_policy.ENTRY_NAMES)
        self.assertEqual(report["sites"][self.SITES[0]]["home_page"], False)

        def texts(held):
            if isinstance(held, dict):
                return set(held) | texts(list(held.values()))
            if isinstance(held, list):
                return {text for inner in held for text in texts(inner)}
            return {held} if isinstance(held, str) else set()

        # Every text of the report is a name that the trial knows before it reads a site.
        known = {"sites", *self.SITES, *desk_policy.ENTRY_NAMES, *desk_policy.SETTINGS, *desk_policy.HOOKS,
                 *desk_policy.ROLE_NAMES, *desk_policy.HOOK_STATES}
        self.assertEqual(texts(report) - known, set())

    def test_reading_goes_on_after_a_site_that_fails(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench("b.test", step)
                report = self.reading(bench)
                self.assertEqual(report["sites"]["b.test"], {"unreadable": "ConnectionError"})
                self.assertIn("settings", report["sites"]["c.test"])
                self.assertEqual(bench.closed, self.SITES)

    def test_site_that_cannot_be_closed_is_unreadable_and_the_next_site_is_read(self):
        bench = FakeBench("b.test", "close")
        report = self.reading(bench)
        self.assertEqual(report["sites"]["b.test"], {"unreadable": "RuntimeError"})
        self.assertIn("settings", report["sites"]["c.test"])
        self.assertEqual(bench.closed, self.SITES)

    def test_site_that_fails_at_reading_and_at_closing_is_one_finding(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                report = self.reading(FakeBench("a.test", step + "+close"))
                # The entry names one of the two errors. Which one is no rule of the trial.
                self.assertIn(report["sites"]["a.test"],
                              ({"unreadable": "ConnectionError"}, {"unreadable": "RuntimeError"}))
                self.assertIn("settings", report["sites"]["b.test"])

    def test_request_to_end_the_process_is_no_error_of_a_site(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench("a.test", step, error=SystemExit)
                with self.assertRaises(SystemExit):
                    self.reading(bench)
                # The site that was open is still closed before the request goes on. No next site opens.
                self.assertEqual(bench.closed, ["a.test"])
        bench = FakeBench("a.test", "close", error=SystemExit)
        with self.assertRaises(SystemExit):
            self.reading(bench)
        self.assertNotIn("b.test", bench.closed)

    def test_interrupt_from_the_keyboard_is_no_error_of_a_site(self):
        for step in ("open", "connect", "read"):
            with self.subTest(step=step):
                bench = FakeBench("a.test", step, error=KeyboardInterrupt)
                with self.assertRaises(KeyboardInterrupt):
                    self.reading(bench)
                # The site that was open is still closed before the interrupt goes on.
                self.assertEqual(bench.closed, ["a.test"])
        with self.assertRaises(KeyboardInterrupt):
            self.reading(FakeBench("a.test", "close", error=KeyboardInterrupt))

    def test_error_of_a_class_without_a_python_name_is_reported_as_an_exception(self):
        for name, kind in (("no name", "Exception"), ("class", "Exception"), ("ReadError", "ReadError")):
            for step in ("open", "connect", "read", "close"):
                with self.subTest(name=name, step=step):
                    report = self.reading(FakeBench("a.test", step, error_name=name))
                    self.assertEqual(report["sites"]["a.test"], {"unreadable": kind})
                    self.assertTrue(desk_policy.is_site_entry(report["sites"]["a.test"]))

    def test_report_of_an_unreadable_site_holds_the_kind_of_the_error_and_not_its_text(self):
        printed = json.dumps(self.reading(FakeBench("a.test", "connect")))
        self.assertNotIn("db.internal.example", printed)

    def test_folder_whose_settings_file_cannot_be_looked_at_is_never_opened(self):
        bench = FakeBench()
        report = self.reading(bench, {"a.test": "", "locked.test": "PermissionError"})
        self.assertEqual(report["sites"]["locked.test"], {"unreadable": "PermissionError"})
        self.assertEqual(bench.closed, ["a.test"])


if __name__ == "__main__":
    unittest.main()
