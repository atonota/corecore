# SPDX-License-Identifier: MIT
"""File checks for the live trial of G-53 (deploy/live/desk_policy.py).

These tests need no container. The trial reads the report of its probe with probe_report of
deploy/live/turkey_defaults.py: test_live_turkey_defaults.py holds the checks of the bytes.
"""

import ast
import contextlib
import copy
import io
import itertools
import json
import os
import runpy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "parity"))

import desk_policy  # noqa: E402
import secret_files  # noqa: E402
import turkey_defaults  # noqa: E402
from test_live_turkey_defaults import FakeDocker as ListingDocker  # noqa: E402

SITE = "demo.test"
APP = DEPLOY.parent / "apps/platform_core/platform_core"
# Every call that the probe makes on the framework. None of them changes a site.
PROBE_CALLS = {
    "frappe.init", "frappe.connect", "frappe.destroy", "frappe.get_hooks", "frappe.get_all",
    "frappe.db.get_single_value", "frappe.db.get_value",
}
# What the trial sends to the probe: the names are in the order of the alphabet.
TASK = {
    "settings": {"disable_change_log_notification": 1, "disable_system_update_notification": 1,
                 "enable_onboarding": 0},
    "home_page": "panel",
    "hooks": {"auth_hooks": "platform_core.config.desk_policy.after_auth",
              "before_request": "platform_core.config.desk_policy.before_request",
              "website_path_resolver": "platform_core.config.desk_policy.resolve_website_path"},
    "may_follow": {"auth_hooks": ["platform_core.config.guest_probe.after_auth"],
                   "website_path_resolver": []},
    "operator_role": "Platform Operator",
    "tenant_admin_role": "Tenant Admin",
    "manager_role": "System Manager",
}


def right_site():
    """What the probe reports about a site that holds the Desk policy."""
    return {
        "settings": dict.fromkeys(sorted(desk_policy.SETTINGS), True),
        "home_page": True,
        "hooks": dict.fromkeys(sorted(desk_policy.HOOKS), "held"),
        "operator_role": {"disabled": False, "desk_access": True},
        "tenant_admin_role": {"disabled": False, "desk_access": False},
        "managers_without_operator_role": 0,
    }


def report_of(entry):
    return {"project": "made-up", "sites": {SITE: entry}}


