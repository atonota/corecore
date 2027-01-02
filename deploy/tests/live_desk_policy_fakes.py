# SPDX-License-Identifier: MIT
"""Shared made-up data of the tests of the live trial of G-53 (deploy/live/desk_policy.py).

The test modules test_live_desk_policy*.py import this module. Its name does not start with
"test", so test discovery does not load it as a test module.
"""

import ast
import sys
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1]
# Other tests list deploy/remote file by file; a bytecode folder there would break them.
sys.dont_write_bytecode = True
sys.path.insert(0, str(DEPLOY / "live"))
sys.path.insert(0, str(DEPLOY / "parity"))

import desk_policy  # noqa: E402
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
