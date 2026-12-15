#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Live trial of G-53: only platform operators open the Desk of a site.

The trial runs on the server of an environment (decision of AJA-6558). The same steps run
against the live-like local environment: deploy/parity/parity.py trial desk-policy.

Usage:
  desk_policy.py --project atonota-<environment>
  desk_policy.py --project fs-parity --docker "docker --context colima-factory"

Steps:
  1. Find the running tenant-web container of the compose project. The probe runs there.
  2. Compare three fields of System Settings of every site with the numbers of SETTINGS.
  3. Compare the home page of Website Settings with the panel.
  4. Read the hooks of the site. The three hooks of HOOKS must be there. In the two lists of
     MAY_FOLLOW only a hook that MAY_FOLLOW names may stand after the wanted hook.
  5. Read the roles. The operator role must be on and must open the Desk. The role of the tenant
     administrator must not open the Desk. Every enabled user with the System Manager role must
     hold the operator role too.

The probe compares inside the container and reports yes or no, a state of a hook and a count.
So the report holds no text that a site stores: no name of a hook and no user name. It holds
the name of every site and, for a site that could not be read, the kind of the error.

A site that cannot be opened, read or closed is a finding. The other sites are still read. A
folder whose settings file cannot be looked at may be a site, so it is a finding too.

apps/platform_core/platform_core/config/desk_policy.py writes the settings on install and after
every migration, and its hooks send other users to the panel.
deploy/tests/test_live_desk_policy.py keeps SETTINGS, HOME_PAGE, HOOKS, MAY_FOLLOW and the two
role names of the app in step with the files of the app. System Manager is a role of the
framework.

