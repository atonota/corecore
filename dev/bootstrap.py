"""Prepare only this Compose project's development and test sites."""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

BENCH = Path("/home/frappe/frappe-bench")
# Decision 44: a new tenant site starts in British English.
SITE_LANGUAGE = "en-GB"
# The tenant's country is not known at creation. Turkey is the only open market for now.
DEFAULT_TIME_ZONE = "Europe/Istanbul"


def check_time_zone(time_zone: str) -> str:
    """Return the IANA time zone name or stop with a clear message."""
    if time_zone not in available_timezones():
        raise SystemExit(f"Invalid time zone {time_zone!r}: use an IANA name such as Europe/Istanbul.")
    return time_zone


def apply_locale(site: str, time_zone: str) -> None:
    """Write the language and time zone of a new site whose setup is not finished."""
    import frappe
    from frappe.translate import set_default_language

    frappe.init(site)
    frappe.connect()
    try:
        frappe.db.set_single_value("System Settings", {"language": SITE_LANGUAGE, "time_zone": time_zone})
        frappe.db.set_default("time_zone", time_zone)
        set_default_language(SITE_LANGUAGE)
        frappe.db.commit()
    finally:
        frappe.destroy()


def configure() -> None:
    path = BENCH / "sites/common_site_config.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    config.update(
        db_host="tenant-db",
        redis_cache="redis://tenant-redis:6379/0",
        redis_queue="redis://tenant-redis:6379/1",
        redis_socketio="redis://tenant-redis:6379/1",
        socketio_port=int(os.environ["FS_TENANT_SOCKET_PORT"]),
        webserver_port=int(os.environ["FS_TENANT_WEB_PORT"]),
        pause_scheduler=True,
        disable_scheduler=True,
        server_script_enabled=False,
    )
    # Never enable tests across all sites.
    config.pop("allow_tests", None)
    path.write_text(json.dumps(config, indent=2) + "\n")
    apps_path = BENCH / "sites/apps.txt"
    apps = apps_path.read_text().splitlines()
    apps_path.write_text("\n".join(dict.fromkeys([a for a in apps if a] + ["platform_core"])) + "\n")


def complete_local_setup(frappe) -> None:
    if int(frappe.db.get_single_value("System Settings", "setup_complete") or 0) == 1:
        return

    from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

    timezone = "Europe/Istanbul"
    year = datetime.now(ZoneInfo(timezone)).year
    setup_complete(
        {
            "language": "tr",
            "country": "Türkiye",
            "timezone": timezone,
            "currency": "TRY",
            "company_name": "Yerel Deneme",
            "company_abbr": "YD",
            "chart_of_accounts": "Turkey - Chart of Accounts",
            "fy_start_date": f"{year}-01-01",
            "fy_end_date": f"{year}-12-31",
            "full_name": "Yerel Yönetici",
            "email": "setup-owner@example.test",
            "enable_telemetry": 0,
        }
    )
    if int(frappe.db.get_single_value("System Settings", "setup_complete") or 0) != 1:
        raise RuntimeError("Setup wizard did not set System Settings.setup_complete=1")
    frappe.db.commit()


# MariaDB database names this script accepts.
DB_NAME_PATTERN = r"[a-z_][a-z0-9_]{0,63}"


def default_db_name(site: str) -> str:
    """Return a stable database name of its own for each site."""
    return "_" + hashlib.sha1(site.encode(), usedforsecurity=False).hexdigest()[:16]


def check_db_name_free(site: str, db_name: str) -> None:
    """Stop when another site in this bench already uses the database name."""
    for config_path in sorted((BENCH / "sites").glob("*/site_config.json")):
        other = config_path.parent.name
        if other == site:
            continue
        try:
            used = json.loads(config_path.read_text()).get("db_name")
        except (OSError, ValueError):
            continue
        if used == db_name:
            raise SystemExit(
                f"Database {db_name!r} already belongs to site {other!r}: give {site!r} its own database."
            )


def app_version(app: str) -> str:
    """Read the version of an app as installed in this bench."""
    init = BENCH / "apps" / app / app / "__init__.py"
    text = init.read_text() if init.exists() else ""
    found = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    if not found:
        raise SystemExit(f"App {app!r} has no __version__ in {init}.")
    return found.group(1)


