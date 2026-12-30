# SPDX-License-Identifier: MIT
"""Check that suite apps are installed on a site, not only present in the bench (SU-01).

Run it inside the tenant bench, for example from dev/bin/test:

    env/bin/python /workspace/dev/site_install_check.py SITE --app platform_core

The check reads three things and reports them apart:
- apps whose code is on disk in the bench,
- apps that the site lists as installed,
- the sections (Module Def records) of each required app, against its modules.txt.
It then opens a session as the check user, who must be enabled and hold System Manager.
A missing site, an app only on disk, a missing section or a refused session exits with 1.
The check reads the site and writes nothing to it.
"""

import argparse
import json
import sys
from pathlib import Path

BENCH = Path("/home/frappe/frappe-bench")
DEFAULT_APPS = ("platform_core",)
DEFAULT_USER = "Administrator"
REQUIRED_ROLE = "System Manager"


def disk_apps(bench: Path) -> list[str]:
    """Return the apps whose Python package is present in the bench apps folder."""
    apps = bench / "apps"
    if not apps.is_dir():
        return []
    return sorted(path.name for path in apps.iterdir() if (path / path.name / "__init__.py").is_file())


def expected_sections(bench: Path, app: str) -> list[str]:
    """Return the sections that the app declares in its modules.txt on disk."""
    path = bench / "apps" / app / app / "modules.txt"
    if not path.is_file():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def check_session(frappe, user: str) -> tuple[bool, list[str]]:
    """Open a session as the check user and confirm the user may read the site setup."""
    if not frappe.db.get_value("User", user, "enabled"):
        return False, [f"{user} is not an enabled user"]
    frappe.set_user(user)
    if frappe.session.user != user:
        return False, [f"session for {user} did not start"]
    if REQUIRED_ROLE not in frappe.get_roles(user):
        return False, [f"{user} lacks the {REQUIRED_ROLE} role"]
    return True, []


def read_site(frappe, site: str, sites_path: Path, apps: list[str], user: str) -> dict:
    """Read the installed apps, sections and session result from the site database."""
    frappe.init(site, sites_path=str(sites_path))
    try:
        frappe.connect()
        installed = list(frappe.get_installed_apps())
        sections = {
            app: list(frappe.get_all("Module Def", filters={"app_name": app}, pluck="name")) for app in apps
        }
        session_ok, session_problems = check_session(frappe, user)
    finally:
        frappe.destroy()
    return {
        "installed": installed,
        "site_sections": sections,
        "session_ok": session_ok,
        "session_problems": session_problems,
    }


def build_report(site: str, bench: Path, apps: list[str], user: str, state: dict) -> dict:
    """Compare the disk with the site and list every problem found."""
    on_disk = disk_apps(bench)
    installed = state["installed"]
    problems = []
    sections = {}
    for app in apps:
        if app not in on_disk:
            problems.append(f"{app} is not on disk")
            continue
        if app not in installed:
            problems.append(f"{app} is on disk but not installed on {site}")
        expected = expected_sections(bench, app)
        found = state["site_sections"].get(app, [])
        missing = [name for name in expected if name not in found]
        sections[app] = {"expected": expected, "found": sorted(found), "missing": missing}
        if missing:
            problems.append(f"{app} sections missing on {site}: {', '.join(missing)}")
    problems.extend(state["session_problems"])
    return {
        "site": site,
        "on_disk": on_disk,
        "installed": installed,
        "sections": sections,
        "session": {"user": user, "ok": state["session_ok"]},
        "problems": problems,
    }


def print_report(report: dict) -> None:
    print(f"Site: {report['site']}")
    print(f"Apps on disk: {', '.join(report['on_disk']) or '-'}")
    print(f"Apps installed on the site: {', '.join(report['installed']) or '-'}")
    for app, app_sections in report["sections"].items():
        total = len(app_sections["expected"])
        print(f"{app} sections: {total - len(app_sections['missing'])}/{total}")
    print(f"Session as {report['session']['user']}: {'ok' if report['session']['ok'] else 'refused'}")
    for problem in report["problems"]:
        print(f"Problem: {problem}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("site", help="Name of the trial site to check.")
    parser.add_argument("--app", action="append", dest="apps", help="Suite app that must be installed.")
    parser.add_argument("--user", default=DEFAULT_USER, help="User for the check session.")
    parser.add_argument("--bench", type=Path, default=BENCH, help="Bench folder.")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    args = parser.parse_args(argv)
    apps = list(dict.fromkeys(args.apps or DEFAULT_APPS))
    sites_path = args.bench / "sites"
    if not (sites_path / args.site / "site_config.json").is_file():
        print(f"Problem: no site {args.site!r} in {sites_path}", file=sys.stderr)
        return 1

    import frappe

    state = read_site(frappe, args.site, sites_path, apps, args.user)
    report = build_report(args.site, args.bench, apps, args.user, state)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_report(report)
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