def assigned(path, name):
    """The value that a module of the app gives to <name> at its top level, as it is written."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # The line can carry the kind of the value: both ways of writing it count.
    found = [node.value for node in tree.body
             if (isinstance(node, ast.Assign)
                 and [getattr(target, "id", "") for target in node.targets] == [name])
             or (isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == name)]
    if len(found) != 1:
        raise AssertionError(f"{path.name} gives {name} {len(found)} times")
    return found[0]


class FakeDocker(ListingDocker):
    """Answers the docker calls of the trial with a made-up probe report of the Desk policy."""

    def __init__(self, command=("docker",), sites=None, running="aaa tenant-web\n", answer=None, output=None):
        super().__init__(command, {SITE: right_site()} if sites is None else sites, running, answer, output)

    def run_bytes(self, *arguments, bytes_input):
        # Like the probe: a line end, then the answer. No line of the bench comes first, because the
        # probe sends what the framework writes nowhere.
        printed = super().run_bytes(*arguments, bytes_input=bytes_input)
        if self.output is not None:
            return printed
        return b"\n" + printed.removeprefix(b"a line of the bench\n")


class Misuse(BaseException):
    """A call that the made-up bench refuses. The probe catches no such error, so the test ends."""


def loose(name):
    """A name as the database of the live-like environment compares it: no case, no blank at the end."""
    return name.rstrip(" ").casefold()


class FakeBench:
    """Stands in for the frappe module. One site fails at the step that the test names.

    <held> gives another content to a field, <hooks> another list to a hook list and <roles>
    another row, or no row, to a role. <holders> names the users of each role: the rows of the
    table of the roles of the users. The bench looks a name up as a database can: without the
    case of the letters and without a blank at the end. <noise> is printed when a site opens,
    without a line end, as the framework can do. With <error> the site fails with an error of
    that class. With <error_name> the error is of a class that a program built under that name.
    """

    HOLDERS = {"System Manager": ["Administrator", "both@example.test", "manager@example.test",
                                  "off@example.test"],
               "Platform Operator": ["both@example.test", "operator@example.test",
                                     "second@example.test"]}
    # The users of the site: the name and whether the user is enabled.
    USERS = {"Administrator": 1, "Guest": 1, "both@example.test": 1, "manager@example.test": 1,
             "off@example.test": 0, "operator@example.test": 1, "second@example.test": 1}

    def __init__(self, failing_site="", failing_step="", noise="", held=None, hooks=None, roles=None,
                 error=None, error_name=None, holders=None):
        self.failing_site, self.failing_step = failing_site, failing_step
        self.error, self.error_name = error, error_name
        self.noise = noise
        self.held = {("System Settings", name): wanted for name, wanted in desk_policy.SETTINGS.items()}
        self.held[("Website Settings", "home_page")] = "panel"
        self.held.update(held or {})
        self.hooks = {name: ["other.hook", wanted] for name, wanted in desk_policy.HOOKS.items()}
        self.hooks.update(hooks or {})
        self.roles = {"Platform Operator": {"disabled": 0, "desk_access": 1},
                      "Tenant Admin": {"disabled": 0, "desk_access": 0}}
        self.roles.update(roles or {})
        self.holders = self.HOLDERS if holders is None else holders
        self.site = ""
        self.closed = []
        # Every list of names that the probe asked the users for.
        self.asked_users = []
        self.db = self

    def fail_at(self, step):
        # "read+close" names two steps.
        if self.site == self.failing_site and step in self.failing_step.split("+"):
            kind, text = ConnectionError, "db.internal.example refused the connection"
            if step == "close":
                kind, text = RuntimeError, "db.internal.example did not close"
            if self.error is not None:
                kind = self.error
            if self.error_name is not None:
                kind = type(self.error_name, (kind,), {})
            raise kind(text)

    def init(self, site, force=False):
        # Like the framework: a site that is still open stays open, unless the caller forces it.
        if self.site and not force:
            return
        self.site = site
        sys.stdout.write(self.noise)
        self.fail_at("open")

    def connect(self):
        self.fail_at("connect")

    def destroy(self):
        self.closed.append(self.site)
        self.fail_at("close")
        self.site = ""

    # The parameters carry the names that the framework gives them, so a call by name works too.
    def get_single_value(self, doctype, fieldname, cache=True):
        self.fail_at("read")
        if cache:
            raise Misuse("the reading must not come from the cache")
        return self.held[(doctype, fieldname)]

    def get_hooks(self, hook=None):
        return self.hooks[hook]

    def get_value(self, doctype, filters=None, fieldname="name", as_dict=False):
        # The fields may come in any order: the probe reads the row by the names of its fields.
        if (doctype, sorted(fieldname), as_dict) != ("Role", ["desk_access", "disabled", "name"], True):
            raise Misuse((doctype, fieldname, as_dict))
        for stored, row in self.roles.items():
            if loose(stored) == loose(filters):
                return row and {"name": stored, **row}
        return None

    def get_all(self, doctype, filters=None, fields=None, pluck=None):
        if doctype == "Has Role":
            if set(filters) != {"role", "parenttype"} or filters["parenttype"] != "User" \
                    or pluck is not None or sorted(fields or []) != ["parent", "role"]:
                raise Misuse((filters, pluck, fields))
            return [{"parent": user, "role": stored} for stored, users in self.holders.items()
                    for user in users if loose(stored) == loose(filters["role"])]
        operator, names = filters["name"]
        if (doctype, set(filters), filters["enabled"], pluck, fields, operator) != (
                "User", {"name", "enabled"}, 1, "name", None, "in"):
            raise Misuse((filters, pluck, fields))
        if not names:
            raise Misuse("the probe asks for the users of a list of no names")
        self.asked_users.append(list(names))
        # The stored name of every enabled user that is asked for: once, and only when the user exists.
        asked = {loose(name) for name in names}
        return [stored for stored, enabled in self.USERS.items() if enabled and loose(stored) in asked]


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


class ProbeTest(unittest.TestCase):
    def entered_without_the_setting(self, text):
        """The folders that the text of a probe enters when the setting of the folder is not there."""
        entered = []

        def enter(folder):
            entered.append(folder)
            raise Misuse(folder)

        with tempfile.TemporaryDirectory() as folder:
            probe = Path(folder, "probe.py")
            probe.write_text(text, encoding="utf-8")
            with mock.patch.dict(sys.modules, {"frappe": FakeBench()}), mock.patch.dict(os.environ), \
                    mock.patch.object(os, "chdir", enter), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))):
                os.environ.pop("ATONOTA_SITES_PATH", None)
                with self.assertRaises(Misuse):
                    runpy.run_path(str(probe), run_name="__main__")
        return entered

    def test_probe_text_enters_the_folder_of_the_live_bench_without_the_setting(self):
        live = ["/home/frappe/frappe-bench/sites"]
        self.assertEqual(self.entered_without_the_setting(desk_policy.POLICY_PROBE), live)
        # The probe of the other trial enters the same folder.
        self.assertEqual(self.entered_without_the_setting(turkey_defaults.SETTINGS_PROBE), live)

    def test_probe_calls_only_the_reading_functions_of_the_framework(self):
        def dotted(node):
            if isinstance(node, ast.Name):
                return node.id
            return dotted(node.value) + "." + node.attr if isinstance(node, ast.Attribute) else ""

        tree = ast.parse(desk_policy.POLICY_PROBE)
        called = {dotted(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        self.assertEqual({name for name in called if name.startswith("frappe.")}, PROBE_CALLS)
        # The probe reaches the framework under these names and under no other: also not for a
        # value that it only reads.
        reached = {dotted(node) for node in ast.walk(tree)
                   if isinstance(node, ast.Attribute) and dotted(node).startswith("frappe.")}
        self.assertEqual(reached, PROBE_CALLS | {"frappe.db"})
        # The probe gives the framework no other name. Every place that names it reaches into it,
        # but for one: the call of the reading takes it once.
        roots = [node.value for node in ast.walk(tree) if isinstance(node, ast.Attribute)]
        bare = [node for node in ast.walk(tree)
                if isinstance(node, ast.Name) and node.id == "frappe" and node not in roots]
        handed = [given for node in ast.walk(tree)
                  if isinstance(node, ast.Call) and dotted(node.func) == "read_policy"
                  for given in [*node.args, *(keyword.value for keyword in node.keywords)]
                  if dotted(given) == "frappe"]
        self.assertEqual(bare, handed)
        self.assertEqual(len(handed), 1)
        # The probe keeps no part of the framework under another name: whatever it reaches, it calls.
        used = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)] + roots
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and dotted(node).startswith("frappe."):
                self.assertIn(node, used)
        # The framework has one name in the probe: no line imports it, or a part of it, under another.
        imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
        framework = [(alias.name, alias.asname) for node in imports for alias in node.names
                     if "frappe" in (alias.name.split(".")[0],
                                     (getattr(node, "module", "") or "").split(".")[0])]
        self.assertEqual(set(framework), {("frappe", None)})

    @contextlib.contextmanager
    def probe_files(self, sites=("b.test", "a.test")):
        """A made-up sites folder and the text of the probe beside it."""
        with tempfile.TemporaryDirectory() as folder:
            bench_sites = Path(folder, "sites")
            for name in (*sites, "assets"):
                (bench_sites / name).mkdir(parents=True)
            for name in sites:
                (bench_sites / name / "site_config.json").write_text("{}", encoding="utf-8")
            probe = Path(folder, "probe.py")
            probe.write_text(desk_policy.POLICY_PROBE, encoding="utf-8")
            yield probe, bench_sites

    @contextlib.contextmanager
    def first_output(self):
        """Put a file behind the first output of this process, and give both outputs back afterwards."""
        kept_output, kept_errors = os.dup(1), os.dup(2)
        sys.stdout.flush()
        sys.stderr.flush()
        with tempfile.TemporaryFile() as channel:
            os.dup2(channel.fileno(), 1)
            try:
                yield channel
            finally:
                os.dup2(kept_output, 1)
                os.dup2(kept_errors, 2)
                os.close(kept_output)
                os.close(kept_errors)

    def printed_by_the_probe(self, bench, sites=("b.test", "a.test"), ends=None):
        """Run the text of the probe itself on a made-up sites folder, and return the bytes of its report.

        The report stands on the first output of the process. What the framework writes on sys.stdout
        is kept in self.framework_printed. With <ends> the probe has to end with an error of that class.
        """
        printed = io.StringIO()
        started_in = os.getcwd()
        with self.probe_files(sites) as (probe, bench_sites), self.first_output() as channel:
            try:
                with mock.patch.dict(sys.modules, {"frappe": bench}), \
                        mock.patch.dict(os.environ, {"ATONOTA_SITES_PATH": str(bench_sites)}), \
                        mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))), \
                        contextlib.redirect_stdout(printed), \
                        (self.assertRaises(ends) if ends else contextlib.nullcontext()) as ending:
                    runpy.run_path(str(probe), run_name="__main__")
                # The error with which the probe ended: its code is the exit code of the process.
                self.probe_end = ending.exception if ends else None
            finally:
                os.chdir(started_in)
            channel.seek(0)
            written = channel.read()
        self.framework_printed = printed.getvalue()
        return written

    def test_probe_text_reads_the_sites_of_the_folder_and_ends_with_the_report(self):
        # The bench prints a warning without a line end. The warning stays off the channel of the report.
        bench = FakeBench(noise="a warning of the bench")
        printed = self.printed_by_the_probe(bench)
        self.assertEqual(self.framework_printed, "a warning of the bench" * 2)
        self.assertNotIn(b"a warning of the bench", printed)
        report = turkey_defaults.probe_report(printed, desk_policy.is_site_entry)
        wanted = right_site() | {"managers_without_operator_role": 1}
        self.assertEqual(report, {"sites": {"a.test": wanted, "b.test": wanted}})
        self.assertEqual(bench.closed, ["a.test", "b.test"])

    def test_probe_text_reports_a_site_that_fails_and_reads_the_next_one(self):
        printed = self.printed_by_the_probe(FakeBench(failing_site="a.test", failing_step="connect"))
        report = turkey_defaults.probe_report(printed, desk_policy.is_site_entry)
        self.assertEqual(report["sites"]["a.test"], {"unreadable": "ConnectionError"})
        self.assertIn("settings", report["sites"]["b.test"])
        self.assertNotIn(b"db.internal.example", printed)

    def test_probe_that_the_framework_ends_at_a_site_prints_no_report_and_the_trial_ends_with_two(self):
        class Failing(FakeDocker):
            def run_bytes(self, *arguments, bytes_input):
                raise secret_files.TrialError("docker exec -i failed: ")

        for step in ("open", "connect", "read", "close"):
            with self.subTest(step=step):
                bench = FakeBench(failing_site="a.test", failing_step=step, error=SystemExit)
                printed = self.printed_by_the_probe(bench, ends=SystemExit).decode("ascii")
                # No report, and no site after the one where the process ended.
                self.assertEqual(printed, "")
                self.assertNotIn("b.test", bench.closed)
                # The process ends with the code 0 and this answer, or with another code and a docker
                # command that failed. The trial cannot run either way, and it names no finding.
                ends = ((lambda command: FakeDocker(command, answer=printed),
                         "the probe did not end with a report of the sites"),
                        (Failing, "the probe failed in the tenant-web container"))
                for docker, message in ends:
                    written, complained = io.StringIO(), io.StringIO()
                    with mock.patch.object(desk_policy, "Docker", docker), \
                            contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
                        code = desk_policy.main(["--project", "made-up"])
                    self.assertEqual((code, written.getvalue()), (2, ""))
                    self.assertEqual(complained.getvalue(), f"desk-policy: {message}\n")

        # The framework prints a line that looks like a report and asks for the code 0. The probe still
        # ends with an error code, so docker fails and the trial ends with 2 and prints no PASS.
        def ends_with_zero(text):
            return SystemExit(0)

        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site(), "b.test": right_site()}}) + "\n"
        bench = FakeBench(failing_site="a.test", failing_step="read", noise=look_alike, error=ends_with_zero)
        printed = self.printed_by_the_probe(bench, ends=SystemExit)
        self.assertEqual((printed, self.framework_printed), (b"", look_alike))
        probe_code = self.probe_end.code
        self.assertNotIn(probe_code, (None, 0))

        class EndsAsTheProbe(FakeDocker):
            # Like docker: the command fails when the process ends with an error code.
            def run_bytes(self, *arguments, bytes_input):
                if probe_code not in (None, 0):
                    raise secret_files.TrialError("docker exec -i failed: ")
                return printed

        written, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", EndsAsTheProbe), \
                contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, written.getvalue()), (2, ""))

    def test_probe_that_the_framework_ends_at_its_import_ends_with_an_error_code(self):
        # The import prints a line that looks like a report and asks for the code 0.
        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site()}}) + "\n"
        printed = io.StringIO()
        started_in = os.getcwd()
        with self.probe_files(sites=()) as (probe, bench_sites), self.first_output() as channel:
            folder = str(probe.parent)
            Path(folder, "frappe.py").write_text(
                f"import sys\nsys.stdout.write({look_alike!r})\nsys.exit(0)\n", encoding="utf-8")
            try:
                with mock.patch.dict(sys.modules), mock.patch.object(sys, "path", [folder, *sys.path]), \
                        mock.patch.dict(os.environ, {"ATONOTA_SITES_PATH": str(bench_sites)}), \
                        mock.patch.object(sys, "stdin", io.StringIO(json.dumps(TASK))), \
                        contextlib.redirect_stdout(printed), self.assertRaises(SystemExit) as ending:
                    sys.modules.pop("frappe", None)
                    runpy.run_path(str(probe), run_name="__main__")
            finally:
                os.chdir(started_in)
            channel.seek(0)
            self.assertEqual(channel.read(), b"")
        self.assertEqual(printed.getvalue(), look_alike)
        self.assertNotIn(ending.exception.code, (None, 0))

    def test_probe_that_the_framework_leaves_at_once_writes_no_report_and_the_trial_ends_with_two(self):
        # The framework writes a line that looks like a report on both outputs, sends it out and ends
        # the process at once: no error is left to catch. A wrapper of docker joins the two outputs
        # into one, and that one output stays empty.
        look_alike = "\n" + json.dumps({"sites": {"a.test": right_site(), "b.test": right_site()}}) + "\n"

        def leaves_at_once(text):
            for output in (sys.stdout, sys.stderr):
                output.write(look_alike)
                output.flush()
            os._exit(0)

        bench = FakeBench(failing_site="a.test", failing_step="read", error=leaves_at_once)
        with self.probe_files() as (probe, bench_sites), tempfile.TemporaryFile() as channel:
            child = os.fork()
            if child == 0:
                # The child runs the probe as its own process and never comes back to the tests.
                try:
                    os.dup2(channel.fileno(), 1)
                    os.dup2(channel.fileno(), 2)
                    sys.stdout = open(1, "w", encoding="utf-8", closefd=False)
                    sys.stderr = open(2, "w", encoding="utf-8", closefd=False)
                    sys.stdin = io.StringIO(json.dumps(TASK))
                    sys.modules["frappe"] = bench
                    os.environ["ATONOTA_SITES_PATH"] = str(bench_sites)
                    runpy.run_path(str(probe), run_name="__main__")
                finally:
                    os._exit(3)
            _, ended = os.waitpid(child, 0)
            channel.seek(0)
            printed = channel.read()
        self.assertEqual((os.waitstatus_to_exitcode(ended), printed), (0, b""))
        written, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, output=printed)), \
                contextlib.redirect_stdout(written), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, written.getvalue()), (2, ""))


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


class RunTrialTest(unittest.TestCase):
    def record_of(self, entry):
        trial_report = desk_policy.run_trial(FakeDocker(sites={SITE: entry}), "made-up")
        return list(desk_policy.lines(trial_report))

    def test_trial_runs_the_probe_in_tenant_web_with_the_task(self):
        docker = FakeDocker(running="ccc tenant-db\naaa tenant-web\n")
        report = desk_policy.run_trial(docker, "made-up")
        arguments, sent = docker.calls[-1]
        self.assertEqual(arguments, ("exec", "-i", "aaa", secret_files.BENCH_PYTHON, "-I", "-B", "-c",
                                     desk_policy.POLICY_PROBE))
        self.assertEqual(json.loads(sent), TASK)
        # The probe writes the names of an entry in the order of the task, and the trial takes an entry
        # only in the order of the alphabet. So the task that is sent gives an entry that the trial takes.
        entry = desk_policy.read_policy(FakeBench(), json.loads(sent), {SITE: ""})["sites"][SITE]
        self.assertTrue(desk_policy.is_site_entry(entry))
        self.assertEqual([call[0] for call, _ in docker.calls], ["ps", "exec"])
        self.assertEqual((report["project"], report["findings"]), ("made-up", []))

    def test_project_without_tenant_web_stops_the_trial(self):
        with self.assertRaisesRegex(secret_files.TrialError, "runs no tenant-web container"):
            desk_policy.run_trial(FakeDocker(running="bbb tenant-frontend\n"), "made-up")

    def test_bench_without_a_site_stops_the_trial(self):
        with self.assertRaises(secret_files.TrialError):
            desk_policy.run_trial(FakeDocker(sites={}), "made-up")

    def test_record_of_a_right_site_ends_with_pass(self):
        record = self.record_of(right_site())
        self.assertEqual(record, [
            "G-53 live trial: only platform operators open the Desk",
            f"project: made-up; sites: {SITE}",
            "1/5 container: tenant-web is running",
            f"2/5 System Settings of {SITE}: 3 of 3 fields hold the expected number",
            f"3/5 home page of {SITE}: is the panel: yes",
            f"4/5 hooks of {SITE}: 3 of 3 hooks are in place",
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0",
            "findings: 0",
            "PASS",
        ])

    def test_record_of_a_wrong_site_names_the_finding_and_ends_with_fail(self):
        entry = right_site()
        entry["settings"]["enable_onboarding"] = False
        entry["home_page"] = False
        entry["hooks"]["auth_hooks"] = "missing"
        record = self.record_of(entry)
        self.assertIn(f"2/5 System Settings of {SITE}: 2 of 3 fields hold the expected number", record)
        self.assertIn(f"3/5 home page of {SITE}: is the panel: no", record)
        self.assertIn(f"4/5 hooks of {SITE}: 2 of 3 hooks are in place", record)
        self.assertIn(f"FINDING wrong setting: {SITE}: System Settings enable_onboarding is not 0", record)
        self.assertEqual(record[-2:], ["findings: 3", "FAIL"])

    def test_record_of_two_sites_names_each_site_and_each_finding(self):
        wrong = right_site()
        wrong["operator_role"] = {"disabled": False, "desk_access": False}
        wrong["tenant_admin_role"] = {"disabled": False, "desk_access": True}
        wrong["managers_without_operator_role"] = 7
        docker = FakeDocker(sites={"b.test": wrong, "a.test": right_site()})
        record = list(desk_policy.lines(desk_policy.run_trial(docker, "made-up")))
        self.assertEqual(record, [
            "G-53 live trial: only platform operators open the Desk",
            "project: made-up; sites: a.test, b.test",
            "1/5 container: tenant-web is running",
            "2/5 System Settings of a.test: 3 of 3 fields hold the expected number",
            "3/5 home page of a.test: is the panel: yes",
            "4/5 hooks of a.test: 3 of 3 hooks are in place",
            "5/5 roles of a.test: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0",
            "2/5 System Settings of b.test: 3 of 3 fields hold the expected number",
            "3/5 home page of b.test: is the panel: yes",
            "4/5 hooks of b.test: 3 of 3 hooks are in place",
            "5/5 roles of b.test: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: yes; "
            "users with System Manager and without Platform Operator: 7",
            "FINDING wrong role: b.test: the role Platform Operator is off or does not open the Desk",
            "FINDING wrong role: b.test: the role Tenant Admin has the Desk switch on",
            "FINDING manager outside: b.test: 7 enabled users hold System Manager without the role "
            "Platform Operator",
            "findings: 3",
            "FAIL",
        ])

    def test_record_counts_a_hook_that_another_hook_follows_as_not_in_place(self):
        entry = right_site()
        entry["hooks"]["website_path_resolver"] = "followed"
        entry["hooks"]["auth_hooks"] = "followed"
        record = self.record_of(entry)
        self.assertIn(f"4/5 hooks of {SITE}: 1 of 3 hooks are in place", record)
        self.assertEqual(record[-2:], ["findings: 2", "FAIL"])

    def test_record_names_the_site_that_could_not_be_read_and_ends_with_fail(self):
        record = self.record_of({"unreadable": "OperationalError"})
        self.assertIn(
            f"2/5 System Settings of {SITE}: the site could not be read (OperationalError)", record)
        self.assertEqual([line for line in record if line[0] in "345"], [])
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_of_missing_roles_says_no(self):
        entry = right_site()
        entry["operator_role"] = None
        entry["tenant_admin_role"] = None
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertEqual(record[-2:], ["findings: 2", "FAIL"])

    def test_record_of_a_tenant_administrator_role_that_is_off_and_opens_the_desk_says_yes(self):
        # The finding and the line of the record say the same: the switch of the Desk is on.
        entry = right_site()
        entry["tenant_admin_role"] = {"disabled": True, "desk_access": True}
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: yes; "
            "Tenant Admin has the Desk switch on: yes; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertIn(f"FINDING wrong role: {SITE}: the role Tenant Admin has the Desk switch on", record)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])

    def test_record_of_an_operator_role_that_is_off_says_no(self):
        entry = right_site()
        entry["operator_role"] = {"disabled": True, "desk_access": True}
        record = self.record_of(entry)
        self.assertIn(
            f"5/5 roles of {SITE}: Platform Operator opens the Desk: no; "
            "Tenant Admin has the Desk switch on: no; "
            "users with System Manager and without Platform Operator: 0", record)
        self.assertEqual(record[-2:], ["findings: 1", "FAIL"])


class CommandTest(unittest.TestCase):
    def ended(self, sites, answer=None):
        printed, complained = io.StringIO(), io.StringIO()
        made = copy.deepcopy(sites)
        self.started = []

        def fake(command):
            self.started.append(command)
            return FakeDocker(command, made, answer=answer)

        with mock.patch.object(desk_policy, "Docker", fake), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "docker --context other"])
        return code, printed.getvalue(), complained.getvalue()

    def test_right_site_ends_with_zero(self):
        code, printed, complained = self.ended({SITE: right_site()})
        self.assertEqual((code, printed.splitlines()[-1], complained), (0, "PASS", ""))
        self.assertEqual(self.started, [["docker", "--context", "other"]])

    def test_wrong_site_ends_with_one(self):
        entry = right_site()
        entry["home_page"] = False
        code, printed, _complained = self.ended({SITE: entry})
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))

    def test_trial_whose_every_site_could_not_be_read_ends_with_one(self):
        # The trial ran and each site is a finding. That is FAIL, not a trial that could not run.
        sites = {name: {"unreadable": "OperationalError"} for name in ("a.test", "b.test")}
        code, printed, _complained = self.ended(sites)
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 2", "FAIL"]))

    def test_site_name_with_a_line_end_adds_no_line_to_the_record(self):
        code, printed, _complained = self.ended({"a.test\nPASS": {"unreadable": "OSError"}})
        self.assertEqual((code, printed.splitlines()[-2:]), (1, ["findings: 1", "FAIL"]))
        self.assertEqual([line for line in printed.splitlines() if line == "PASS"], [])
        self.assertIn("a.test\\nPASS", printed)

    def test_finding_names_one_of_two_sites_that_differ_only_in_a_line_end(self):
        # The first name holds a line end. The second holds a backslash and the letter n.
        labels = {"a\nb": "a\\nb", "a\\nb": "a\\\\nb"}
        wrong = right_site()
        wrong["home_page"] = False
        for failing, other in (("a\nb", "a\\nb"), ("a\\nb", "a\nb")):
            with self.subTest(failing=failing):
                code, printed, _complained = self.ended({failing: wrong, other: right_site()})
                record = printed.splitlines()
                self.assertEqual((code, record[-2:]), (1, ["findings: 1", "FAIL"]))
                self.assertEqual(record[1], "project: made-up; sites: a\\nb, a\\\\nb")
                self.assertEqual(
                    [line for line in record if line.startswith("FINDING")],
                    [f"FINDING wrong home page: {labels[failing]}: "
                     "Website Settings home_page is not 'panel'"])
                said = {failing: "no", other: "yes"}
                self.assertEqual(
                    [line for line in record if line.startswith("3/5")],
                    [f"3/5 home page of {labels[name]}: is the panel: {said[name]}" for name in sorted(said)])
                # Every line of a step names its site by the label.
                for step in ("2/5 System Settings", "3/5 home page", "4/5 hooks", "5/5 roles"):
                    self.assertEqual([line.split(":")[0] for line in record if line.startswith(step)],
                                     [f"{step} of {labels[name]}" for name in sorted(said)])

    def test_site_that_could_not_be_read_is_named_by_its_label(self):
        code, printed, _complained = self.ended({"a\\nb": {"unreadable": "OSError"}})
        record = printed.splitlines()
        self.assertEqual((code, record[-2:]), (1, ["findings: 1", "FAIL"]))
        self.assertEqual(record[3:5], [
            "2/5 System Settings of a\\\\nb: the site could not be read (OSError)",
            "FINDING not read: a\\\\nb: the site could not be read (OSError)"])

    def test_list_of_the_sites_names_a_site_by_its_label_also_when_no_name_holds_a_line_end(self):
        code, printed, _complained = self.ended({"a\\nb": right_site()})
        self.assertEqual((code, printed.splitlines()[1]), (0, "project: made-up; sites: a\\\\nb"))

    def test_no_two_site_names_share_a_label_and_a_label_is_one_line_of_plain_signs(self):
        names = ["a.test", "a\nb", "a\\nb", "a\\\nb", "a\\\\nb", "a\rb", "a\\rb", "a\tb", "a\\tb",
                 "a\x00b", "a\\x00b", "a\x7fb", "\u015fube.test", "\\u015fube.test", "\udc80.test",
                 "\\udc80.test", "a b", "a\u2028b", "\U0001f600.test", "\\", "\\\\"]
        labels = [desk_policy.site_label(name) for name in names]
        self.assertEqual(len(set(labels)), len(names))
        for label in labels:
            self.assertTrue(label.isascii() and label.isprintable(), label)
        self.assertEqual(labels[0], "a.test")
        self.assertEqual(desk_policy.site_label(SITE), SITE)

    def test_help_ends_with_zero_and_starts_no_docker_command(self):
        printed = io.StringIO()
        with mock.patch.object(desk_policy, "Docker") as docker, contextlib.redirect_stdout(printed), \
                self.assertRaises(SystemExit) as ended:
            desk_policy.main(["--help"])
        self.assertEqual(ended.exception.code, 0)
        self.assertIn("--project", printed.getvalue())
        # The help is the one of this trial: it shows its own usage lines.
        self.assertIn("desk_policy.py --project", printed.getvalue())
        docker.assert_not_called()

    def test_message_of_the_trial_goes_to_the_output_when_the_error_output_is_closed(self):
        printed = io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                mock.patch.object(sys, "stderr", None), contextlib.redirect_stdout(printed):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()),
                         (2, "desk-policy: the project made-up runs no tenant-web container\n"))

    def test_project_name_with_a_line_end_adds_no_line_to_the_message(self):
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up\nPASS"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(),
                         "desk-policy: the project made-up\\nPASS runs no tenant-web container\n")

    def test_record_and_message_are_printed_on_an_output_that_knows_only_ascii(self):
        def narrow():
            return io.TextIOWrapper(io.BytesIO(), encoding="ascii", write_through=True)

        class Branch(FakeDocker):
            """Its containers belong to the project that the test names."""

            def listed(self, arguments):
                asked = [word.replace("project=şube", "project=made-up") for word in arguments]
                return super().listed(asked)

        sites = {"şube.test": right_site()}
        printed, complained = narrow(), narrow()
        with mock.patch.object(desk_policy, "Docker", lambda command: Branch(command, sites)), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "şube"])
        record = printed.buffer.getvalue().decode("ascii")
        self.assertEqual((code, record.splitlines()[-1]), (0, "PASS"))
        self.assertEqual(record.splitlines()[1], "project: \\u015fube; sites: \\u015fube.test")
        self.assertIn("3/5 home page of \\u015fube.test: is the panel: yes", record)

        printed, complained = narrow(), narrow()
        with mock.patch.object(desk_policy, "Docker", lambda command: FakeDocker(command, running="")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "şube"])
        self.assertEqual((code, printed.buffer.getvalue()), (2, b""))
        self.assertEqual(complained.buffer.getvalue().decode("ascii"),
                         "desk-policy: the project \\u015fube runs no tenant-web container\n")

    def test_complaint_of_a_probe_that_failed_stays_out_of_the_record(self):
        complaint = "docker exec -i failed: Access denied for user 'made-up-user'@'db.internal.example'"

        class Failing(FakeDocker):
            def run_bytes(self, *arguments, bytes_input):
                raise secret_files.TrialError(complaint)

        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "Docker", Failing), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(), "desk-policy: the probe failed in the tenant-web container\n")

    def test_trial_that_cannot_run_ends_with_two(self):
        code, printed, complained = self.ended({})
        self.assertEqual((code, printed), (2, ""))
        # The message names the trial and takes one line. Its words are no rule of the trial.
        self.assertTrue(complained.startswith("desk-policy: ") and complained.count("\n") == 1
                        and complained.endswith("\n"))

        # A docker command that does not exist reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "/no-such-folder/docker"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "desk-policy: the docker command did not start (FileNotFoundError)\n")

        # docker ps printed a NUL sign: Python does not start a command with such an argument.
        printed, complained = io.StringIO(), io.StringIO()
        with mock.patch.object(desk_policy, "run_trial", side_effect=ValueError("embedded null byte")), \
                contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(
            complained.getvalue(), "desk-policy: the docker command did not start (ValueError)\n")

        # A docker command that ends with an error reads no site either.
        printed, complained = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained):
            code = desk_policy.main(["--project", "made-up", "--docker", "false"])
        self.assertEqual((code, printed.getvalue()), (2, ""))
        self.assertEqual(complained.getvalue(), "desk-policy: docker ps --filter failed: \n")

        # An answer without a report read no site either. A switch as text is no report: the
        # text "false" would read as true, and a role that opens no Desk would pass.
        operator = right_site()["operator_role"] | {"desk_access": "false"}
        not_in_the_form = [json.dumps({"sites": {SITE: entry}}) + "\n"
                           for entry in (right_site() | {"operator_role": operator}, {"unreadable": False})]
        # Two reports in the form, the second one passing: the trial takes neither of them.
        two_reports = "".join(json.dumps({"sites": {SITE: entry}}) + "\n\n"
                              for entry in (right_site() | {"home_page": False}, right_site()))[:-1]
        for answer in ("", "the wrapper is done\n", *not_in_the_form, two_reports):
            with self.subTest(answer=answer):
                code, printed, complained = self.ended({SITE: right_site()}, answer=answer)
                self.assertEqual((code, printed), (2, ""))
                self.assertEqual(
                    complained, "desk-policy: the probe did not end with a report of the sites\n")

    def test_docker_argument_that_is_no_command_ends_with_two_before_docker_runs(self):
        for words in ('docker --context "parity', "docker --context 'parity", "", "   "):
            with self.subTest(words=words):
                printed, complained = io.StringIO(), io.StringIO()
                with mock.patch.object(desk_policy, "Docker") as docker, \
                        contextlib.redirect_stdout(printed), contextlib.redirect_stderr(complained), \
                        self.assertRaises(SystemExit) as ended:
                    desk_policy.main(["--project", "made-up", "--docker", words])
                self.assertEqual((ended.exception.code, printed.getvalue()), (2, ""))
                self.assertIn("--docker is not a command", complained.getvalue())
                docker.assert_not_called()

    def test_environment_knows_the_trial_and_its_script_is_executable(self):
        import parity

        self.assertEqual(parity.TRIALS["desk-policy"], "desk_policy.py")
        self.assertNotIn("desk-policy", parity.NEEDS_SECRET_FOLDER)
        self.assertTrue(os.access(DEPLOY / "live" / parity.TRIALS["desk-policy"], os.X_OK))


class NoBytecodeTest(unittest.TestCase):
    def test_trial_writes_no_bytecode_file_for_the_modules_that_it_imports(self):
        """The trial runs from a fresh copy of its folder, with a Python that writes bytecode files."""
        live = Path(desk_policy.__file__).resolve().parent
        copied = ["desk_policy.py", "secret_files.py", "turkey_defaults.py"]
        with tempfile.TemporaryDirectory() as folder:
            for name in copied:
                shutil.copy(live / name, folder)
            others = {name: module for name, module in sys.modules.items()
                      if name not in ("secret_files", "turkey_defaults")}
            # A Python that keeps its bytecode files in a folder of their own would hide the files.
            with mock.patch.object(sys, "dont_write_bytecode", False), \
                    mock.patch.object(sys, "pycache_prefix", None), \
                    mock.patch.object(sys, "path", list(sys.path)), \
                    mock.patch.dict(sys.modules, others, clear=True):
                started = runpy.run_path(str(Path(folder, "desk_policy.py")))
                imported = {Path(sys.modules[name].__file__).resolve().parent
                            for name in ("secret_files", "turkey_defaults")}
            self.assertEqual(imported, {Path(folder).resolve()})
            self.assertIn("run_trial", started)
            self.assertEqual(sorted(entry.name for entry in Path(folder).iterdir()), copied)


if __name__ == "__main__":
    unittest.main()