def check_suite_compat(apps: list[str]) -> None:
    """Stop before any install when Frappe or Python does not fit the target and the app ranges (SU-02)."""
    spec = importlib.util.spec_from_file_location("suite_compat", Path(__file__).with_name("suite_compat.py"))
    suite_compat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite_compat)
    report = suite_compat.check(BENCH, apps, platform.python_version())
    if report["problems"]:
        raise SystemExit("Versions do not fit, nothing was installed: " + "; ".join(report["problems"]))


# User creation limit per minute on throwaway test sites (AJA-7149).
TEST_USER_LIMIT = 10000


def prepare(
    site: str, apps: list[str], time_zone: str = DEFAULT_TIME_ZONE, db_name: str | None = None
) -> dict:
    """Create or finish a site and return its database name and app versions."""
    check_time_zone(time_zone)
    db_name = db_name or default_db_name(site)
    if not re.fullmatch(DB_NAME_PATTERN, db_name):
        raise SystemExit(f"Invalid database name {db_name!r}.")
    if apps:
        check_suite_compat(apps)
    import frappe
    from frappe.commands.site import new_site

    configure()
    os.chdir(BENCH / "sites")
    path = Path(site) / "site_config.json"
    # This marker outlives a failed run, so the next run finishes the locale step.
    # It holds the first chosen time zone, because a resumed run may not pass one.
    pending = Path(f"{site}.locale-pending")
    if not path.exists():
        # Each site keeps its own database; a shared name stops before anything is created.
        check_db_name_free(site, db_name)
        # Keep an earlier choice when new-site stopped before writing site_config.json.
        if not pending.exists():
            pending.write_text(time_zone + "\n")
        # Run the actual new-site command without placing secrets in process arguments.
        new_site.main(
            [
                site,
                "--db-type",
                "mariadb",
                "--db-host",
                "tenant-db",
                "--db-name",
                db_name,
                "--mariadb-user-host-login-scope",
                "%",
                "--db-root-password",
                os.environ["MARIADB_ROOT_PASSWORD"],
                "--admin-password",
                os.environ["ADMIN_PASSWORD"],
            ],
            standalone_mode=False,
        )
        frappe.destroy()
    if pending.exists():
        # Only an unfinished new site gets these values; a finished site is never changed.
        apply_locale(site, check_time_zone(pending.read_text().strip() or time_zone))
        pending.unlink()
    config = json.loads(path.read_text())
    config.update(
        allow_tests=site.startswith("test-"),
        developer_mode=True,
        pause_scheduler=True,
        disable_scheduler=True,
        mute_emails=True,
        host_name=f"http://{site}:{os.environ['FS_TENANT_WEB_PORT']}",
    )
    if site.startswith("test-"):
        # A full test run creates more users per minute than Frappe's default limit of 60.
        config["throttle_user_limit"] = TEST_USER_LIMIT
    path.write_text(json.dumps(config, indent=2) + "\n")
    path.chmod(0o600)
    os.chdir(BENCH)
    for app in apps:
        subprocess.run(["bench", "--site", site, "install-app", app], check=True)
    if site == "tenant1.localhost" and "erpnext" in apps:
        frappe.init(site=site, sites_path=str(BENCH / "sites"))
        try:
            frappe.connect()
            frappe.set_user("Administrator")
            complete_local_setup(frappe)
        finally:
            frappe.destroy()

    report = {
        "site": site,
        "db_name": config.get("db_name", db_name),
        "apps": {app: app_version(app) for app in apps},
    }
    print(f"Prepared {site}; allow_tests={site.startswith('test-')}; {json.dumps(report)}")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site")
    parser.add_argument("--app", action="append", default=[])
    parser.add_argument("--time-zone", default=DEFAULT_TIME_ZONE, help="IANA name, e.g. Europe/Istanbul")
    parser.add_argument("--db-name", help="Database of this site only; default is derived from the site name")
    args = parser.parse_args()
    if args.site != "tenant1.localhost" and not re.fullmatch(r"test-[a-z0-9-]+\.localhost", args.site):
        parser.error("Only tenant1.localhost and test-*.localhost are allowed")
    if any(not re.fullmatch(r"[a-z][a-z0-9_]*", app) for app in args.app):
        parser.error("Invalid app name")
    if args.db_name is not None and not re.fullmatch(DB_NAME_PATTERN, args.db_name):
        parser.error("Invalid database name")
    try:
        check_time_zone(args.time_zone)
    except SystemExit as error:
        parser.error(str(error))
    prepare(args.site, args.app, args.time_zone, args.db_name)


if __name__ == "__main__":
    main()