The trial ends with PASS (exit 0) or FAIL (exit 1). A trial that cannot run, for example
without a running tenant-web container, ends with exit 2. Python 3.9+, standard library only.
"""

import argparse
import inspect
import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The trial run as a script keeps no bytecode of the modules that it imports in this folder.
sys.dont_write_bytecode = True

from secret_files import BENCH_PYTHON, Docker, TrialError  # noqa: E402
from turkey_defaults import (  # noqa: E402
    error_kind,
    find_sites,
    is_error_kind,
    one_line,
    probe_report,
    web_container,
)

# What desk_policy.py of platform_core writes into System Settings and Website Settings.
SETTINGS = {
    "enable_onboarding": 0,
    "disable_system_update_notification": 1,
    "disable_change_log_notification": 1,
}
HOME_PAGE = "panel"
# Hook list of the framework: the function of platform_core that must be in it.
HOOKS = {
    "before_request": "platform_core.config.desk_policy.before_request",
    "auth_hooks": "platform_core.config.desk_policy.after_auth",
    "website_path_resolver": "platform_core.config.desk_policy.resolve_website_path",
}
# The hook lists in which the place of the hook counts, and the hooks that platform_core lists
# itself after the wanted one. The framework calls the hooks of auth_hooks in order, and before
# them the hooks of before_request: a hook of another app after the wanted one could name
# another user, and the check of the wanted hook would never see that user. The framework calls
# every hook of website_path_resolver in order and keeps the answer of the last one.
MAY_FOLLOW = {
    "auth_hooks": ["platform_core.config.guest_probe.after_auth"],
    "website_path_resolver": [],
}
OPERATOR_ROLE = "Platform Operator"
TENANT_ADMIN_ROLE = "Tenant Admin"
MANAGER_ROLE = "System Manager"
# What read_policy writes for a site that it read, and for a role that the site holds: the
# names in the order in which it writes them.
ENTRY_NAMES = ["settings", "home_page", "hooks", "operator_role", "tenant_admin_role",
               "managers_without_operator_role"]
ROLE_NAMES = ["disabled", "desk_access"]
# What read_policy writes for a hook list. "followed" stands only for a list of MAY_FOLLOW.
HOOK_STATES = ("held", "missing", "followed")


def read_policy(frappe, task, found):
    """Compare the Desk policy of every site of <found> (find_sites).

    The function runs inside tenant-web with the bench Python: POLICY_PROBE carries its source.
    It calls seven functions of the framework, and none of them is a writing function. What the
    framework writes on its own while it opens a site is outside this function.
    A site that cannot be opened, read or closed gets an entry that names the kind of the error,
    and the next site is read. When the reading and the closing both fail, the entry names the
    error of the reading. The text of the error stays out of the report: it can hold an address.
    A request to end the process (SystemExit) and an interrupt from the keyboard are no errors of
    a site: the site is closed and the request goes on. The text of the probe below then ends
    with an error code and writes no report.
    """

    def close():
        try:
            frappe.destroy()
        except Exception as error:
            return error_kind(error)
        return ""

    def differs(doctype, name, wanted):
        # As the setup of the app compares it. The setup writes the field when the two differ.
        return frappe.db.get_single_value(doctype, name, cache=False) != wanted

    def hook_state(name, wanted):
        held = list(frappe.get_hooks(name))
        if wanted not in held:
            return "missing"
        may_follow = task["may_follow"].get(name)
        if may_follow is None:
            return "held"
        # The hooks after the last place of the wanted hook.
        after = held[len(held) - held[::-1].index(wanted):]
        return "held" if all(hook in may_follow for hook in after) else "followed"

    def role(name):
        # The app looks for the name of the role letter for letter. A database can answer for a
        # name that differs in the case of a letter or in a blank at its end: that is not the role.
        held = frappe.db.get_value("Role", name, ["name", "disabled", "desk_access"], as_dict=True)
        if not held or held["name"] != name:
            return None
        return {"disabled": bool(held["disabled"]), "desk_access": bool(held["desk_access"])}

    def holders(name):
        held = {"role": name, "parenttype": "User"}
        rows = frappe.get_all("Has Role", filters=held, fields=["parent", "role"])
        users = [row["parent"] for row in rows if row["role"] == name]
        if not users:
            return set()
        enabled = frappe.get_all("User", filters={"name": ["in", users], "enabled": 1}, pluck="name")
        # The framework gives every role to the built-in administrator. A guest counts.
        return set(enabled) - {"Administrator"}

    report = {"sites": {}}
    for site, hidden in found.items():
        if hidden:
            report["sites"][site] = {"unreadable": hidden}
            continue
        try:
            # force: a site that stayed open after a failed closing must not answer for this one.
            frappe.init(site, force=True)
            frappe.connect()
            entry = {
                "settings": {name: not differs("System Settings", name, wanted)
                             for name, wanted in task["settings"].items()},
                "home_page": not differs("Website Settings", "home_page", task["home_page"]),
                "hooks": {name: hook_state(name, wanted) for name, wanted in task["hooks"].items()},
                "operator_role": role(task["operator_role"]),
                "tenant_admin_role": role(task["tenant_admin_role"]),
                "managers_without_operator_role": len(
                    holders(task["manager_role"]) - holders(task["operator_role"])),
            }
        except Exception as error:
            entry = {"unreadable": error_kind(error)}
        finally:
            not_closed = close()
        if not_closed and "unreadable" not in entry:
            entry = {"unreadable": not_closed}
        report["sites"][site] = entry
    return report


POLICY_PROBE = "\n".join((
    "import json, os, sys",
    "task = json.load(sys.stdin)",
    'os.chdir(os.environ.get("ATONOTA_SITES_PATH", "/home/frappe/frappe-bench/sites"))',
    inspect.getsource(is_error_kind),
    inspect.getsource(error_kind),
    inspect.getsource(find_sites),
    inspect.getsource(read_policy),
    # The report has a channel of its own: the first output of the process. What the framework writes
    # while it is imported and while it reads the sites goes nowhere: not to the first output and not
    # to the error output. A wrapper of docker may join the two outputs, so a line of the framework
    # never reaches the reader, also when the framework ends the process at once. The probe writes
    # the report only after the reading returns.
    "report_channel = os.dup(1)",
    "sys.stdout.flush()",
    "sys.stderr.flush()",
    "sink = os.open(os.devnull, os.O_WRONLY)",
    "os.dup2(sink, 1)",
    "os.dup2(sink, 2)",
    "os.close(sink)",
    # The framework may end the process with an error that the probe can catch, also with the code 0.
    # The probe did not finish then, so it ends with an error code.
    "try:",
    "    import frappe",
    '    report = read_policy(frappe, task, find_sites(os.listdir("."), os.lstat))',
    "except SystemExit:",
    "    os.close(report_channel)",
    '    sys.exit("the framework ended the probe before its report")',
    "sys.stdout.flush()",
    'with os.fdopen(report_channel, "w", encoding="ascii") as channel:',
    '    channel.write("\\n" + json.dumps(report) + "\\n")',
))


def is_role_entry(role):
    """True when <role> is no role, or the two switches of a role as true or false and no more."""
    return role is None or (isinstance(role, dict) and list(role) == ROLE_NAMES
                            and all(isinstance(role[name], bool) for name in ROLE_NAMES))


def is_hook_state(name, state):
    """True when read_policy can write <state> for the hook list <name>."""
    return state in HOOK_STATES and (state != "followed" or name in MAY_FOLLOW)


def is_count(held):
    """True when <held> is a count of rows: a whole number from zero up that a database can hold.

    True and false are switches, not numbers. A number of thousands of digits is no count, and
    not every Python reads such a number.
    """
    return isinstance(held, int) and not isinstance(held, bool) and 0 <= held < 2 ** 63


def is_site_entry(entry):
    """True when <entry> has the form that read_policy writes for one site, name for name.

    The entry holds the names of ENTRY_NAMES in that order, every setting of SETTINGS and every
    hook list of HOOKS in the order of their names, and no other name. A report with a name less
    would hide what the probe did not read. A setting and the home page are true or false and
    nothing else: the text "false" is not empty, and read as a switch it would stand for true.
    The count is a whole number from zero up. A site that could not be read carries the kind of
    the error, and nothing else.
    """
    if not isinstance(entry, dict):
        return False
    if "unreadable" in entry:
        kind = entry["unreadable"]
        return entry.keys() == {"unreadable"} and is_error_kind(kind)
    if list(entry) != ENTRY_NAMES:
        return False
    settings, hooks = entry["settings"], entry["hooks"]
    return (isinstance(settings, dict) and list(settings) == sorted(SETTINGS)
            and all(isinstance(held, bool) for held in settings.values())
            and isinstance(entry["home_page"], bool)
            and isinstance(hooks, dict) and list(hooks) == sorted(HOOKS)
            and all(is_hook_state(name, state) for name, state in hooks.items())
            and is_role_entry(entry["operator_role"]) and is_role_entry(entry["tenant_admin_role"])
            and is_count(entry["managers_without_operator_role"]))


def findings_of(report):
    """What keeps a site from holding the Desk policy."""
    findings = []

    def add(kind, site, what):
        findings.append({"kind": kind, "site": site, "what": what})

    for site, entry in sorted(report["sites"].items()):
        if "unreadable" in entry:
            add("not read", site, f"the site could not be read ({entry['unreadable']})")
            continue
        for name, wanted in SETTINGS.items():
            if not entry["settings"][name]:
                add("wrong setting", site, f"System Settings {name} is not {wanted!r}")
        if not entry["home_page"]:
            add("wrong home page", site, f"Website Settings home_page is not {HOME_PAGE!r}")
        for name, wanted in HOOKS.items():
            state = entry["hooks"][name]
            if state == "missing":
                add("hook missing", site, f"the hook list {name} does not hold {wanted}")
            elif state == "followed":
                add("hook followed", site, f"a hook that may not follow {wanted} stands after it "
                                           f"in the hook list {name}")
        operator = entry["operator_role"]
        if not operator:
            add("role missing", site, f"the role {OPERATOR_ROLE} does not exist")
        elif operator["disabled"] or not operator["desk_access"]:
            add("wrong role", site, f"the role {OPERATOR_ROLE} is off or does not open the Desk")
        tenant_admin = entry["tenant_admin_role"]
        if not tenant_admin:
            add("role missing", site, f"the role {TENANT_ADMIN_ROLE} does not exist")
        elif tenant_admin["desk_access"]:
            add("wrong role", site, f"the role {TENANT_ADMIN_ROLE} has the Desk switch on")
        outside = entry["managers_without_operator_role"]
        if outside:
            add("manager outside", site,
                f"{outside} enabled users hold {MANAGER_ROLE} without the role {OPERATOR_ROLE}")
    return findings


def run_trial(docker, project):
    """Run the steps and return the report."""
    web = web_container(docker, project)
    task = {"settings": {name: SETTINGS[name] for name in sorted(SETTINGS)}, "home_page": HOME_PAGE,
            "hooks": {name: HOOKS[name] for name in sorted(HOOKS)},
            "may_follow": {name: MAY_FOLLOW[name] for name in sorted(MAY_FOLLOW)},
            "operator_role": OPERATOR_ROLE, "tenant_admin_role": TENANT_ADMIN_ROLE,
            "manager_role": MANAGER_ROLE}
    try:
        output = docker.run_bytes("exec", "-i", web, BENCH_PYTHON, "-I", "-B", "-c", POLICY_PROBE,
                                  bytes_input=json.dumps(task).encode("ascii"))
    except TrialError:
        # The complaint of a probe that failed can hold what the framework wrote about a site: a
        # user name or an address. The record gets a fixed text instead.
        raise TrialError("the probe failed in the tenant-web container") from None
    # The probe writes its report alone on its channel: a line end, one line and a line end. A second
    # report or any other line comes from elsewhere, so the trial does not choose between them.
    if not output.startswith(b"\n") or output.count(b"\n") != 2:
        raise TrialError("the probe did not end with a report of the sites")
    report = probe_report(output, is_site_entry)
    if not report["sites"]:
        raise TrialError("the tenant bench has no site")
    report["project"] = project
    report["findings"] = findings_of(report)
    return report


def site_label(site):
    """The name of <site> as the record writes it, in codes: no two site names share a label.

    A line end reads as "\\n", a backslash as two backslashes and a letter outside ASCII as its
    code. A name of plain letters stays as it is. Without the codes, the name with a line end and
    the name with the two signs "\\n" would read the same, and a finding would not say which
    of the two sites needs the repair.
    """
    return site.encode("unicode_escape").decode("ascii")


def lines(report):
    """The report as text for the trial record. Every site name is written as its site_label."""

    def word(state):
        return "yes" if state else "no"

    yield "G-53 live trial: only platform operators open the Desk"
    yield f"project: {report['project']}; sites: {', '.join(map(site_label, sorted(report['sites'])))}"
    yield "1/5 container: tenant-web is running"
    for name, entry in sorted(report["sites"].items()):
        site = site_label(name)
        if "unreadable" in entry:
            yield f"2/5 System Settings of {site}: the site could not be read ({entry['unreadable']})"
            continue
        right = sum(1 for held in entry["settings"].values() if held)
        yield f"2/5 System Settings of {site}: {right} of {len(SETTINGS)} fields hold the expected number"
        yield f"3/5 home page of {site}: is the panel: {word(entry['home_page'])}"
        held = sum(1 for state in entry["hooks"].values() if state == "held")
        yield f"4/5 hooks of {site}: {held} of {len(HOOKS)} hooks are in place"
        operator, tenant_admin = entry["operator_role"], entry["tenant_admin_role"]
        yield (f"5/5 roles of {site}: {OPERATOR_ROLE} opens the Desk: "
               f"{word(operator and operator['desk_access'] and not operator['disabled'])}; "
               f"{TENANT_ADMIN_ROLE} has the Desk switch on: "
               f"{word(tenant_admin and tenant_admin['desk_access'])}; "
               f"users with {MANAGER_ROLE} and without {OPERATOR_ROLE}: "
               f"{entry['managers_without_operator_role']}")
    for finding in report["findings"]:
        yield f"FINDING {finding['kind']}: {site_label(finding['site'])}: {finding['what']}"
    yield f"findings: {len(report['findings'])}"
    yield "FAIL" if report["findings"] else "PASS"


def main(argv=None):
    root = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    root.add_argument("--project", required=True, help="compose project, for example atonota-<environment>")
    root.add_argument("--docker", default="docker",
                      help='docker command, for example "docker --context colima-factory"')
    arguments = root.parse_args(argv)
    # The project name and the text of an error can hold a letter that the output cannot show.
    # The letter is then written as an escape, so the trial still prints its record and its exit
    # code holds. A site name reaches the output as its site_label, in plain signs.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        command = shlex.split(arguments.docker)
    except ValueError:
        command = []
    if not command:
        # No docker command ran and no site was read: argparse ends with exit code 2.
        root.error("--docker is not a command: it is empty, or a quote in it is not closed")
    try:
        report = run_trial(Docker(command), arguments.project)
    except TrialError as error:
        print(one_line(f"desk-policy: {error}"), file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        # The docker command itself did not start, so no site was read. Python raises ValueError
        # for an argument with a NUL sign, for example in a container name that docker ps printed.
        print(f"desk-policy: the docker command did not start ({type(error).__name__})", file=sys.stderr)
        return 2
    print("\n".join(one_line(line) for line in lines(report)))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
